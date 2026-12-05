import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.inference import Refused, provision


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        weights = self.area / "weights"
        weights.write_bytes(b"fixture")
        self.config = dict(serverImage="sha256:" + "a"*64, weights=str(weights),
                           weightsSha256=hashlib.sha256(b"fixture").hexdigest(), ttlSeconds=60)
        self.spec = dict(localInference=self.config, role="developer", harness="codex", model="fixture")

    def start(self):
        return provision(self.area, "project", "a"*64, "sha256:"+"b"*64, ["codex"], self.spec)

    def test_refuses_changed_weights_before_start(self):
        self.config["weightsSha256"] = "c"*64
        with self.assertRaisesRegex(Refused, "digest"):
            self.start()
        self.assertFalse((self.area/"inference").exists())

    def test_local_model_cannot_replace_governor(self):
        self.spec["role"] = "governor"
        with self.assertRaisesRegex(Refused, "registration"):
            self.start()

    def test_failed_launch_drops_local_credentials_and_enforces_ttl_in_container(self):
        with patch("kit.runtime.inference.subprocess.run",
                   side_effect=subprocess.CalledProcessError(1, "docker")) as launch:
            with self.assertRaises(subprocess.CalledProcessError):
                self.start()
        args = launch.call_args.args[0]
        self.assertEqual(args[args.index("--kill-after=5")+1], "60")
        self.assertIn("--network=none", args)
        self.assertEqual(list((self.area/"inference").iterdir()), [])
