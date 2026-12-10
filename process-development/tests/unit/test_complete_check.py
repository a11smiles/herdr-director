import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
HEAD = "a" * 40
SLUG = "Org/Repo"


def view(body="Closes #5", head=HEAD, refs=None):
    return {"headRefOid": head, "body": body, "closingIssuesReferences": refs or []}


def reference(number=5, owner="org", name="repo"):
    return {"number": number, "repository": {"owner": {"login": owner}, "name": name}}


class CompleteCheckTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.cc = runpy.run_path(str(SCRIPTS / "complete-check.py"))
            self.gate = self.cc["load_gate"](str(SCRIPTS))
        self.Bad = self.gate.BadInput
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_lane_and_qa_line_rules_name_the_failed_criterion(self):
        lane, qa = self.cc["lane"], self.cc["check_qa_line"]
        self.assertEqual(lane("5", "x\n- Lane: Standard extra\n"), ("Standard", []))
        self.assertEqual(lane("5", "no lane"), (None, ["DoC 3: task #5 has 0 Lane: lines, not 1"]))
        self.assertEqual(lane("5", "Lane: High\n* Lane: Trivial"), (None, ["DoC 3: task #5 has 2 Lane: lines, not 1"]))
        self.assertEqual(lane("5", "Lane: Huge"), (None, ["DoC 3: task #5's lane Huge isn't one of Trivial, Standard, High"]))
        short = self.gate.SHORT_SHA
        self.assertEqual(qa(["QA: PASS at " + HEAD], HEAD, short), [])
        self.assertEqual(qa(["nothing"], HEAD, short), ["DoC 3: the PR body has no line QA: PASS at " + HEAD])
        self.assertEqual(qa(["QA: PASS at " + HEAD, "QA: PASS at " + "b" * 40], HEAD, short),
                         ["DoC 3: QA: PASS at %s is not the PR head %s" % ("b" * 40, HEAD)])
        self.assertEqual(qa(["QA: PASS at abcdef1", " QA: PASS at " + HEAD], HEAD, short),
                         ["DoC 3: QA: PASS at abcdef1 is a short SHA, not the PR head " + HEAD])

    def test_check_gate_passes_on_the_exact_success_line_and_passes_on_failures(self):
        scripts = self.tmp / "scripts"
        scripts.mkdir()
        script = scripts / "qa-gate-check"
        check_gate = self.cc["check_gate"]
        good = "PR #7: every scripted gate line passes at " + HEAD

        def program(text):
            script.write_text("#!/bin/bash\n" + text)

        program("echo 'needs QA: row'\necho '%s'\n" % good)
        self.assertEqual(check_gate(str(scripts), str(self.tmp), "7", HEAD), [])
        program("echo 'PR #7: something else'\n")
        self.assertEqual(check_gate(str(scripts), str(self.tmp), "7", HEAD),
                         ["DoC 3: qa-gate-check did not confirm PR #7's snapshot at " + HEAD])
        program("echo 'needs QA: skip'\necho 'G1: bad'\necho 'oops' >&2\nexit 1\n")
        self.assertEqual(check_gate(str(scripts), str(self.tmp), "7", HEAD),
                         ["qa-gate-check 7 exited 1:", "G1: bad", "oops"])
        with patch.object(subprocess, "run", side_effect=OSError(2, "gone")):
            self.assertEqual(check_gate(str(scripts), str(self.tmp), "7", HEAD),
                             ["qa-gate-check 7 can't be run: gone"])

    def test_closing_task_prefers_native_references_then_keywords_and_checks_the_repository(self):
        closing, read_pr = self.cc["closing_task"], self.cc["read_pr"]
        self.assertEqual(closing(self.gate, view(refs=[reference(9)]), SLUG), "9")
        self.assertEqual(closing(self.gate, view("Fixes org/repo#6"), SLUG), "6")
        self.assertEqual(closing(self.gate, view("resolves https://github.com/Org/Repo/issues/8"), SLUG), "8")
        table = [
            (view(refs=[reference(1), reference(2)]), "must identify one closing task"),
            (view(refs=[3]), "a closing issue isn't an object"),
            (view(refs=[{"number": 1}]), "closing issue repository isn't an object"),
            (view(refs=[{"number": 1, "repository": {}}]), "closing issue repository owner isn't an object"),
            (view(refs=[reference(0)]), "must be a positive integer"),
            (view(refs=[reference(True)]), "must be a positive integer"),
            (view(refs=[reference(1, owner="other")]), "outside repository Org/Repo"),
            (view("no keywords"), "must identify one closing task"),
            (view("Closes #1 and fixes #2"), "must identify one closing task"),
            (view("Closes #05"), "must be canonical"),
            (view("Closes " + "#" + "1" * 4301), "must be canonical"),
            (view("Closes other/repo#4"), "outside repository Org/Repo"),
            (dict(view(), body=None), "the PR body isn't text"),
            (dict(view(), closingIssuesReferences="x"), "closingIssuesReferences isn't a list"),
        ]
        for value, text in table:
            with self.subTest(text=text, body=value["body"]), self.assertRaises(self.Bad) as caught:
                closing(self.gate, value, SLUG)
            self.assertIn(text, str(caught.exception))
        with patch.object(self.gate, "gh", lambda *a: view()):
            self.assertEqual(read_pr(self.gate, SLUG, "3"), view())
        for value, text in ((view(head="short"), "gave no head SHA"), (view(head=5), "gave no head SHA"),
                            ([], "gh pr view isn't an object")):
            with self.subTest(text=text), patch.object(self.gate, "gh", lambda *a, v=value: v), \
                    self.assertRaises(self.Bad) as caught:
                read_pr(self.gate, SLUG, "3")
            self.assertIn(text, str(caught.exception))

    def run_check(self, task="5", pr="3", views=None, issues=None, gate_lines=(), lane_body="Lane: Standard"):
        views, issues = list(views or [view()]), list(issues or [{"body": lane_body}])
        fed = {"pr": views, "issue": issues}

        def gh(*args):
            queue = fed[args[0]]
            return queue.pop(0) if len(queue) > 1 else queue[0]

        with patch.object(self.gate, "gh", gh), patch.object(self.gate, "repository", lambda root: (SLUG, "main")), \
                patch.dict(self.cc["check"].__globals__, {"check_gate": lambda *a: list(gate_lines)}):
            return self.cc["check"](self.gate, task, pr, "scripts", "root")

    def test_check_orders_the_doc_results_and_detects_a_changed_snapshot(self):
        qa_body = "Closes #5\nQA: PASS at " + HEAD
        self.assertEqual(self.run_check(views=[view(qa_body)]), (HEAD, []))
        self.assertEqual(self.run_check(task="005", views=[view(qa_body)]), (HEAD, []))
        self.assertEqual(self.run_check(task="6"), (HEAD, ["DoC 9: PR #3 closes task #5, not supplied task #6"]))
        self.assertEqual(self.run_check(lane_body="Lane: Trivial"), (HEAD, []))
        self.assertEqual(self.run_check(), (HEAD, ["DoC 3: the PR body has no line QA: PASS at " + HEAD]))
        self.assertEqual(self.run_check(views=[view(qa_body)], gate_lines=["qa-gate-check 3 exited 1:", "G1"],
                                        lane_body="none"),
                         (HEAD, ["qa-gate-check 3 exited 1:", "G1", "DoC 3: task #5 has 0 Lane: lines, not 1"]))
        changed = view(qa_body + "\nmore")
        expected = (HEAD, ["DoC 3: PR #3 or task #5 changed snapshot during complete-check"])
        self.assertEqual(self.run_check(views=[view(qa_body), changed]), expected)
        self.assertEqual(self.run_check(views=[view(qa_body)], issues=[{"body": "Lane: Standard"},
                                                                       {"body": "Lane: Standard\nedit"}]), expected)
        with self.assertRaises(self.Bad):
            self.run_check(issues=[{"body": None}])

    def test_main_prints_problems_the_pass_line_or_one_stderr_line(self):
        main = self.cc["main"]

        def run(argv, outcome=None, fail=None):
            out, err = io.StringIO(), io.StringIO()

            def fake(gate, task, pr, scripts, root):
                if fail:
                    raise fail
                return outcome

            with patch.dict(main.__globals__, {"check": fake, "load_gate": lambda scripts: self.gate}), \
                    contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                return main(argv), out.getvalue(), err.getvalue()

        self.assertEqual(run(["5", "3"], (HEAD, [])), (0, "Task #5, PR #3: complete-check passes at %s\n" % HEAD, ""))
        self.assertEqual(run(["5", "3"], (HEAD, ["DoC 3: x", "DoC 9: y"])), (1, "DoC 3: x\nDoC 9: y\n", ""))
        self.assertEqual(run(["5", "3"], fail=self.Bad("nope")), (2, "", "complete-check: nope\n"))
        for bad in ([], ["1"], ["1", "x"], ["1", "2", "3"], ["1", "1234567890"]):
            with self.subTest(bad=bad):
                self.assertEqual(run(bad), (2, "", self.cc["USAGE"] + "\n"))
        with patch.dict(main.__globals__, {"load_gate": lambda scripts: (_ for _ in ()).throw(OSError(2, "gone"))}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["1", "2"]), 2)
        self.assertIn("qa-gate-check.py can't be loaded: gone", err.getvalue())
