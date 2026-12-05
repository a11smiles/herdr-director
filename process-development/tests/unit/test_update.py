from pathlib import Path
import hashlib
import json
import os
import signal
import tempfile
import unittest
from unittest.mock import patch
from kit.runtime.update import install, verify_current


class Trust:
    def verify(self, event, sig, principal):
        if sig != event["digest"] or principal != "publisher":
            raise ValueError("bad signature")


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.payload = self.root / "payload"
        self.payload.mkdir()
        p = self.payload / "a"
        p.write_text("v1")
        p.chmod(0o644)
        raw = json.dumps(
            {
                "format": 1,
                "files": {
                    "a": {"mode": 0o644, "sha256": hashlib.sha256(b"v1").hexdigest()}
                },
            }
        ).encode()
        (self.payload / "release-manifest.json").write_bytes(raw)
        self.digest = hashlib.sha256(raw).hexdigest()
        self.user = self.root / "user"

    def apply(self, sig=None):
        return install(
            self.payload, self.user, sig or self.digest, Trust(), "publisher"
        )

    def test_idempotent_and_does_not_overwrite_project_state(self):
        self.assertEqual(self.apply(), self.digest)
        (self.user / "state").mkdir()
        (self.user / "state/spent").write_text("5")
        self.assertEqual(self.apply(), self.digest)
        self.assertEqual((self.user / "a").read_text(), "v1")
        self.assertFalse((self.user / "current").is_symlink())
        self.assertFalse((self.user / "releases").exists())
        self.assertEqual((self.user / "state/spent").read_text(), "5")

    def test_invalid_release_keeps_active_version(self):
        self.apply()
        (self.payload / "a").write_text("broken")
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual((self.user / "a").read_text(), "v1")

    def prepare_replacement(self):
        (self.payload / "a").write_text("v2")
        manifest = self.payload / "release-manifest.json"
        data = json.loads(manifest.read_bytes())
        data["files"]["a"]["sha256"] = hashlib.sha256(b"v2").hexdigest()
        manifest.write_text(json.dumps(data))
        self.digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    def kill_after_replacing(self, target_path):
        replace = os.replace

        def interrupt(source, target):
            replace(source, target)
            if Path(target) == target_path:
                os.kill(os.getpid(), signal.SIGKILL)

        pid = os.fork()
        if not pid:
            try:
                with patch("kit.runtime.update.os.replace", side_effect=interrupt):
                    self.apply()
            finally:
                os._exit(1)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)

    def test_update_recovers_after_installer_is_killed_mid_replacement(self):
        self.apply()
        private = self.user / "project-state"
        private.write_text("keep")
        self.prepare_replacement()
        self.kill_after_replacing(self.user.resolve() / "a")
        self.kill_after_replacing(self.user.resolve() / "a")
        self.assertEqual(self.apply(), self.digest)
        self.assertEqual((self.user / "a").read_text(), "v2")
        self.assertEqual(private.read_text(), "keep")

    def test_first_install_recovers_after_file_publication(self):
        self.kill_after_replacing(self.user.resolve() / "a")
        self.assertEqual(self.apply(), self.digest)
        self.assertFalse((self.user / ".update-transaction").exists())

    def test_committed_update_recovers_after_manifest_publication(self):
        self.apply()
        self.prepare_replacement()
        self.kill_after_replacing(self.user.resolve() / "release-manifest.json")
        self.assertEqual(self.apply(), self.digest)
        self.assertFalse((self.user / ".update-transaction").exists())

    def test_verify_uses_installed_publisher_receipt_and_detects_tampering(self):
        install(self.payload,self.user,self.digest,Trust(),"publisher",publisher_keys=b"fixture signer")
        def trusted(path):
            self.assertEqual(path.read_bytes(),b"fixture signer")
            return Trust()
        self.assertEqual(verify_current(self.user,trusted)["release"],self.digest)
        receipt = self.user/"publisher-receipts"/(self.digest+".sig")
        receipt.write_text("invalid")
        with self.assertRaisesRegex(ValueError,"bad signature"):
            verify_current(self.user,trusted)

    def test_bad_signature_and_escape(self):
        with self.assertRaises(ValueError):
            self.apply("bad")
        (self.payload / "outside").symlink_to(self.root)
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse((self.user / "current").exists())
