import contextlib
import io
import json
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


def page(*nodes):
    return {"data": {"repositoryOwner": {"projectV2": {"items": {"nodes": list(nodes)}}}}}


def item(status, content):
    return {"fieldValueByName": {"name": status} if status else None, "content": content}


def issue(number, *pulls, repository="org/demo"):
    return {"__typename": "Issue", "number": number, "repository": {"nameWithOwner": repository},
            "closedByPullRequestsReferences": {"nodes": [{"number": n, "state": s} for n, s in pulls]}}


class DoneGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.scripts = self.root / "kit/scripts"
        self.scripts.mkdir(parents=True)
        self.module = runpy.run_path(str(SCRIPTS / "done-guard.py"))
        self.main = self.module["main"]
        # as if the script sat in a folder with no config.json beside it, so project.json is read as written
        self.here = patch.dict(self.main.__globals__, __file__=str(self.scripts / "done-guard.py"))
        self.here.start()
        self.addCleanup(self.here.stop)
        self.addCleanup(os.chdir, os.getcwd())
        for number in self.module["SIGNALS"]:
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.checkout = self.root / "checkout"
        (self.checkout / ".process").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.checkout)], check=True)
        os.chdir(self.checkout)
        self.gh = []
        self.pages = []

    def project(self, value):
        (self.checkout / ".process/project.json").write_text(value if isinstance(value, str) else json.dumps(value))

    def fake_gh(self, code=0, out=None, err=b""):
        original = self.module["run_child"]

        def run_child(argv, what):
            if argv[0] != "gh":
                return original(argv, what)
            self.gh.append(argv)
            body = json.dumps(self.pages).encode() if out is None else out
            return code, body, err
        return patch.dict(self.main.__globals__, run_child=run_child)

    def call(self, *argv):
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.main(list(argv))
        return code, out.buffer.getvalue().decode(), err.getvalue()

    TRACKER = {"owner": "org", "number": 3, "statusField": "Status"}

    def test_main_lists_each_done_item_whose_closing_pull_request_is_not_merged(self):
        self.project({"tracker": self.TRACKER, "repository": {"slug": "org/demo"}})
        self.pages = [page(item("Done", issue(1, (10, "MERGED"), (11, "CLOSED"))), item("Done", issue(2)),
                           item("Done", issue(3, (12, "OPEN"), (13, "CLOSED"))), item("Todo", issue(4)), item(None, issue(5))),
                      page(item("Done", {"__typename": "PullRequest", "number": 6, "state": "OPEN",
                                         "repository": {"nameWithOwner": "org/other"}}),
                           item("Done", {"__typename": "PullRequest", "number": 7, "state": "MERGED",
                                         "repository": {"nameWithOwner": "org/other"}}),
                           item("Done", {"__typename": "DraftIssue", "title": "split\nline   \"q\""}))]
        with self.fake_gh():
            code, out, err = self.call()
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(out.splitlines(), ["org/demo#2: no PR", "org/demo#3: PR #12 OPEN, PR #13 CLOSED",
                                            "org/other#6: PR #6 OPEN", 'draft "split\\nline \\u2028 \\"q\\"": no PR'])
        argv = self.gh[0]
        self.assertEqual(argv[:5], ["gh", "api", "graphql", "--paginate", "--slurp"])
        for word in ("owner=org", "number=3", "filter=repo:org/demo \"Status\":\"Done\"", "field=Status"):
            self.assertIn(word, argv)
        self.project({"tracker": dict(self.TRACKER, doneStatus="Shipped")})
        self.pages = [page(item("Shipped", issue(9)), item("Done", issue(8)))]
        with self.fake_gh():
            self.assertEqual(self.call(), (1, "org/demo#9: no PR\n", ""))
        self.assertIn("filter=\"Status\":\"Shipped\"", self.gh[-1])
        self.pages = [page(item("Done", issue(1, (10, "MERGED"))))]
        with self.fake_gh():
            self.assertEqual(self.call(), (0, "", ""))

    def shared_release_settings(self):
        self.here.stop()
        self.addCleanup(self.here.start)
        self.project({"tracker": self.TRACKER, "repository": {"slug": "org/demo"}})
        self.pages = [page(item("Done", issue(2)))]
        with self.fake_gh():
            self.assertEqual(self.call(), (1, "org/demo#2: no PR\n", ""))
        self.assertIn('filter=repo:org/demo "Status":"Done"', self.gh[-1])

    def test_main_exits_zero_without_a_tracker_and_two_for_every_refused_input(self):
        self.project({"repository": {"slug": "org/demo"}})
        with self.fake_gh():
            self.assertEqual(self.call(), (0, "", ""))
            self.assertEqual(self.gh, [])
            self.assertEqual(self.call("extra")[0:2], (2, ""))
            long = "x" * 513
            cases = [
                ("{", "can't read"), ({"tracker": None}, "can't read"), ({"tracker": {"owner": "org"}}, "can't read"),
                ({"tracker": dict(self.TRACKER, owner="")}, "tracker.owner must be a string"),
                ({"tracker": dict(self.TRACKER, statusField=long)}, "tracker.statusField"),
                ({"tracker": dict(self.TRACKER, doneStatus="Do\x00ne")}, "tracker.doneStatus"),
                ({"tracker": dict(self.TRACKER, number=True)}, "tracker.number must be an integer"),
                ({"tracker": dict(self.TRACKER, number=0)}, "tracker.number must be an integer"),
                ({"tracker": self.TRACKER, "repository": {"slug": "noslash"}}, "repository.slug must be a path"),
                ({"tracker": self.TRACKER, "repository": {}}, "can't read"),
            ]
            for value, message in cases:
                with self.subTest(value):
                    self.project(value)
                    code, out, err = self.call()
                    self.assertEqual((code, out), (2, ""))
                    self.assertTrue(err.startswith("done-guard: can't read "), err)
                    self.assertIn(message, err)
            self.assertEqual(self.gh, [])
            os.chdir(self.root)
            code, _, err = self.call()
            self.assertEqual(code, 2)
            self.assertIn("not in a git worktree", err)
        os.chdir(self.checkout)
        self.gh_failures()
        self.shared_release_settings()

    def gh_failures(self):
        self.project({"tracker": self.TRACKER})
        for kwargs, message in (({"code": 1, "err": b"boom\n"}, "gh api graphql failed: boom"),
                                ({"out": b"\xff"}, "returned unexpected output"),
                                ({"out": b"not json"}, "returned unexpected output"),
                                ({"out": b'[{"data": null}]'}, "returned unexpected output"),
                                ({"out": json.dumps([page(item("Done", {"__typename": "Issue"}))]).encode()},
                                 "returned unexpected output")):
            with self.subTest(message), self.fake_gh(**kwargs):
                code, out, err = self.call()
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(err.count("\n"), 1)
                self.assertIn(message, err)

    def test_main_reports_a_signal_or_a_closed_output_after_stopping_cleanly(self):
        self.project({"tracker": self.TRACKER})
        for number in self.module["SIGNALS"]:
            def stopped():
                raise self.module["Interrupted"](number)
            with self.subTest(number), patch.dict(self.main.__globals__, run=stopped):
                code, out, err = self.call()
                self.assertEqual((code, out), (128 + number, ""))
                self.assertEqual(err, "done-guard: interrupted by %s\n" % signal.Signals(number).name)
        with self.assertRaises(self.module["Interrupted"]) as raised:
            self.module["interrupt"](signal.SIGTERM, None)
        self.assertEqual(raised.exception.number, signal.SIGTERM)
        self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)

        def closed():
            raise BrokenPipeError()
        with patch.dict(self.main.__globals__, run=closed), patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO())):
            with patch.dict(self.main.__globals__, discard_output=lambda: None):
                code, _, err = self.call()
        self.assertEqual((code, err), (2, "done-guard: output closed\n"))

    def test_run_child_ends_and_waits_for_its_child_when_a_signal_interrupts_it(self):
        run_child = self.module["run_child"]
        self.assertEqual(run_child([sys.executable, "-c", "import sys; sys.stdout.write('o'); sys.stderr.write('e'); "
                                                         "sys.exit(4)"], "python"), (4, b"o", b"e"))
        with self.assertRaises(self.module["Refused"]) as raised:
            run_child([str(self.root / "absent")], "the thing")
        self.assertIn("can't run the thing", str(raised.exception))
        started = []
        real = subprocess.Popen

        def popen(*args, **options):
            started.append(real(*args, **options))
            return started[-1]
        waits = []
        real_wait = real.wait

        def wait(child, timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                raise subprocess.TimeoutExpired("child", timeout)
            return real_wait(child, timeout)
        with patch.object(subprocess, "Popen", popen), \
                patch.object(real, "communicate", side_effect=self.module["Interrupted"](2)), \
                patch.object(real, "wait", wait):
            with self.assertRaises(self.module["Interrupted"]):
                run_child([sys.executable, "-c", "import time; time.sleep(30)"], "sleeper")
        self.assertEqual(started[0].poll() is not None, True)
        self.assertEqual(waits[0], 5)

    def test_listed_lines_and_say_escape_control_characters_and_survive_a_closed_stderr(self):
        say = self.module["say"]
        self.assertEqual(self.module["plain"]("a\x01b "), "a\\u0001b\\u2029")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            say("two\nlines\x07")
        self.assertEqual(err.getvalue(), "done-guard: two lines\\u0007\n")

        class Broken:
            def write(self, text):
                raise OSError("closed")
        with patch.object(sys, "stderr", Broken()):
            say("quiet")
        with patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO())):
            self.module["discard_output"]()
