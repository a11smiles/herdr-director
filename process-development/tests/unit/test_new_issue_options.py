import contextlib
import io
import json
import os
import re
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings
from test_set_status_project import project, tracker
from test_new_issue_body import TASK

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


def load_new_issue(case, **tracker_changes):
    """new_issue.py (and the set_status module it imports) reading a project file of its own, as written."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    (root / ".process").mkdir()
    data = project(tracker=tracker(iterationTaskCap=150, **tracker_changes))
    (root / ".process/project.json").write_text(json.dumps(data))
    isfile = os.path.isfile
    for patcher in (patch.object(sys, "path", [str(SCRIPTS)] + sys.path), patch.dict(sys.modules),
                    patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(root)),
                    patch("os.path.isfile", lambda path: False if str(path).endswith("config.json") else isfile(path))):
        patcher.start()
        case.addCleanup(patcher.stop)
    for name in ("set_status", "edit_issue", "state", "train_project", "board", "delivery_check", "criteria"):
        sys.modules.pop(name, None)  # another test may have imported them over its own project; restored at cleanup
    return runpy.run_path(str(SCRIPTS / "new_issue.py"))


class NewIssueOptionTests(unittest.TestCase):
    def setUp(self):
        self.n = load_new_issue(self)
        self.Refusal = self.n["Refusal"]
        self.status = self.n["set_status"]

    def found(self, **options):
        found = {option: [] for option in self.n["OPTIONS"]}
        for key, values in options.items():
            found["--" + key.replace("_", "-")] = values
        return found

    def test_options_come_in_pairs_from_the_known_set_only(self):
        parse = self.n["parse_options"]
        self.assertEqual(parse(["--kind", "Task", "--label", "a", "--label", "b"])["--label"], ["a", "b"])
        for rest in (["--bogus", "1"], ["--kind"], ["--kind", "Task", "--label"]):
            with self.subTest(rest=rest), self.assertRaises(self.n["Malformed"]):
                parse(rest)

    def test_each_input_is_checked_with_its_own_refusal_message(self):
        n = self.n
        cases = [
            (lambda: n["single"](self.found(kind=["a", "b"]), "--kind"), "--kind is given more than once"),
            (lambda: n["check_kind"](self.found()), "--kind is required"),
            (lambda: n["check_kind"](self.found(kind=["Epic"])), "--kind Epic is not one of Feature, Requirement"),
            (lambda: n["check_status"]("Question", "Todo"), "filed only with the status Asked"),
            (lambda: n["check_status"]("Task", "Asked"), "Asked is for --kind Question only"),
            (lambda: n["check_milestone"](self.found()), "--milestone is required"),
            (lambda: n["check_labels"]("Task", self.found()), "--label is required"),
            (lambda: n["check_parent"]("Task", self.found()), "--parent is required for a Task"),
            (lambda: n["check_parent"]("Feature", self.found(parent=["3"])), "--parent is refused for a Feature"),
            (lambda: n["check_blockers"](self.found(blocked_by=["5"]), 5), "--blocked-by 5 is a duplicate (of --parent)"),
            (lambda: n["check_blockers"](self.found(blocked_by=["6", "6"]), 5), "--blocked-by 6 is a duplicate"),
            (lambda: n["check_tasks"]("Task", self.found(tasks=["2"])), "--tasks is refused for a Task"),
            (lambda: n["check_tasks"]("Bug", self.found(tasks=["0"])), "--tasks 0 is not a positive whole number"),
            (lambda: n["check_tasks"]("Bug", self.found(tasks=["1", "2"])), "--tasks is given more than once"),
            (lambda: n["check_cap"]("Requirement", self.found(tasks=["11"])), "split the Requirement before filing: 11"),
            (lambda: n["check_cap"]("Bug", self.found(tasks=["11"])), "split the Bug before filing: 11"),
            (lambda: n["plain_number"]("--parent", "01"), "is not a plain issue number"),
            (lambda: n["plain_number"]("--parent", "1" * 10), "at most nine ASCII digits"),
            (lambda: n["plain_number"]("--parent", "١"), "at most nine ASCII digits"),
        ]
        for call, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(self.Refusal, re.escape(message)):
                call()
        self.assertTrue(issubclass(self.n["IdentifierRefusal"], self.Refusal))
        self.assertEqual(n["plain_number"]("--parent", "123456789"), 123456789)
        self.assertEqual(n["check_labels"]("Bug", self.found(label=["a", "a", "bug"])), ["a", "bug"])
        self.assertEqual(n["check_labels"]("Question", self.found(label=["a"])), ["a", "question"])
        self.assertEqual(n["check_tasks"]("Requirement", self.found()), 1)
        self.assertIsNone(n["check_tasks"]("Feature", self.found()))
        self.assertEqual(n["check_cap"]("Feature", self.found()), (None, None))
        self.assertEqual(n["check_cap"]("Requirement", self.found(tasks=["3"])), (3, n["Caps"](15, 150)))

    def test_the_iteration_task_cap_is_an_integer_of_at_least_one_declared_by_the_schema(self):
        cap = self.n["task_cap"]
        with tempfile.TemporaryDirectory() as tmp:
            schema = Path(tmp) / "schema.json"
            schema.write_text(json.dumps({"properties": {"tracker": {"properties": {"iterationTaskCap": {"type": "integer", "minimum": 2}}}}}))
            def value(tracker_value, name="p.json"):
                path = Path(tmp) / name
                path.write_text(json.dumps({"tracker": tracker_value}))
                return str(path)
            self.assertEqual(cap(value({"iterationTaskCap": 5.0}), str(schema)), 5)
            for tracker_value, message in (({"iterationTaskCap": 1}, "below the schema's minimum rule of 2"),
                                           ({"iterationTaskCap": "5"}, "not an integer"), ({"iterationTaskCap": True}, "not an integer"),
                                           ({"iterationTaskCap": 2.5}, "not an integer"), ):
                with self.subTest(message=message), self.assertRaisesRegex(self.Refusal, message):
                    cap(value(tracker_value), str(schema))
            self.assertEqual((cap(value({}), str(schema)), cap(value("x"), str(schema))), (150, 150))
            with self.assertRaisesRegex(self.Refusal, "can't be read"):
                cap(str(Path(tmp) / "absent.json"), str(schema))
            schema.write_text(json.dumps({"properties": {}}))
            with self.assertRaisesRegex(self.Refusal, "has no rules in"):
                cap(value({"iterationTaskCap": 5}), str(schema))
        self.assertEqual((self.n["integer"](3), self.n["integer"](3.0), self.n["integer"](3.5), self.n["integer"](False)),
                         (3, 3, None, None))
        self.assertEqual(self.n["lookup"]({"a": {"b": 1}}, "a", "b"), 1)
        self.assertIsNone(self.n["lookup"]({"a": 1}, "a", "b"))

    def local(self, *args, body=TASK):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "body.md"
            path.write_text(body)
            argv = list(args)
            argv[1:2] = [str(path)] if argv[1:2] == ["BODY"] else argv[1:2]
            return self.n["local_spec"](argv)

    def test_a_command_line_is_checked_locally_in_the_documented_order_before_any_gh_call(self):
        task = ["Do it", "BODY", "Todo", "--kind", "Task", "--milestone", "M1", "--label", "area", "--parent", "5", "--blocked-by", "6"]
        spec, code, text = self.local(*task)
        self.assertEqual((code, text, spec.kind, spec.parent, spec.blockers, spec.labels, spec.cap, spec.tasks),
                         (0, "", "Task", 5, [6], ["area"], None, None))
        self.assertEqual(spec.body, TASK)
        cases = [(task + ["--iteration", "x"], 2, "the iteration is computed"), (task[:2] + ["Done"], 2, "Only the user sets Done."),
                 (task[:2] + ["Ready", "--kind", "Task"], 2, "Only Codex sets Ready."),
                 (["", "BODY", "Todo"], 1, "usage: new-issue.sh"), (["t", "-", "Todo"], 1, "usage"), (["t", "BODY", "Doing"], 1, "usage"),
                 (task + ["--bogus", "1"], 1, "usage"), (task[:3], 2, "--kind is required"),
                 (task[:3] + ["--kind", "Task", "--milestone", "M", "--label", "a", "--parent", "x"], 2, "is not a plain issue number"),
                 (task[:3] + ["--kind", "Task", "--milestone", "M", "--label", "a", "--parent", "9" * 10], 2, "at most nine ASCII digits")]
        for args, expected, text in cases:
            with self.subTest(text=text):
                got = self.local(*args)
                self.assertEqual((got[0], got[1]), (None, expected))
                self.assertIn(text, got[2])
        got = self.local(*task, body="### Outcome\n\nx\n")
        self.assertEqual(got[1], 2)
        self.assertIn('missing section "### Acceptance criteria"', got[2])
        with tempfile.TemporaryDirectory() as tmp:
            got = self.n["local_spec"]([task[0], str(Path(tmp) / "none.md"), "Todo"] + task[3:])
        self.assertEqual(got[1], 1)
        self.assertTrue(got[2].startswith("new-issue: "))

    def test_main_prints_the_local_refusal_and_stops_before_any_remote_read(self):
        main = self.n["main"]
        def run(args):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), patch.dict(main.__globals__, validate_remote=lambda spec: self.fail("remote read")):
                return main(args), err.getvalue()
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "b.md"
            body.write_text(TASK)
            task = ["Do it", str(body), "Todo", "--kind", "Task", "--milestone", "M1", "--label", "area", "--parent", "5"]
            self.assertEqual(run(["--check-only"] + task), (0, ""))
            bad = Path(tmp) / "bad.md"
            bad.write_text(TASK.replace("then it is kept", "then the train merges it"))
            code, text = run(["--check-only"] + [task[0], str(bad)] + task[2:])
            self.assertEqual(code, 2)
            self.assertIn("requires the commit merged to the train", text)
            code, text = run(["--product-question", "nothex"] + task)
            self.assertEqual((code, "missing worker Question receipt" in text), (2, True))
            code, text = run(["--product-question", "a" * 64] + task)
            self.assertEqual((code, "product Question filing requires Asked" in text), (2, True))
            code, text = run(["--check-requirement-placement"] + task)
            self.assertEqual((code, "planned Requirement needs independent Todo placement" in text), (2, True))
            code, text = run(["--check-question-placement"] + task)
            self.assertEqual(code, 2)
            code, text = run(["--many"])
            self.assertEqual((code, text.count("usage: new-issue.sh")), (1, 1))
