from datetime import date
import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


from launched import past_interpreter  # noqa: E402


class EditIssueLinkTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.w = runpy.run_path(str(SCRIPTS / "edit_issue.py"))
        self.st, self.ni = self.w["set_status"], self.w["new_issue"]
        self.calls = []
        self.responses = {}
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.listing = []
        for change in (patch.object(self.st, "REPOSITORY", "org/project"),
                       patch.object(self.st, "PROJECT", "7"), patch.object(self.st, "OWNER", "org"),
                       patch.object(self.st, "gh", self.fake_gh),
                       patch.object(self.st, "api_listing", lambda path: self.listing)):
            change.start()
            self.addCleanup(change.stop)

    def fake_gh(self, *args, parse=True, **kwargs):
        self.calls.append(args)
        if args[0] == "api" and args[1].startswith("repos/"):
            return self.responses[args[1]]
        if args[0] == "project":
            return {"id": "PROJ"}
        return None

    def issues(self, **by_number):
        for number, record in by_number.items():
            self.responses["repos/org/project/issues/%s" % number[1:]] = record

    def test_sub_issue_posts_the_child_id_and_checks_it_is_listed_back(self):
        self.issues(i5={"id": 500, "number": 5, "type": {"name": "Bug"}}, i6={"id": 600, "number": 6, "type": None})
        self.listing = [{"number": 6}]
        self.assertEqual(self.w["link"]("sub-issue", 5, 6), 0)
        self.assertEqual(self.calls[-1], ("api", "-X", "POST", "repos/org/project/issues/5/sub_issues", "-F",
                                          "sub_issue_id=600"))
        self.listing = []
        with self.assertRaises(self.st.Failure) as caught:
            self.w["link"]("sub-issue", 5, 6)
        self.assertEqual(str(caught.exception), "#6 isn't in #5's sub_issues read back")
        self.issues(i6={"id": 600, "number": 6, "type": {"name": "Task"}}, i5={"id": 500, "number": 5, "type": {"name": "Feature"}})
        before = len(self.calls)
        with self.assertRaises(self.ni.Refusal) as caught:
            self.w["link"]("sub-issue", 5, 6)
        self.assertIn("a Task needs a native Requirement or Bug parent", str(caught.exception))
        self.assertEqual([c for c in self.calls[before:] if c[0] == "api" and "POST" in c], [])

    def test_a_task_under_a_requirement_is_linked_through_the_broker_and_its_readback_is_checked(self):
        self.issues(i5={"id": 500, "number": 5, "type": {"name": "Requirement"}},
                    i6={"id": 600, "number": 6, "type": {"name": "Task"}})
        self.listing = [{"number": 6}]
        seen = []

        def run(argv, **kwargs):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, run.code, run.out, "refused: no\n")

        run.code, run.out = 0, json.dumps({"requirement": 5, "task": 6, "linked": True})
        with patch.object(self.w["link"].__globals__["subprocess"], "run", run):
            self.assertEqual(self.w["link"]("sub-issue", 5, 6), 0)
            argv = past_interpreter(seen[0])
            self.assertEqual([str(argv[1])] + [str(a) for a in argv[4:]],
                             ["link-task", "--requirement", "5", "--task", "6"])
            self.assertEqual(Path(argv[0]).name, "process")
            self.assertEqual([c for c in self.calls if "POST" in c], [])
            run.out = json.dumps({"requirement": 5, "task": 6, "linked": False})
            with self.assertRaises(self.st.Failure) as caught:
                self.w["link"]("sub-issue", 5, 6)
            self.assertIn("lacks its broker readback", str(caught.exception))
            run.code = 1
            with self.assertRaises(self.st.Failure) as caught:
                self.w["link"]("sub-issue", 5, 6)
            self.assertEqual(str(caught.exception), "refused: no")

    def test_blocked_by_writes_the_dependency_or_follows_the_boundary_rule(self):
        self.issues(i5={"id": 500, "number": 5}, i6={"id": 600, "number": 6})
        ni = self.ni
        target = ni.Parent(5, "Task", None, 9, ())
        feature = ni.Parent(9, "Requirement", None, None, ())
        results = {}

        def boundary(kind, own, blockers, parents, number):
            queue = results["boundary"]
            return queue.pop(0) if len(queue) > 1 else queue[0]

        patches = (patch.object(ni, "read_issue", lambda number: target), patch.object(ni, "read_parent", lambda n: feature),
                   patch.object(ni, "read_blockers", lambda numbers, own: ([], {})),
                   patch.object(ni, "boundary", boundary))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        results["boundary"] = [([6], [], None)]
        self.listing = [{"number": 6}]
        self.assertEqual(self.w["link"]("blocked-by", 5, 6), 0)
        self.assertEqual(self.calls[-1], ("api", "-X", "POST", "repos/org/project/issues/5/dependencies/blocked_by",
                                          "-F", "issue_id=600"))
        results["boundary"] = [([], [], "a Task can't be blocked by that")]
        with self.assertRaises(ni.Refusal) as caught:
            self.w["link"]("blocked-by", 5, 6)
        self.assertEqual(str(caught.exception), "a Task can't be blocked by that")
        results["boundary"] = [([], [(9, 10, True)], None)]
        calls = len(self.calls)
        self.assertEqual(self.w["link"]("blocked-by", 5, 6), 0)
        self.assertEqual([c for c in self.calls[calls:] if "POST" in c], [])
        results["boundary"] = [([], [(9, 10, False)], None), ([10], [], None)]
        self.issues(i9={"id": 900, "number": 9}, i10={"id": 1000, "number": 10})
        self.listing = [{"number": 10}]
        self.assertEqual(self.w["link"]("blocked-by", 5, 6), 0)
        self.assertEqual(self.calls[-1][2:4], ("POST", "repos/org/project/issues/9/dependencies/blocked_by"))
        # The broker's answer blocker never links Tasks of different Requirements: the block is recorded at their parents.
        task = lambda number, state="open": {"id": number * 100, "number": number, "state": state, "type": {"name": "Task"}}
        records = {5: ni.Parent(5, "Task", None, 9, ()), 6: ni.Parent(6, "Task", None, 9, ()),
                   7: ni.Parent(7, "Task", None, 10, ()), 9: ni.Parent(9, "Requirement", None, 20, ()),
                   10: ni.Parent(10, "Requirement", None, 20, ()), 11: ni.Parent(11, "Task", None, 12, ()),
                   12: ni.Parent(12, "Requirement", None, 21, ()), 20: ni.Parent(20, "Feature", None, None, ()),
                   21: ni.Parent(21, "Feature", None, None, ())}
        patches[0].stop()
        reading = patch.object(ni, "read_issue", lambda number, as_blocker=False: records[number])
        reading.start()
        self.addCleanup(reading.stop)
        results["boundary"] = [([6], [], None)]
        self.issues(i5=task(5), i6=task(6), i7=task(7), i11=task(11), i9={"id": 900, "number": 9}, i10={"id": 1000, "number": 10},
                    i20={"id": 2000, "number": 20}, i21={"id": 2100, "number": 21})
        self.listing = [{"number": 6}]
        with patch.dict("os.environ", {"PROCESS_ANSWER_BLOCKER": "5:6"}):
            self.assertEqual(self.w["link"]("blocked-by", 5, 6), 0)
            self.assertEqual(self.calls[-1][2:4], ("POST", "repos/org/project/issues/5/dependencies/blocked_by"))
            results["boundary"] = [([], [], "a Task can't be blocked by that")]
            self.issues(i6=task(6, "closed"))
            with self.assertRaises(ni.Refusal):
                self.w["link"]("blocked-by", 5, 6)
        self.issues(i6=task(6))
        with patch.dict("os.environ", {"PROCESS_ANSWER_BLOCKER": "5:7"}), self.assertRaises(ni.Refusal):
            self.w["link"]("blocked-by", 5, 6)
        # Requirements 9 and 10 share Feature 20: the block of Task 5 by Task 7 is recorded Requirement 9 blocked by 10.
        results["boundary"] = [([10], [], None)]
        self.listing = [{"number": 10}]
        calls = len(self.calls)
        with patch.dict("os.environ", {"PROCESS_ANSWER_BLOCKER": "5:7"}):
            self.assertEqual(self.w["link"]("blocked-by", 5, 7), 0)
            self.assertEqual(self.calls[-1][2:4], ("POST", "repos/org/project/issues/9/dependencies/blocked_by"))
            self.assertFalse([c for c in self.calls[calls:] if "issues/5/dependencies/blocked_by" in c[3:4] and "POST" in c])
        # Requirements under different Features: the Features are linked.
        results["boundary"] = [([21], [], None)]
        self.listing = [{"number": 21}]
        with patch.dict("os.environ", {"PROCESS_ANSWER_BLOCKER": "5:11", "PROCESS_FEATURE_BLOCKERS": "planned"}):
            self.assertEqual(self.w["link"]("blocked-by", 5, 11), 0)
            self.assertEqual(self.calls[-1][2:4], ("POST", "repos/org/project/issues/20/dependencies/blocked_by"))
        # Under "order" a Feature's block holds no Task: the block stays on the Task, and the process says so.
        self.listing = [{"number": 11}]
        with patch.dict("os.environ", {"PROCESS_ANSWER_BLOCKER": "5:11", "PROCESS_FEATURE_BLOCKERS": "order"}):
            self.assertEqual(self.w["link"]("blocked-by", 5, 11), 0)
            self.assertEqual(self.calls[-1][2:4], ("POST", "repos/org/project/issues/5/dependencies/blocked_by"))

    def test_iteration_is_set_cleared_or_refused_and_always_read_back(self):
        ni, st = self.ni, self.st
        field = {"id": "F1", "configuration": {"iterations": [
            {"id": "it-cur", "title": "Current", "startDate": "2026-12-01", "duration": 14},
            {"id": "it-next", "title": "Next", "startDate": "2026-12-15", "duration": 14}], "completedIterations": []}}
        shown = {"Iteration": "Next"}
        patches = (patch.object(ni, "iteration_field", lambda: field), patch.object(ni, "today", lambda: date(2026, 12, 7)),
                   patch.object(ni, "read_back", lambda number, *a, **k: dict(shown)),
                   patch.object(st, "project_item", lambda repository, number: {"id": "ITEM"}),
                   patch.object(st, "PROJECT", "7"))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.assertEqual(self.w["set_iteration"](5, "Next"), 0)
        mutation = self.calls[-1]
        self.assertEqual(mutation[:2], ("api", "graphql"))
        self.assertIn("project=PROJ", mutation)
        self.assertIn("iteration=it-next", mutation)
        self.assertIn("query=" + ni.SET_ITERATION, mutation)
        shown["Iteration"] = None
        self.assertEqual(self.w["set_iteration"](5, "none"), 0)
        self.assertIn("query=" + self.w["CLEAR_ITERATION"], self.calls[-1])
        self.assertNotIn("iteration=it-next", self.calls[-1])
        shown["Iteration"] = "Current"
        with self.assertRaises(st.Failure) as caught:
            self.w["set_iteration"](5, "Next")
        self.assertEqual(str(caught.exception), "#5's iteration read back is Current, not Next")
        for title, text in (("Missing", "has no iteration 'Missing'"), ("Current", "is the current iteration")):
            with self.subTest(title=title), patch.object(ni, "read_back", lambda number, *a, **k: {
                    "Type": "Bug", "Labels": [], "Parent": None}), self.assertRaises(ni.Refusal) as caught:
                self.w["check_iteration"](ni.iterations(field), title, date(2026, 12, 7), 5)
            self.assertIn(text, str(caught.exception))
        self.w["check_iteration"](ni.iterations(field), "none", date(2026, 12, 7))
        self.w["check_iteration"](ni.iterations(field), "Next", date(2026, 12, 7))
        patches[3].stop()
        with patch.object(st, "project_item", lambda repository, number: None):
            with self.assertRaises(st.Failure) as caught:
                self.w["set_iteration"](5, "Next")
        self.assertEqual(str(caught.exception), "#5 isn't on project 7")
