"""Check director-process-update's release verification gates and command-line contract with a fake signed payload."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/director-process-update"
UPDATE_MODULE = (b"INSTALL_LAYOUT = %r\nCALLS = []\n"
                 b"def install(*args, **kwargs):\n    CALLS.append((args, kwargs))\n    return 'installed:' + args[3].trust\n")
AUTHORITY_MODULE = b"class Authority:\n    def __init__(self, trust):\n        self.trust = str(trust)\n"


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.dist = self.root / "dist"
        (self.dist / "bin").mkdir(parents=True)
        (self.dist / ".process/runtime").mkdir(parents=True)
        (self.dist / "process-release.allowed-signers").write_text("publisher key")
        (self.dist / "process-release.sig").write_text("signature")
        self.helper = runpy.run_path(str(PROGRAM))

    def publish(self, layout="flat", mode=0o755, tamper=None):
        files = {"runtime/authority.py": AUTHORITY_MODULE, "runtime/update.py": UPDATE_MODULE % layout}
        manifest = {"bin/process": {"mode": mode}}
        for key, data in files.items():
            (self.dist / ".process" / key).write_bytes(data)
            manifest[key] = {"sha256": hashlib.sha256(data).hexdigest()}
        if tamper:
            (self.dist / ".process" / tamper).write_bytes(b"INSTALL_LAYOUT = 'flat'  # changed\n")
        raw = json.dumps({"files": manifest}).encode()
        (self.dist / ".process/release-manifest.json").write_bytes(raw)
        return raw

    def update(self, verify_code=0):
        update = self.helper["update"]
        run = Mock(return_value=Mock(returncode=verify_code))
        with patch.dict(update.__globals__, __file__=str(self.dist / "bin/director-process-update")), \
                patch.dict(os.environ, {"HOME": str(self.home)}), patch.object(subprocess, "run", run):
            try:
                return update(), run
            except Exception:
                self.run = run
                raise


class UpdateTests(Fixture):
    def test_a_trusted_flat_release_is_installed_with_the_publishers_keys(self):
        raw = self.publish()
        result, run = self.update()
        self.assertEqual(result, "installed:" + str(self.dist.resolve() / "process-release.allowed-signers"))
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ["ssh-keygen", "-Y", "verify"])
        self.assertEqual(argv[argv.index("-n") + 1], "herdr-process-event-v1")
        signed = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(signed, {"namespace": "process-release", "digest": hashlib.sha256(raw).hexdigest()})
        self.assertEqual((self.home / ".process").stat().st_mode & 0o777, 0o700)

    def test_each_failed_gate_refuses_before_anything_is_installed(self):
        cases = [
            (dict(), 1, "untrusted process release"),
            (dict(tamper="runtime/update.py"), 0, "invalid installer module: update"),
            (dict(mode=0o644), 0, "missing executable process entry"),
            (dict(layout="nested"), 0, "signed flat-layout"),
        ]
        for kwargs, code, message in cases:
            with self.subTest(message=message):
                self.publish(**kwargs)
                with self.assertRaisesRegex(ValueError, message):
                    self.update(verify_code=code)


class CommandLineTests(unittest.TestCase):
    def invoke(self, argv, home, run=None):
        out = io.StringIO()
        with patch.object(sys, "argv", ["director-process-update", *argv]), patch.dict(os.environ, {"HOME": str(home)}), \
                contextlib.redirect_stdout(out), contextlib.ExitStack() as stack:
            if run:
                stack.enter_context(patch.object(subprocess, "run", run))
            try:
                runpy.run_path(str(PROGRAM), run_name="__main__")
                return None, out.getvalue()
            except SystemExit as stop:
                return stop.code, out.getvalue()

    def test_it_installs_the_shipped_release_and_prints_its_digest(self):
        with tempfile.TemporaryDirectory() as home:
            code, text = self.invoke([], home)
            self.assertIsNone(code)
            self.assertRegex(text.strip(), "^[0-9a-f]{64}$")
            self.assertTrue((Path(home) / ".process/bin/process").exists())

    def test_arguments_and_failed_verification_end_with_a_message_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(self.invoke(["x"], home)[0], "director-process-update takes no arguments")
            failing = Mock(side_effect=subprocess.TimeoutExpired("ssh-keygen", 15))
            self.assertIn("ssh-keygen", self.invoke([], home, failing)[0])
            self.assertEqual(self.invoke([], home, Mock(return_value=Mock(returncode=1)))[0], "untrusted process release")


if __name__ == "__main__":
    unittest.main()
