import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

from test_new_issue_flow import NewIssueFlowCase, Tracker
from test_new_issue_options import load_new_issue
from test_new_issue_remote import iteration

TASK_BODY = ("### Outcome\n\nAs a user, I want x, so that y.\n\n### Acceptance criteria\n\n"
             "- [ ] 1. Given a, when b, then c.\n\nThe developer implements these criteria and does not tick them. QA ticks a box "
             "only after independently validating that criterion; an unticked box means not validated.\n\n### Area\n\ncore\n\n"
             "### Context\n\n- Lane: Standard\n")
REQUIREMENT_BODY = "### Outcome\n\nThe result.\n\n### Acceptance criteria\n\n- the thing\n"


from launched import past_interpreter  # noqa: E402


class NewIssueManyTests(NewIssueFlowCase):
    """The --many file, the product Question and the planned or debt Requirement paths: same fake board as the flows."""
    def entry(self, title, body, status, *options):
        path = self.tmp.name + "/%s.md" % title
        with open(path, "w") as f:
            f.write(body)
        return [title, path, status, *options]

    def run_main(self, args):
        out, err = io.StringIO(), io.StringIO()
        with self.tracker.patches(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.n["main"](args)
        return code, out.getvalue(), err.getvalue()

    def run_many(self, path):
        out, err = io.StringIO(), io.StringIO()
        with self.tracker.patches(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.n["many"](path)
        return code, out.getvalue(), err.getvalue()

    def write_many(self, content):
        path = self.tmp.name + "/many.json"
        with open(path, "w") as f:
            json.dump(content, f)
        return path

    def test_a_many_file_files_each_entry_in_order_and_a_later_parent_names_an_earlier_issue(self):
        feature = ["Feature one", REQUIREMENT_BODY, "Todo", "--kind", "Feature", "--milestone", "M1", "--label", "area"]
        requirement = ["Req one", REQUIREMENT_BODY, "Todo", "--kind", "Requirement", "--milestone", "M1", "--label", "area", "--parent", "@1"]
        entries = [self.entry(feature[0], *feature[1:]), self.entry(requirement[0], *requirement[1:])]
        code, out, err = self.run_many(self.write_many(entries))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([n for n in self.tracker.issues if n > 40], [41, 42])
        self.assertEqual(self.tracker.issues[42]["parent"], 41)
        self.assertEqual(out.count("Created #"), 2)
        # The same entries with the project IDs and calendar supplied are checked against the project's own.
        lookups = {"project": {"id": "P", "field": {"id": "F", "options": [{"id": "O", "name": "Todo"}]}},
                   "iterationField": self.tracker.field}
        self.tracker = Tracker(self)
        self.tracker.add(5, "Feature", None)
        code, out, err = self.run_many(self.write_many({"lookups": lookups, "entries": entries[:1]}))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.n["set_status"].PROJECT_IDS, [lookups["project"]])
        mismatch = json.loads(json.dumps(lookups))
        mismatch["iterationField"]["configuration"]["iterations"][0]["duration"] = 7
        code, _, err = self.run_many(self.write_many({"lookups": mismatch, "entries": entries[:1]}))
        self.assertEqual(code, 2)
        self.assertIn("--many lookups.iterationField does not match the project's Iteration field (MVP1)", err)

    def test_a_many_file_is_refused_whole_before_anything_is_filed(self):
        good = self.entry("Good", REQUIREMENT_BODY, "Todo", "--kind", "Feature", "--milestone", "M1", "--label", "area")
        lookups = {"project": {"id": "P", "field": {"id": "F", "options": []}}, "iterationField": self.tracker.field}
        cases = [
            ("{", 1, "usage: new-issue.sh --many"), ([], 1, "usage: new-issue.sh --many"), ([[]], 1, "usage"), ([["a", 3]], 1, "usage"),
            ({"entries": [good]}, 1, "usage"),
            ({"lookups": {}, "entries": [good]}, 1, "lookups.project is missing"),
            ({"lookups": {"project": {"id": ""}}, "entries": [good]}, 1, "lookups.project is not the projectV2 answer"),
            ({"lookups": {"project": lookups["project"], "iterationField": {"id": "x"}}, "entries": [good]}, 1, "lookups.iterationField is not the Iteration field answer"),
            ({"lookups": dict(lookups, extra=1), "entries": [good]}, 1, "lookups.extra is not a lookup"),
            ([good, self.entry("Bad", REQUIREMENT_BODY, "Todo", "--kind", "Feature", "--label", "area")], 2, "entry 2: new-issue: --milestone is required"),
            ([self.entry("Req", REQUIREMENT_BODY, "Todo", "--kind", "Requirement", "--milestone", "M1", "--label", "a", "--parent", "@2")], 2,
             "--parent @2 is not an earlier entry of this run"),
            ([self.entry("Req", REQUIREMENT_BODY, "Todo", "--kind", "Requirement", "--milestone", "M1", "--label", "a", "--parent", "@x")], 2, "is not an earlier entry"),
            ([self.entry("Tr", TASK_BODY.replace("then c", "then the train merges it"), "Todo", "--kind", "Task", "--milestone", "M1", "--label", "a", "--parent", "5")],
             2, "entry 1: new-issue: body criterion 1 requires the commit merged to the train"),
        ]
        for content, expected, text in cases:
            with self.subTest(text=text):
                path = self.tmp.name + "/c.json"
                with open(path, "w") as f:
                    f.write(content if isinstance(content, str) else json.dumps(content))
                code, out, err = self.run_many(path)
                self.assertEqual(code, expected)
                self.assertIn(text, err)
                self.assertEqual([n for n in self.tracker.issues if n > 40], [])
        code, _, err = self.run_many(self.tmp.name + "/absent.json")
        self.assertEqual(code, 1)

    def test_a_product_question_is_filed_through_the_broker_and_placement_is_checked_without_filing(self):
        feature = self.tracker.add(6, "Feature", "MVP2")
        body = ("### Question\n\nq\n\n### Why it matters\n\nw\n\n### Options\n\no\n\n### Synthetic example\n\ne\n\n### What it blocks\n\nnothing\n\n"
                "### Earlier product-owner words\n\nnone\n\n### Context\n\nc\n")
        args = ["Ask", self.entry("Ask", body, "Asked", "--kind", "Question", "--milestone", "M1", "--label", "area", "--parent", "6")[1], "Asked",
                "--kind", "Question", "--milestone", "M1", "--label", "area", "--parent", "6"]
        token = "b" * 48
        def broker(argv, **kwargs):
            self.assertEqual(past_interpreter(argv)[1:2], ["create-question"])
            self.tracker.add(90, "Question", None, 6, ["area", "question"], status=None, on_project=False)
            self.tracker.issues[90]["body"] = "<!-- process-question:%s -->\n\n%s" % (token, body)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"number": 90, "token": token}), "")
        with patch("subprocess.run", broker):
            code, out, err = self.run_main(["--product-question", "c" * 64] + args)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Created #90: https://github.com/example/project/issues/90", out)
        self.assertEqual(self.tracker.issues[90]["status"], "Asked")
        code, out, err = self.run_main(["--check-question-placement"] + args)
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("Created", out)
        self.assertEqual([n for n in self.tracker.issues if n > 40], [90])
