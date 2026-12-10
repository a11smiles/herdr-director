import contextlib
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


def record(sha="s1", titles=("first step", "second step")):
    return {"criteria": [{"text": t} for t in titles], "approved": {"sha256": sha, "version": 2}}


class PlanTabTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.tab = runpy.run_path(str(SCRIPTS / "plan_tab.py"))
        self.review = self.tab["plan_review"]
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.calls = self.root / "calls.log"
        self.fake = self.root / "director-plan"
        self.set_plan("exit 0")
        self.current = record()
        self.patches = [
            patch.object(self.review, "repository_root", lambda: str(self.root)),
            patch.object(self.review, "fetch_issue", lambda root, number: ("title", "body")),
            patch.object(self.review, "require_record", lambda root, number, title, body: (None, self.current)),
            patch.object(self.review, "require_current_approval", lambda *a: None),
            patch.dict(self.tab["run_director_plan"].__globals__, {"DIRECTOR_PLAN": str(self.fake)}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def set_plan(self, tail):
        self.fake.write_text("#!/bin/sh\necho \"$@\" >> '%s'\n%s\n" % (self.calls, tail))
        self.fake.chmod(0o755)

    def main(self, *argv, terminal="T1"):
        out, err = io.StringIO(), io.StringIO()
        env = {"HC_TERMINAL_ID": terminal} if terminal else {"HC_TERMINAL_ID": ""}
        with patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.tab["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def tab_state(self):
        return json.loads((self.root / ".plans/plan-tab/terminal-T1.json").read_text())

    def test_submit_clears_sends_every_step_idle_and_records_the_approval_identity(self):
        code, out, err = self.main("submit", "12")
        self.assertEqual((code, out, err), (0, "plan-tab: #12 submitted 2 steps\n", ""))
        self.assertEqual(self.calls.read_text().splitlines(), ["clear", "step 1 idle first step",
                                                               "step 2 idle second step"])
        state = self.tab_state()
        self.assertEqual((state["issue"], state["approved"], state["titles"]),
                         (12, {"sha256": "s1", "version": 2}, ["first step", "second step"]))
        self.assertEqual(state["steps"], [{"state": "pending", "before": "pending"}] * 2)
        self.current = record(titles=())
        self.assertEqual(self.main("submit", "12"), (0, "plan-tab: #12 nothing sent: the plan has no steps\n", ""))
        self.set_plan("echo broken >&2\nexit 4")
        self.current = record()
        code, out, err = self.main("submit", "12")
        self.assertEqual((code, out), (3, ""))
        self.assertEqual(err, "plan-tab: #12 failed at clear: director-plan exited 4: broken\n")

    def test_update_moves_one_step_and_refuses_unknown_states_steps_issues_and_changed_plans(self):
        self.main("submit", "12")
        self.calls.write_text("")
        self.assertEqual(self.main("update", "12", "2", "in progress"),
                         (0, "plan-tab: #12 step 2: pending -> in progress\n", ""))
        self.assertEqual(self.calls.read_text(), "step 2 working second step\n")
        self.assertEqual(self.tab_state()["steps"][1], {"state": "in progress", "before": "pending"})
        self.calls.write_text("")
        self.assertEqual(self.main("update", "12", "2", "in progress")[1], "plan-tab: #12 step 2: pending -> in progress\n")
        self.assertEqual(self.calls.read_text(), "")
        refusals = [
            (("update", "12", "1", "stuck"), "unknown state 'stuck'"),
            (("update", "12", "3", "done"), "step 3 is not in the plan record (steps 1 to 2)"),
            (("update", "12", "x", "done"), "step x is not in the plan record"),
            (("update", "13", "1", "done"), "the plan was not submitted in this terminal"),
        ]
        for argv, text in refusals:
            with self.subTest(argv=argv):
                code, out, err = self.main(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(text, err)
        self.current = record(sha="s2")
        self.assertIn("the approved plan changed since it was submitted", self.main("update", "12", "1", "done")[2])
        self.current = record(titles=("first step", "renamed"))
        self.assertEqual(self.main("update", "12", "1", "done")[0], 2)
        self.current = record()
        (self.root / ".plans/plan-tab/terminal-T1.json").unlink()
        self.assertIn("the plan was not submitted in this terminal", self.main("update", "12", "1", "done")[2])

    def test_clear_removes_the_terminals_state_and_other_commands_are_usage_or_skipped(self):
        self.main("submit", "12")
        self.assertEqual(self.main("clear", "13")[0], 2)
        self.assertEqual(self.main("clear", "12"), (0, "plan-tab: #12 cleared\n", ""))
        self.assertFalse((self.root / ".plans/plan-tab/terminal-T1.json").exists())
        self.assertEqual(self.main("clear", "12")[0], 2)
        usage = self.tab["USAGE"] + "\n"
        for argv in ((), ("bogus",)):
            self.assertEqual(self.main(*argv), (1, "", usage))
        for argv in (("submit",), ("submit", "1", "2"), ("update", "1"), ("clear",), ("submit", "x"),
                     ("submit", "0")):
            with self.subTest(argv=argv):
                code, out, err = self.main(*argv)
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(err.splitlines()[0][:6], "usage:")
        self.calls.write_text("")
        self.assertEqual(self.main("submit", "12", terminal=None), (0, self.tab["SKIPPED"] + "\n", ""))
        self.assertEqual(self.calls.read_text(), "")
        self.assertIsNone(self.tab["herdr_terminal"]({}))
        self.assertEqual(self.tab["herdr_terminal"]({"HC_TERMINAL_ID": "x"}), "x")

    def test_missing_director_plan_and_plan_review_refusals_keep_their_exit_codes(self):
        run = self.tab["run_director_plan"]
        self.fake.unlink()
        with self.assertRaises(self.tab["Stop"]) as caught:
            run(7, "clear", ["clear"])
        self.assertEqual(caught.exception.code, 3)
        self.assertIn("plan-tab: #7 failed at clear:", str(caught.exception))
        refusal = self.review.Refused("plan-review: no plan", 2)
        with patch.object(self.review, "fetch_issue", side_effect=refusal):
            code, out, err = self.main("clear", "7")
        self.assertEqual((code, out, err), (2, "", "plan-tab: #7 refused: no plan\n"))
        with patch.object(self.review, "fetch_issue", side_effect=self.review.Refused("boom", 3)):
            self.assertEqual(self.main("update", "7", "1", "done")[0], 3)
