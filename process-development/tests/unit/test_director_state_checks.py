import contextlib
import copy
import datetime
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
AT = "2026-12-01T12:00:00+00:00"


def assignment(task=1, **changes):
    value = {"task": task, "pane": "p1", "agent": "codex", "role": "dev", "started": AT, "budgetMinutes": 30,
             "lastReport": {"at": AT, "summary": "ok"}, "waits": [], "blockers": [], "decisions": [],
             "relaunchFailures": 0}
    value.update(changes)
    return value


def action(identifier="a-1", phase="before", **changes):
    value = {"id": identifier, "phase": phase, "at": AT, "task": 1, "action": "launch",
             "result": None if phase == "before" else "done"}
    value.update(changes)
    return value


class DirectorStateChecks(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.ds = runpy.run_path(str(SCRIPTS / "director-state.py"))
        self.failure = self.ds["Failure"]
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.state = {"version": 1, "assignments": [assignment()], "actions": [action()]}

    def refusal(self, state, text):
        with self.assertRaises(self.failure) as caught:
            self.ds["check_state"](state)
        self.assertIn(text, str(caught.exception))

    def test_check_state_accepts_a_whole_state_and_names_the_first_broken_rule(self):
        self.ds["check_state"](self.state)
        mutations = [
            ("not an object", lambda s: [], "is not a JSON object"),
            ("extra key", lambda s: dict(s, extra=1), "extra is not a state key"),
            ("version", lambda s: dict(s, version=True), "version must be 1"),
            ("assignments list", lambda s: dict(s, assignments={}), "assignments must be a list"),
            ("control character", lambda s: dict(s, actions=[action(result=None, action="a\x07")]),
             "holds a control character"),
            ("duplicate task", lambda s: dict(s, assignments=[assignment(), assignment()]), "#1 is assigned twice"),
            ("secret", lambda s: dict(s, assignments=[assignment(lastReport={"at": AT, "summary": "token: abc"})]),
             "holds a credential"),
            ("assignment not object", lambda s: dict(s, assignments=[3]), "each an assignment must be a JSON object"),
            ("assignment extra key", lambda s: dict(s, assignments=[dict(assignment(), zzz=1)]),
             "zzz is not an assignment key"),
            ("assignment missing", lambda s: dict(s, assignments=[{k: v for k, v in assignment().items()
                                                                  if k != "role"}]), "has no role"),
            ("task", lambda s: dict(s, assignments=[assignment(task=0)]), "task must be a whole number"),
            ("pane text", lambda s: dict(s, assignments=[assignment(pane=" ")]), "pane must be one line"),
            ("agent tab", lambda s: dict(s, assignments=[assignment(agent="a\tb")]), "agent must be one line"),
            ("pane dash", lambda s: dict(s, assignments=[assignment(pane="-x")]), "pane must not start with -"),
            ("started", lambda s: dict(s, assignments=[assignment(started="2026-12-01T12:00:00")]),
             "started must be an ISO 8601"),
            ("started type", lambda s: dict(s, assignments=[assignment(started=5)]), "started must be an ISO"),
            ("started junk", lambda s: dict(s, assignments=[assignment(started="junk")]), "started must be an ISO"),
            ("budget", lambda s: dict(s, assignments=[assignment(budgetMinutes=0)]), "budgetMinutes must be"),
            ("report keys", lambda s: dict(s, assignments=[assignment(lastReport={"at": AT})]),
             "a lastReport has no summary"),
            ("report content", lambda s: dict(s, assignments=[assignment(lastReport={"at": AT, "summary": 3})]),
             "lastReport must have an ISO 8601 at and a summary"),
            ("list", lambda s: dict(s, assignments=[assignment(waits="x")]), "waits must be a list of text"),
            ("list item", lambda s: dict(s, assignments=[assignment(blockers=[1])]), "blockers must be a list"),
            ("failures", lambda s: dict(s, assignments=[assignment(relaunchFailures=-1)]), "relaunchFailures"),
            ("null report is fine then bad action id", lambda s: dict(s, assignments=[assignment(lastReport=None)],
                                                                      actions=[action(identifier="")]),
             "an action's id must be one line"),
            ("phase", lambda s: dict(s, actions=[action(phase="before", result=None) | {"phase": "x"}]),
             "phase must be before or after"),
            ("action time", lambda s: dict(s, actions=[action(at="nope")]), "an action must have an ISO"),
            ("action task", lambda s: dict(s, actions=[action(task=0)]), "an action must have an ISO"),
            ("before with result", lambda s: dict(s, actions=[action(result="x")]), "result must be null before"),
            ("after without result", lambda s: dict(s, actions=[action(phase="after", result=None)]),
             "result must be null before"),
            ("after non-text result", lambda s: dict(s, actions=[action(phase="after", result=4)]),
             "result must be null before"),
        ]
        for name, mutate, text in mutations:
            with self.subTest(name):
                self.refusal(mutate(copy.deepcopy(self.state)), text)

    def test_write_and_read_state_are_atomic_private_and_refuse_bad_content(self):
        path = self.tmp / "state.json"
        self.ds["write_state"](path, self.state)
        self.assertEqual(self.ds["read_state"](path), self.state)
        self.assertEqual(os.listdir(self.tmp), ["state.json"])
        saved = path.read_bytes()
        secret = dict(self.state, assignments=[assignment(lastReport={"at": AT, "summary": "ghp_" + "a" * 30})])
        broken = dict(self.state, version=2)
        huge = dict(self.state, actions=[action(phase="after", result=" " * (1 << 20))])
        for name, bad, text in (("secret", secret, "holds a GitHub token"), ("format", broken, "version must be 1"),
                                ("size", huge, "over 1048576 bytes")):
            with self.subTest(name):
                with self.assertRaises(self.failure) as caught:
                    self.ds["write_state"](path, bad)
                self.assertIn(text, str(caught.exception))
                self.assertIn("nothing was written", str(caught.exception))
        with self.subTest("missing folder"):
            with self.assertRaises(self.failure) as caught:
                self.ds["write_state"](self.tmp / "gone" / "s.json", self.state)
            self.assertIn("can't be written", str(caught.exception))
        with self.subTest("replace fails"), patch.object(os, "replace", side_effect=PermissionError(13, "no")):
            with self.assertRaises(self.failure):
                self.ds["write_state"](path, self.state)
            self.assertEqual(sorted(os.listdir(self.tmp)), ["state.json"])
        with self.subTest("unparsable file"):
            path.write_text(json.dumps(dict(self.state, version=9)))
            with self.assertRaises(self.failure) as caught:
                self.ds["read_state"](path)
            self.assertIn("state file %s version must be 1" % path, str(caught.exception))
        path.write_bytes(saved)

    def test_record_appends_before_then_after_and_refuses_misuse_without_writing(self):
        path = self.tmp / "state.json"
        path.write_text(json.dumps({"version": 1, "assignments": [], "actions": []}))
        now = lambda: datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.timezone.utc)
        out = io.StringIO()
        record = self.ds["record"]
        self.assertEqual(record(path, "before", "go-1", 4, "fix", None, now, out), 0)
        self.assertEqual(record(path, "after", "go-1", None, None, "merged", now, out), 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "recorded before go-1 #4 fix at 2026-12-01T12:00:00+00:00: ok",
            "recorded after go-1 #4 fix at 2026-12-01T12:00:00+00:00: ok"])
        actions = json.loads(path.read_text())["actions"]
        self.assertEqual([(a["phase"], a["result"], a["task"]) for a in actions], [("before", None, 4),
                                                                                 ("after", "merged", 4)])
        saved = path.read_bytes()
        for args, text in (
                (("after", "go-1", None, None, "again"), "already has an after"),
                (("before", "go-1", 4, "fix", None), "already has a before"),
                (("after", "other", None, None, "x"), "has no before entry"),
                (("before", "Bad_Id", 1, "fix", None), "must be lowercase letters"),
                (("before", "a" * 65, 1, "fix", None), "at most 64 characters"),
                (("before", "ok-id", 1, "dance", None), "is not one of launch")):
            with self.subTest(text), self.assertRaises(self.failure) as caught:
                record(path, args[0], args[1], args[2], args[3], args[4], now, out)
            self.assertIn(text, str(caught.exception))
            self.assertEqual(path.read_bytes(), saved)

    def test_decide_waits_for_the_first_limit_hit_and_launches_within_limits(self):
        project = self.tmp / "project.json"
        project.write_text("{}")
        folder = self.tmp / "settings"
        folder.mkdir()
        (folder / "director.json").write_text(json.dumps({"openPrLimit": 2, "apiFloorPoints": 100,
            "loadCeilings": [{"from": "09:00", "to": "17:00", "ceiling": 4}, {"from": "17:00", "to": "09:00",
                                                                             "ceiling": 8}]}))
        day = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc)
        night = day.replace(hour=20)
        ok = {"openPrs": 1, "load": 3.5, "freeMemoryGiB": 16, "apiPoints": 500}
        decide = self.ds["decide"]
        table = [
            (dict(ok, openPrs=2), day, "wait", "2 open PRs that aren't Ready, at the limit of 2"),
            (dict(ok, load=5), day, "wait", "load 5 over the ceiling of 4"),
            (dict(ok, load=5), night, "launch", "within every limit"),
            (dict(ok, apiPoints=50), day, "wait", "API budget 50 points under the floor of 100 points"),
            (ok, day, "launch", "within every limit"),
        ]
        for observed, now, verdict, reason in table:
            with self.subTest(reason, load=observed["load"]):
                self.assertEqual(decide(observed, now, str(project), str(folder)), (verdict, reason))
        for bad in ([], {"openPrs": 1}, dict(ok, openPrs=1.5), dict(ok, load=-1), dict(ok, apiPoints=True)):
            with self.subTest(bad=bad), self.assertRaises(self.failure):
                decide(bad, day, str(project), str(folder))
        with self.assertRaises(self.failure) as caught:
            decide(ok, day, str(project), "relative/folder")
        self.assertIn("not an absolute path", str(caught.exception))

    def test_main_dispatches_check_decide_record_and_resume(self):
        main, parser = self.ds["main"], self.ds["parser"]
        state = self.tmp / "s.json"
        state.write_text(json.dumps({"version": 1, "assignments": [], "actions": []}))
        observed = self.tmp / "o.json"
        observed.write_text(json.dumps({"openPrs": 0, "load": 0, "freeMemoryGiB": 9, "apiPoints": 5000}))

        def run(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(parser().parse_args([str(a) for a in argv]))
            return out.getvalue()

        self.assertEqual(run("check", "--state", state), "ok\n")
        project, folder = self.tmp / "project.json", self.tmp / "folder"
        project.write_text("{}")
        folder.mkdir()
        (folder / "director.json").write_text('{"loadCeilings": []}')
        original = main.__globals__["decide"]
        with patch.dict(main.__globals__, {"decide": lambda seen, now: original(seen, now, str(project),
                                                                               str(folder))}):
            self.assertEqual(run("decide", "--observed", observed, "--at", AT), "launch: within every limit\n")
        self.assertIn("recorded before t-1 #3 wait at 2026-12-01T12:00:00+00:00: ok",
                      run("record", "--state", state, "--phase", "before", "--id", "t-1", "--task", "3",
                          "--action", "wait", "--at", AT))
        lock = self.tmp / "s.json.lock"
        self.assertEqual(oct(lock.stat().st_mode & 0o777), "0o600")
        self.assertIn("recorded after t-1", run("record", "--state", state, "--phase", "after", "--id", "t-1",
                                                "--result", "fine", "--at", AT))
        for argv, text in ((("decide", "--observed", observed, "--at", "2026-12-01T12:00:00"), "UTC offset"),
                           (("record", "--state", state, "--phase", "before", "--id", "z"), "before requires")):
            with self.subTest(text), self.assertRaises(self.failure) as caught:
                run(*argv)
            self.assertIn(text, str(caught.exception))
        with self.subTest("symlinked state"):
            link = self.tmp / "link.json"
            link.symlink_to(state)
            with self.assertRaises(self.failure) as caught:
                run("record", "--state", link, "--phase", "after", "--id", "t-1", "--result", "x")
            self.assertIn("unsafe Director trace file", str(caught.exception))
        with self.subTest("unsafe lock"):
            state.with_name("w.json.lock").write_text("")
            state.with_name("w.json.lock").chmod(0o666)
            with self.assertRaises(self.failure) as caught:
                run("record", "--state", state.with_name("w.json"), "--phase", "after", "--id", "t-1",
                    "--result", "x")
            self.assertIn("unsafe Director trace lock", str(caught.exception))
        with self.subTest("resume reads the broker brief"), patch.dict(main.__globals__, {
                "request": lambda *a: {"brief": {"asked": list(a)}}}):
            self.assertEqual(json.loads(run("resume")), {"asked": ["resume"]})
