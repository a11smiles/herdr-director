import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_new_issue_options import load_new_issue
from test_new_issue_remote import iteration

DAY = datetime.date(2026, 12, 9)
CREATE_TASK_TOKEN = "a" * 48


from launched import past_interpreter  # noqa: E402


class Tracker:
    """A fake GitHub project behind set_status.gh/graphql/run: issues by number, read back from what was written."""
    def __init__(self, case):
        self.case, self.status = case, case.status
        self.ordered = [iteration(k) for k in range(1, 6)]
        self.field = {"id": "FIELD", "configuration": {"iterations": self.ordered, "completedIterations": []}}
        self.issues, self.next, self.calls, self.fail_on, self.extra_children = {}, 40, [], None, []
        self.labels, self.milestones = {"area", "bug", "debt", "question", "stream:security"}, {"M1"}
        self.counts = {}

    def add(self, number, kind, iteration_title=None, parent=None, labels=(), blocked=(), status="Todo", body="", on_project=True, milestone="M1"):
        self.issues[number] = dict(kind=kind, iteration=iteration_title, parent=parent, labels=list(labels), blocked=list(blocked),
                                   status=status if on_project else None, body=body, on_project=on_project, milestone=milestone,
                                   state="OPEN", repository="example/project")
        return number

    def record(self, number):
        it = self.issues[number]
        items = [{"id": "ITEM%d" % number, "project": {"number": 7, "owner": {"login": "example"}},
                  "status": {"name": it["status"]} if it["status"] else None,
                  "iteration": {"title": it["iteration"]} if it["iteration"] else None}] if it["on_project"] else []
        return {"issueType": {"name": it["kind"]} if it["kind"] else None, "labels": {"nodes": [{"name": n} for n in it["labels"]]},
                "milestone": {"title": it["milestone"]}, "body": it["body"],
                "parent": {"number": it["parent"], "repository": {"nameWithOwner": "example/project"}} if it["parent"] else None,
                "blockedBy": {"nodes": [{"number": n} for n in it["blocked"]]}, "projectItems": {"nodes": items}}

    # set_status.graphql: the batched validation read
    def graphql(self, query, variables, missing=()):
        found = {"m": {"nodes": [{"title": m} for m in self.milestones], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        for key, value in variables.items():
            if re.fullmatch(r"l\d+", key):
                found[key] = {"name": value} if value in self.labels else None
            elif key in ("p",) or re.fullmatch(r"b\d+", key):
                it = self.issues.get(value)
                found[key] = None if it is None else {"__typename": "Issue", "state": it["state"]}
        return {"repository": found}

    def gh(self, *args, **kwargs):
        self.calls.append(args)
        if self.fail_on and self.fail_on(args):
            raise self.status.Failure("gh broke")
        variables = {args[i + 1].split("=", 1)[0]: args[i + 1].split("=", 1)[1] for i, a in enumerate(args) if a in ("-f", "-F") and "=" in args[i + 1]}
        query = variables.get("query", "")
        if "updateProjectV2ItemFieldValue" in query:
            number = int(variables["item"][4:])
            title = next(each["title"] for each in self.ordered if each["id"] == variables["iteration"])
            self.issues[number]["iteration"] = title
            return {}
        if "blockedBy(first" in query:
            return {"data": {"repository": {"issue": self.record(int(variables["number"]))}}}
        if "ProjectV2IterationField" in query and "items(first" not in query:
            return {"data": {"organization": {"projectV2": {"field": self.field}}}}
        if "items(first: 100, after" in query:
            nodes = [{"iteration": {"title": it["iteration"]} if it["iteration"] else None, "content": {"issueType": {"name": it["kind"]}}}
                     for it in self.issues.values() if it["kind"] == "Task"]
            return {"data": {"organization": {"projectV2": {"items": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}}
        if "subIssues(first" in query:
            number = int(variables["number"])
            subs = [n for n, it in self.issues.items() if it["parent"] == number]
            nodes = []
            for n in subs:
                record = self.record(n)
                nodes.append({"number": n, "repository": {"nameWithOwner": "example/project"}, "issueType": record["issueType"],
                              "labels": record["labels"], "projectItems": record["projectItems"]})
            return {"data": {"repository": {"issue": {"projectItems": self.record(number)["projectItems"],
                                                      "subIssues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}}
        raise AssertionError("unexpected gh call %r" % (args,))

    def create(self, args):
        """set_status.run for `gh issue create`."""
        self.calls.append(("run",) + tuple(args))
        if self.fail_on and self.fail_on(("run",) + tuple(args)):
            return subprocess.CompletedProcess(["gh"], 1, b"", b"HTTP 500")
        option = lambda name: args[args.index(name) + 1]
        values = lambda name: [args[i + 1] for i, a in enumerate(args) if a == name]
        self.next += 1
        number = self.next
        parent = int(option("--parent")) if "--parent" in args else None
        self.add(number, option("--type"), None, parent, values("--label"), [int(b) for b in values("--blocked-by")],
                 status=None, on_project=False, body=Path(option("--body-file")).read_text(), milestone=option("--milestone"))
        return subprocess.CompletedProcess(["gh"], 0, ("https://github.com/example/project/issues/%d\n" % number).encode(), b"")

    def set_status_call(self, number, status):
        self.calls.append(("set_status", number, status))
        self.issues[number].update(status=status, on_project=True)
        print("#%d Status: %s" % (number, status))
        return 0

    def patches(self):
        n, status = self.case.n, self.status
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(status, "gh", self.gh))
        stack.enter_context(patch.object(status, "graphql", self.graphql))
        stack.enter_context(patch.object(status, "run", self.create))
        stack.enter_context(patch.object(status, "set_status", self.set_status_call))
        stack.enter_context(patch.object(status, "status_ids", lambda s: ("P", "F", "O")))
        stack.enter_context(patch.object(status, "project_item_id", lambda number: "ITEM%d" % number))
        stack.enter_context(patch.dict(n["plan_iteration"].__globals__, today=lambda: DAY))
        return stack


class NewIssueFlowCase(unittest.TestCase):
    """A new_issue.py loaded over a fake tracker, and helpers to build and file a Spec."""
    def setUp(self):
        self.n = load_new_issue(self)
        self.status = self.n["set_status"]
        self.tracker = Tracker(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tracker.add(5, "Feature", None)

    def spec(self, kind, status="Todo", labels=("area",), parent=None, blockers=(), tasks=None, body="### Outcome\n\nx\n", milestone="M1", **more):
        path = Path(self.tmp.name) / ("body-%d.md" % len(os.listdir(self.tmp.name)))
        path.write_text(body)
        return self.n["Spec"](title="Title", body_file=str(path), status=status, kind=kind, milestone=milestone,
                              labels=list(labels), parent=parent, blockers=list(blockers), body=body,
                              tasks=tasks if tasks is not None else (1 if kind in ("Requirement", "Bug") else None),
                              cap=self.n["Caps"](15, 150) if kind in ("Requirement", "Bug") else None)

    def file(self, spec, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with self.tracker.patches(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.n["reported"](lambda: self.n["refusing"](spec, **kwargs))
        return code, out.getvalue(), err.getvalue()


class NewIssueFlowTests(NewIssueFlowCase):
    def test_each_kind_is_filed_in_the_iteration_its_rule_gives_and_every_field_is_read_back(self):
        for scenario in (self.bug_and_feature, self.requirement_under_a_feature, self.task_of_a_requirement):
            with self.subTest(scenario.__name__):
                self.tracker = Tracker(self)
                self.tracker.add(5, "Feature", None)
                scenario()

    def bug_and_feature(self):
        for kind, labels, expected in (("Bug", ["area", "bug"], "MVP3"), ("Feature", ["area"], None)):
            with self.subTest(kind=kind):
                filed = []
                code, out, err = self.file(self.spec(kind, labels=labels), filed=filed)
                self.assertEqual((code, err), (0, ""))
                number = filed[0]
                self.assertEqual(self.tracker.issues[number]["iteration"], expected)
                lines = out.splitlines()
                self.assertTrue(lines[0].startswith("Iteration: %s (rule: " % (expected or "none (backlog)")))
                self.assertEqual(lines[1], "Created #%d: https://github.com/example/project/issues/%d" % (number, number))
                self.assertIn("#%d Status: Todo" % number, lines)
                self.assertIn("#%d Body: matches the body file" % number, lines)
                self.assertIn("#%d Labels: %s" % (number, ", ".join(sorted(labels))), lines)

    def requirement_under_a_feature(self):
        feature = self.tracker.add(6, "Feature", "MVP2")
        self.tracker.add(60, "Requirement", "MVP2", feature)
        self.tracker.add(61, "Question", "MVP2", feature, labels=["question"], status="Asked")
        self.tracker.add(62, "Requirement", "MVP4", feature)
        filed = []
        code, out, err = self.file(self.spec("Requirement", parent=feature), filed=filed)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.tracker.issues[filed[0]]["iteration"], "MVP2")
        self.assertIn("#6 Iteration: MVP4 (rule: a Feature's iteration is its furthest Requirement's, MVP4)", out)
        self.assertIn("#61 Iteration: MVP4 (rule: a Question's iteration is its parent's, #6)", out)
        self.assertEqual((self.tracker.issues[6]["iteration"], self.tracker.issues[61]["iteration"]), ("MVP4", "MVP4"))
        self.assertNotIn("Needed move", out)

    def task_of_a_requirement(self):
        requirement = self.tracker.add(70, "Requirement", "MVP3", 5)
        spec = self.spec("Task", labels=["area"], parent=requirement)
        def broker(argv, **kwargs):
            self.assertEqual(past_interpreter(argv)[1:2], ["create-task"])
            self.assertEqual(json.loads(kwargs["input"])["expectedIteration"], "I3")
            number = self.tracker.add(80, "Task", None, requirement, ["area"], status=None, on_project=False)
            self.tracker.issues[80]["body"] = "<!-- process-task:%s -->\n\n%s" % (CREATE_TASK_TOKEN, spec.body)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"number": 80, "token": CREATE_TASK_TOKEN, "parent": requirement}), "")
        with patch("subprocess.run", broker):
            code, out, err = self.file(spec)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.tracker.issues[80]["iteration"], "MVP3")
        self.assertIn("Iteration: MVP3 (rule: Task of #70: the parent's iteration MVP3; never refused for capacity)", out)
        parent_kind = self.spec("Task", parent=5)
        code, _, err = self.file(parent_kind)
        self.assertEqual(code, 2)
        self.assertIn("#5 is Feature; a Task needs a native Requirement or Bug parent", err)

    def test_a_refused_or_failed_filing_exits_with_its_own_code_and_names_what_exists(self):
        spec = self.spec("Bug", labels=["area", "bug"])
        for name, change, code, text in (
                ("unknown label", lambda: self.tracker.labels.discard("area"), 2, "label area does not exist"),
                ("closed milestone", lambda: self.tracker.milestones.clear(), 2, "--milestone M1 is not an open milestone"),
                ("train merge", lambda: None, 2, "requires the commit merged to the train")):
            with self.subTest(name):
                tracker = Tracker(self)
                self.tracker = tracker
                change()
                body = self.spec("Task", parent=5, body="### Acceptance criteria\n- [ ] 1. Given a, when b, then the train merges it.\n") if name == "train merge" else spec
                self.tracker.add(5, "Feature", None)
                code_, out, err = self.file(body)
                self.assertEqual(code_, code)
                self.assertIn(text, err)
                self.assertNotIn("Created", out)
        self.tracker = Tracker(self)
        self.tracker.fail_on = lambda args: args[0] == "run"
        code_, out, err = self.file(spec)
        self.assertEqual(code_, 3)
        self.assertIn("gh issue create failed (exit 1): HTTP 500; an issue titled 'Title' may exist", err)
        self.tracker = Tracker(self)
        self.tracker.fail_on = lambda args: args[:2] == ("api", "graphql") and any("item=" in str(a) for a in args)
        code_, out, err = self.file(self.spec("Bug", labels=["area", "bug"]))
        self.assertEqual(code_, 3)
        self.assertIn("was created and left open; check Iteration on the issue", err)
        self.assertIn("Created #41", out)

    def test_cross_feature_requirements_are_filed_without_blockers_and_the_features_are_linked(self):
        other = self.tracker.add(7, "Feature", "MVP4")
        self.tracker.add(8, "Feature", "MVP2")
        self.tracker.add(71, "Requirement", "MVP4", other)
        links = []
        with patch.dict(self.n["make_links"].__globals__, edit_issue=type("E", (), {"link": staticmethod(lambda kind, a, b: links.append((kind, a, b)))})):
            code, out, err = self.file(self.spec("Requirement", parent=8, blockers=[71]))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Blocker #71 is a Requirement of Feature #7, not of Feature #8: --blocked-by 71 is removed; Feature #8 is to be blocked by Feature #7", out)
        self.assertIn("The new Requirement is created with no blockers", out)
        self.assertEqual(links, [("blocked-by", 8, 7)])
        self.assertIn("Needed move (product owner, by hand on the project): #8 (Feature, MVP2) is blocked by #7 (Feature, MVP4)", out)
        code, out, err = self.file(self.spec("Requirement", parent=8, blockers=[5]))
        self.assertEqual(code, 2)
        self.assertIn("--blocked-by 5 is a Feature under no parent; a Requirement is blocked only by a Requirement", err)
