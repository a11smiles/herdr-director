import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class GhProcessTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.gp = runpy.run_path(str(SCRIPTS / "gh_process.py"))
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        env = patch.dict(os.environ, {"PATH": "%s%s%s" % (self.bin, os.pathsep, os.environ["PATH"])})
        env.start()
        self.addCleanup(env.stop)

    def fake_gh(self, script):
        path = self.bin / "gh"
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def test_gh_parses_json_raw_bytes_and_runs_in_the_given_folder(self):
        self.fake_gh('echo "{\\"args\\": \\"$*\\", \\"cwd\\": \\"$(pwd -P)\\"}"\n')
        value = self.gp["gh"]("api", "x", cwd=str(self.tmp))
        self.assertEqual(value, {"args": "api x", "cwd": str(self.tmp)})
        self.assertEqual(self.gp["gh"]("a", "b", parse=False).startswith(b'{"args": "a b"'), True)
        self.fake_gh("printf '\\377'\n")
        with self.assertRaises(self.gp["Failure"]) as caught:
            self.gp["gh"]("api", "x")
        self.assertIn("returned output that isn't UTF-8 JSON", str(caught.exception))
        self.assertEqual(self.gp["gh"]("api", "x", parse=False), b"\xff")

    def test_failures_are_classified_as_rate_limited_not_found_or_plain(self):
        classes = {name: self.gp[name] for name in ("Failure", "NotFound", "RateLimited")}
        cases = [
            ("echo 'gh: Not Found (HTTP 404)' >&2; exit 1", "NotFound", "gh api x failed (exit 1): gh: Not Found (HTTP 404)"),
            ("echo 'Could not resolve to an issue or pull request with the number of 9.' >&2; exit 1", "NotFound", None),
            ("echo 'API rate limit exceeded' >&2; exit 1", "RateLimited", None),
            ("echo 'secondary rate limit' >&2; exit 1", "RateLimited", None),
            ("exit 75", "RateLimited", "exit 75"),
            ("printf 'bad \\377 bytes' >&2; exit 2", "Failure", "bad \ufffd bytes"),
        ]
        for script, kind, text in cases:
            with self.subTest(script=script):
                self.fake_gh(script + "\n")
                with self.assertRaises(classes["Failure"]) as caught:
                    self.gp["gh"]("api", "x")
                self.assertIs(type(caught.exception), classes[kind])
                if text:
                    self.assertIn(text, str(caught.exception))

    def test_run_stops_the_whole_process_group_on_timeout_interrupt_and_ignored_sigterm(self):
        marker = self.tmp / "grandchild.pid"
        self.fake_gh("sleep 60 &\necho $! > '%s'\nwait\n" % marker)
        with self.assertRaises(self.gp["Failure"]) as caught:
            self.gp["run"](("api", "slow"), timeout=0.5)
        self.assertEqual(str(caught.exception), "gh api slow timed out after 0.5 seconds")
        pid = int(marker.read_text())
        self.assertFalse(self.alive(pid))
        marker.unlink()
        with patch.object(subprocess.Popen, "communicate", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.gp["run"](("api", "slow"))
        stubborn = self.tmp / "stubborn.pid"
        self.fake_gh("trap '' TERM\nsleep 60 &\necho $! > '%s'\nwait\nsleep 60\n" % stubborn)
        with patch.dict(self.gp["stop_gh"].__globals__, {"STOP_WAIT": 0.3}):
            with self.assertRaises(self.gp["Failure"]):
                self.gp["run"](("api", "slow"), timeout=0.7)
        self.assertFalse(self.alive(int(stubborn.read_text())))

    def alive(self, pid):
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            subprocess.run(["sleep", "0.05"])
        os.kill(pid, signal.SIGKILL)
        return True

    def test_missing_gh_and_vanished_process_groups_are_reported_not_raised(self):
        with patch.dict(os.environ, {"PATH": str(self.tmp)}):
            with self.assertRaises(self.gp["Failure"]) as caught:
                self.gp["run"](("api", "x"))
        self.assertIn("can't run gh", str(caught.exception))
        child = subprocess.Popen(["true"], start_new_session=True)
        child.wait()
        self.assertFalse(self.gp["signal_group"](child, signal.SIGTERM))

    def test_product_owner_login_accepts_only_a_github_login_in_an_object(self):
        owner, Failure = self.gp["product_owner_login"], self.gp["Failure"]
        self.assertEqual(owner({"productOwnerLogin": "a-b1"}), "a-b1")
        self.assertIsNone(owner({}))
        for bad in ([], {"productOwnerLogin": 3}, {"productOwnerLogin": ""}, {"productOwnerLogin": "-x"},
                    {"productOwnerLogin": "a" * 40}, {"productOwnerLogin": "a b"}):
            with self.subTest(bad=bad), self.assertRaises(Failure):
                owner(bad)
