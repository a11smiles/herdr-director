import unittest
import json
import hashlib
from pathlib import Path
import tempfile
from unittest.mock import Mock
from kit.runtime.worker import worker_argv, inference_worker
from kit.runtime.credentials import WorkerGrant
from kit.runtime.dispatch import Refused


class WorkerTests(unittest.TestCase):
    def test_flat_install_exports_only_the_verified_runtime_to_an_unprivileged_worker(self):
        from kit.runtime.update import export_worker_payload
        with tempfile.TemporaryDirectory() as area:
            root = Path(area) / ".process"
            root.mkdir(mode=0o700)
            runtime = root / "runtime"
            runtime.mkdir(mode=0o700)
            module = runtime / "example.py"
            module.write_text("value = 1\n")
            module.chmod(0o644)
            (runtime / "unregistered.txt").write_text("private")
            (root / "state").mkdir()
            (root / "state" / "journal").write_text("private")
            digest = hashlib.sha256(module.read_bytes()).hexdigest()
            manifest = {"format": 1, "files": {"runtime/example.py": {"sha256": digest, "mode": 0o644}}}
            (root / "release-manifest.json").write_text(json.dumps(manifest))
            snapshot = Path(area) / "action" / "worker-kit"
            export_worker_payload(root, snapshot)
            with self.assertRaises(FileExistsError):
                export_worker_payload(root, snapshot)
            self.assertEqual(module.read_bytes(), (snapshot / "runtime/example.py").read_bytes())
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o755)
            self.assertEqual((snapshot / "runtime").stat().st_mode & 0o777, 0o755)
            self.assertFalse((snapshot / "runtime/unregistered.txt").exists())
            self.assertFalse((snapshot / "state").exists())
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            module.write_text("modified\n")
            with self.assertRaises(ValueError):
                export_worker_payload(root, Path(area) / "other")

    def test_only_immutable_image_no_host_mount_or_env(self):
        args = worker_argv("sha256:" + "a" * 64, ["python", "-V"])
        for flag in [
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--user=65534:65534",
            "--pull=never",
        ]:
            self.assertIn(flag, args)
        self.assertEqual(args[-2:], ["python", "-V"])
        self.assertFalse(
            any(x in args for x in ["--volume", "--env-file", "--privileged", "-v"])
        )

    def test_untrusted_runtime_options_are_not_accepted(self):
        for image in ["python:latest", "--privileged", "sha256:123"]:
            with self.assertRaises(ValueError):
                worker_argv(image, ["python"])
        for argv in [[], [""], ["sh", None], ["x\0y"]]:
            with self.assertRaises(ValueError):
                worker_argv("sha256:" + "a" * 64, argv)

    def test_inference_scope_requires_live_private_loopback_and_pinned_image(self):
        peer = "a"*64
        image = "sha256:"+ "b"*64
        action = "c"*64
        cfg = dict(NetworkMode="none",CapDrop=["ALL"],ReadonlyRootfs=True,Privileged=False,
                   SecurityOpt=["no-new-privileges=true"])
        info = dict(Id=peer,Image=image,State={"Running":True},HostConfig=cfg,
                    Config={"Labels":{"process.project":"fixture","process.action":action}})
        grant = WorkerGrant("fixture",action,peer,frozenset({"inference"}),60)
        def make(now=1):
            run = Mock(return_value=Mock(stdout=json.dumps([info])))
            return inference_worker(image,["copilot","--version"],peer,image,grant,project="fixture",
                                    action=action,now=now,run=run)
        args = make()
        self.assertIn("--network=container:"+peer,args)
        self.assertIn("--tmpfs=/tmp:rw,exec,nosuid,nodev,size=512m",args)
        with self.assertRaises(Refused):make(now=60)
        for key,bad in (("NetworkMode","bridge"),("Privileged",True),("SecurityOpt",[])):
            with self.subTest(key=key):
                original=cfg[key]
                cfg[key]=bad
                with self.assertRaises(Refused):make()
                cfg[key]=original
