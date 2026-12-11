"""A local inference peer is trusted only after a container receipt and a readiness check."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import inference
from kit.runtime.dispatch import Refused

PEER = "d" * 64
IMAGE = "sha256:" + "b" * 64
SERVER = "sha256:" + "a" * 64


class StartPeerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.dir = self.root
        self.calls = []

    def start(self, run, ttl=60, worker=None):
        self.dir = Path(tempfile.mkdtemp(dir=self.root))
        patches = [patch.object(inference.subprocess, "run", run), patch.object(inference.time, "sleep", lambda s: None)]
        if worker:
            patches.append(patch.object(inference, "inference_worker", worker))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return inference._start_peer(self.dir, Path("/m/w.gguf"), "model", ttl, "tok", {"K": "V"}, ["-c", "x"],
                                     "o/p", "a" * 64, IMAGE, ["codex", "exec"], SERVER)

    def test_a_ready_peer_records_its_receipt_and_the_worker_gets_the_scoped_env_file(self):
        def run(args, **kw):
            self.calls.append(args)
            if args[1] == "run":
                return SimpleNamespace(stdout=PEER + "\n", returncode=0)
            return SimpleNamespace(returncode=0 if len([c for c in self.calls if c[1] == "exec"]) > 1 else 1)

        def worker(image, command, peer, server, grant, **kw):
            self.assertEqual((image, command, peer, server), (IMAGE, ["codex", "-c", "x", "exec"], PEER, SERVER))
            self.assertEqual((grant.project, grant.action), ("o/p", "a" * 64))
            return ["docker", "run", IMAGE, *command]
        argv = self.start(run, worker=worker)
        self.assertEqual(argv[:4], ["docker", "run", "--env-file", str(self.dir / "worker.env")])
        self.assertEqual(argv[4:5], [IMAGE])
        self.assertEqual([c[1] for c in self.calls], ["run", "exec", "exec"])
        self.assertEqual((self.dir / "worker.env").read_text(), "K=V\n")
        self.assertEqual((self.dir / "server-key").read_text(), "tok\n")
        self.assertEqual((self.dir / "server-key").stat().st_mode & 0o777, 0o444)
        self.assertEqual((self.dir / "worker.env").stat().st_mode & 0o777, 0o600)
        receipt = json.loads((self.dir / "receipt.json").read_text())
        self.assertEqual(receipt["container"], PEER)
        launch = self.calls[0]
        self.assertIn("--network=none", launch)
        self.assertIn(f"type=bind,source=/m/w.gguf,target=/model.gguf,readonly", launch)

    def test_a_missing_receipt_or_a_peer_that_never_becomes_ready_is_refused_and_removed(self):
        def bad_receipt(args, **kw):
            return SimpleNamespace(stdout="not-a-container\n", returncode=0)
        with self.assertRaisesRegex(Refused, "no container receipt"):
            self.start(bad_receipt)
        self.assertFalse((self.dir / "receipt.json").exists())
        removed = []

        def never_ready(args, **kw):
            if args[1] == "run":
                return SimpleNamespace(stdout=PEER, returncode=0)
            if args[1] == "rm":
                removed.append(args)
            return SimpleNamespace(returncode=1)
        ticks = iter([0, 0, 1, 70])
        with patch.object(inference.time, "monotonic", lambda: next(ticks)):
            with self.assertRaisesRegex(Refused, "readiness check"):
                self.start(never_ready, ttl=5)
        self.assertEqual(removed, [["docker", "rm", "-f", PEER]])
        self.assertEqual(json.loads((self.dir / "receipt.json").read_text())["container"], PEER)
        removed.clear()
        with patch.object(inference.time, "monotonic", lambda: 0), self.assertRaises(KeyboardInterrupt):
            self.start(lambda args, **kw: (_ for _ in ()).throw(KeyboardInterrupt()) if args[1] == "exec" else never_ready(args))
        self.assertEqual(removed, [["docker", "rm", "-f", PEER]])


if __name__ == "__main__":
    unittest.main()
