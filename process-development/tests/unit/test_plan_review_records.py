import hashlib
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
BODY = "intro\n### Acceptance criteria\n- [ ] 1. Keep the value\n- [x] 2. Show it\n### Other\n- [ ] 9. Not a criterion\n"
PLAN = ("## Criterion 1\n> Keep the value\nWe keep it by copying.\n## Criterion 2\nShow it\nWe print it.\n"
        "## Scope\n- `src/a.py`\n\n- `docs/b.md`\n")


def version(number, text="plan", results=("rejected",)):
    return {"version": number, "submittedAt": "t", "sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text,
            "reviews": [{"result": r, "at": "t%d" % i, "reviewer": "codex", "reviewerVersion": "m", "text": "no"}
                        for i, r in enumerate(results)]}


def record(versions=(), **changes):
    value = {"schema": 1, "issue": 3, "branch": "issue-3-x", "criteria": [{"number": 1, "text": "Keep the value"}],
             "versions": list(versions), "approved": None}
    value.update(changes)
    return value


class PlanReviewRecordTests(unittest.TestCase):
    def setUp(self):
        self.p = runpy.run_path(str(SCRIPTS / "plan_review.py"))
        self.Refused = self.p["Refused"]

    def test_slugs_come_from_the_branch_line_or_the_title(self):
        slug, words, cut = self.p["issue_slug"], self.p["slug_words"], self.p["cut_slug"]
        self.assertEqual(slug(3, "[area] Do The Thing!", "Branch: `issue-3-custom-name`"), "issue-3-custom-name")
        self.assertEqual(slug(3, "[area] Do The Thing!", "Branch: `issue-4-other`\nBranch: `issue-3-later`"), "issue-3-do-the-thing")
        self.assertEqual(words("[a] Hello, World"), "hello-world")
        self.assertEqual(cut("a" * 50 + "-b"), "a" * 40)
        self.assertEqual(slug(3, "Plain", ""), "issue-3-plain")
        with self.assertRaisesRegex(self.Refused, "gives no slug"):
            slug(3, "[x] !!!", "")
        self.assertEqual(self.p["record_path"]("/r", 3, "Plain", ""), "/r/.process-records/plans/issue-3-plain.json")

    def test_issue_numbers_are_whole_positive_and_at_most_nine_digits(self):
        number = self.p["issue_number"]
        self.assertEqual(number("123456789"), 123456789)
        for text in ("0", "01", "1234567890", "x", ""):
            with self.subTest(text=text), self.assertRaises(self.Refused) as caught:
                number(text)
            self.assertEqual(caught.exception.code, 1)
        with self.assertRaisesRegex(self.Refused, "usage: plan-review"):
            self.p["issue_context"]([], 1)

    def test_criteria_are_the_numbered_items_of_the_acceptance_section_only(self):
        parse = self.p["parse_criteria"]
        self.assertEqual(parse(3, BODY), [(1, "Keep the value"), (2, "Show it")])
        for body in ("no section", "### Acceptance criteria\nplain text\n### Next\n- [ ] 1. x"):
            with self.subTest(body=body), self.assertRaisesRegex(self.Refused, "issue 3 has no acceptance criteria"):
                parse(3, body)

    def test_a_criterion_is_covered_by_its_section_quoting_it_and_adding_text(self):
        covers, finding = self.p["covers"], self.p["covers_finding"]
        self.assertTrue(covers(PLAN, 1, "Keep the value"))
        self.assertTrue(covers(PLAN, 2, "Show   it"))
        self.assertFalse(covers("## Criterion 1\n> Keep the value\n", 1, "Keep the value"))
        self.assertFalse(covers("## Criterion 1\n**\"`Keep the value`\"**\n", 1, "Keep the value"))
        self.assertFalse(covers("## Criterion 1\nkeeping\n", 1, "Keep the value"))
        self.assertFalse(covers("## Criterion 12\nKeep the value ok\n", 1, "Keep the value"))
        self.assertFalse(covers("no heading", 1, "Keep the value"))
        self.assertTrue(finding("## Finding f-1\nthe bug\nfix it\n## Scope\n", "f-1", "the bug"))
        self.assertFalse(finding("## Finding f-10\nthe bug\nfix it\n", "f-1", "the bug"))
        self.assertEqual(self.p["without_quote"](["a  b", "c"], "b c"), "a ")
        self.assertIsNone(self.p["without_quote"](["a"], "z"))

    def test_the_scope_section_lists_only_repository_relative_files_one_per_line(self):
        scope, problem = self.p["scope_paths"], self.p["scope_path_problem"]
        self.assertEqual(scope(PLAN), ["src/a.py", "docs/b.md"])
        for text, expected in (("no scope", "no ## Scope section"), ("## Scope\n\n", "lists no path"),
                               ("## Scope\n- `a.py` extra\n", "malformed scope line"), ("## Scope\nprose\n", "malformed"),
                               ("## Scope\n- `/abs`\n", "malformed"), ("## Scope\n- `a/../b`\n", "malformed"),
                               ("## Scope\n- `dir/`\n", "malformed"), ("## Scope\n- ` a`\n", "malformed")):
            with self.subTest(text=text), self.assertRaisesRegex(self.Refused, expected):
                scope(text)
        self.assertIsNone(problem("a/b.py"))
        self.assertIsNotNone(problem("../x"))

    def test_check_plan_names_missing_criteria_then_unplanned_findings_then_scope(self):
        check = self.p["check_plan"]
        check(3, PLAN, BODY)
        with self.assertRaisesRegex(self.Refused, "Missing criteria: 2"):
            check(3, PLAN.replace("Show it\nWe print it.", ""), BODY)
        finding = {"id": "f1", "kind": "qa", "text": "broken thing", "at": "t", "afterVersion": 0}
        with self.assertRaisesRegex(self.Refused, "Missing findings: f1"):
            check(3, PLAN, BODY, record(findings=[finding]))
        check(3, PLAN + "## Finding f1\nbroken thing\nfix\n", BODY, record(findings=[finding]))
        with self.assertRaisesRegex(self.Refused, "no ## Scope section"):
            check(3, PLAN.split("## Scope")[0], BODY)

    def test_only_findings_made_before_the_first_approval_belong_to_planning(self):
        planning, findings = self.p["planning_findings"], self.p["findings_of"]
        early = {"id": "a", "afterVersion": 0}
        late = {"id": "b", "afterVersion": 2}
        approved = record([version(1, results=("rejected",)), version(2, results=("approved",))], findings=[early, late])
        self.assertEqual(planning(approved), [early])
        self.assertEqual(planning(record([version(1)], findings=[early, late])), [early, late])
        self.assertEqual((findings(None), findings({}), planning(None)), ([], [], []))

    def test_records_are_written_whole_and_read_back_or_refused_when_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "deep", "r.json")
            self.assertIsNone(self.p["load_record"](path))
            self.p["write_record"](path, record())
            self.assertEqual(self.p["load_record"](path)["issue"], 3)
            self.assertEqual(os.listdir(os.path.dirname(path)), ["r.json"])
            Path(path).write_text("[1]")
            with self.assertRaisesRegex(self.Refused, "malformed: not the expected shape"):
                self.p["load_record"](path)
            Path(path).write_text("{")
            with self.assertRaisesRegex(self.Refused, "can't read the record"):
                self.p["load_record"](path)
            with patch("json.dump", side_effect=RuntimeError("disk")), self.assertRaises(RuntimeError):
                self.p["write_record"](path, record())
            self.assertEqual(os.listdir(tmp + "/deep"), ["r.json"])
            self.assertIsNone(self.p["load_valid_record"](os.path.join(tmp, "none.json"), 3, "issue-3-x"))
            with self.assertRaisesRegex(self.Refused, "no record at"):
                self.p["require_record"](tmp, 3, "t", "")
            with self.assertRaisesRegex(self.Refused, "can't read the plan"):
                self.p["read_plan"](os.path.join(tmp, "missing.md"))

    def test_a_record_that_was_edited_or_belongs_elsewhere_fails_validation(self):
        validate = lambda value: self.p["validate_record"](value, 3, "issue-3-x", "/p.json")
        good = record([version(1, results=("approved",))])
        good["approved"] = {"version": 1, "sha256": good["versions"][0]["sha256"], "at": "t0", "reviewer": "codex",
                            "reviewerVersion": "m"}
        validate(good)
        validate(record())
        def changed(change):
            value = json.loads(json.dumps(good))
            change(value)
            return value
        cases = [
            (changed(lambda v: v.update(issue=4)), "it is for issue 4, not issue 3"),
            (changed(lambda v: v.update(branch="other")), "its branch 'other'"),
            (changed(lambda v: v["versions"][0].update(version=2)), "not numbered 1 to k"),
            (changed(lambda v: v["versions"][0].update(text="edited")), "sha256 does not match its text"),
            (changed(lambda v: v["versions"][0]["reviews"][0].update(result="maybe")), "result 'maybe'"),
            (changed(lambda v: v["approved"].update(version=5)), "which is not in the record"),
            (changed(lambda v: v["versions"][0]["reviews"][0].update(result="rejected")), "not an approved review"),
            (changed(lambda v: v["approved"].update(at="other")), "approved.at differs"),
            (changed(lambda v: v.pop("versions")), "not the expected shape"),
            (changed(lambda v: v.update(findings="x")), "findings is not a list"),
            (changed(lambda v: v.update(findings=[3])), "findings entry 1 is not an object"),
            (changed(lambda v: v.update(findings=[{"id": "a b", "kind": "qa", "text": "t", "at": "t", "afterVersion": 0}])),
             "findings entry 1 has no valid id"),
            (changed(lambda v: v.update(findings=[{"id": "a", "kind": "qa", "text": "t", "at": "t", "afterVersion": 0}] * 2)),
             "findings id a is repeated"),
            (changed(lambda v: v.update(conformance=[{"diffSha256": "x"}])), "conformance entry 1 has no valid diffSha256"),
            (changed(lambda v: v.update(conformance=[{"diffSha256": "a" * 64, "approvedVersion": 1, "result": "unavailable",
                                                      "reviewer": "c", "reviewerVersion": "m", "at": "t"}])),
             "has no valid reason"),
        ]
        for value, expected in cases:
            with self.subTest(expected=expected), self.assertRaisesRegex(self.Refused, expected):
                validate(value)
        valid_conformance = {"diffSha256": "a" * 64, "approvedVersion": 1, "result": "conforms", "reviewer": "c",
                             "reviewerVersion": "m", "at": "t", "text": "ok"}
        validate(changed(lambda v: v.update(conformance=[valid_conformance])))

    def test_review_state_is_read_from_the_latest_version_and_the_latest_completed_review(self):
        latest, completed, exhausted = self.p["latest_review"], self.p["latest_completed"], self.p["exhausted"]
        self.assertEqual(latest(None), (None, None, None))
        self.assertEqual(latest(record())[2], None)
        self.assertEqual(latest(record([version(1, results=())]))[1:], (None, None))
        rejected = record([version(1), version(2), version(3, results=("unavailable",))])
        self.assertEqual(latest(rejected)[2], "unavailable")
        self.assertEqual(completed(rejected)[0]["version"], 2)
        self.assertEqual(completed(None), (None, None))
        self.assertEqual(self.p["completed_revisions"](rejected), 2)
        self.assertTrue(exhausted(rejected))
        self.assertFalse(exhausted(record([version(1), version(2, results=("approved",)), version(3)])))
        self.assertFalse(exhausted(record([version(1)])))
        self.assertEqual(self.p["completed_revisions"](record([version(1), version(2, results=("approved",)), version(3)])), 1)
        self.assertEqual(self.p["review_count"](rejected, "submit"), 3)
        self.assertEqual(self.p["review_count"](record(conformance=[1, 2]), "conform"), 2)
        self.assertEqual(self.p["review_count"](None, "conform"), 0)

    def test_storing_an_approval_needs_an_approving_latest_review(self):
        store = self.p["store_approval"]
        with self.assertRaisesRegex(self.Refused, "no approved review to store"):
            store(record([version(1)]))
        value = record([version(1, results=("approved",))])
        store(value)
        self.assertEqual(value["approved"], {"version": 1, "sha256": value["versions"][0]["sha256"], "at": "t0",
                                             "reviewer": "codex", "reviewerVersion": "m"})
        fresh = self.p["new_record"](3, "issue-3-x", [(1, "a")])
        self.assertEqual((fresh["criteria"], fresh["versions"], fresh["approved"]), ([{"number": 1, "text": "a"}], [], None))
        added = self.p["new_version"](fresh, "text")
        self.assertEqual((added["version"], added["sha256"] == hashlib.sha256(b"text").hexdigest()), (1, True))

    def test_timeouts_and_review_preconditions_refuse_with_usage_exit_codes(self):
        split = self.p["split_timeout"]
        self.assertEqual(split(["3", "p.md"], 2), (["3", "p.md"], 900))
        self.assertEqual(split(["3", "--timeout", "2.5", "p.md"], 2), (["3", "p.md"], 2.5))
        for args in (["--timeout"], ["--timeout", "x"], ["--timeout", "0"], ["--timeout", "86401"], ["--timeout", "nan"]):
            with self.subTest(args=args), self.assertRaises(self.Refused) as caught:
                split(args + ["3", "p"], 2)
            self.assertEqual(caught.exception.code, 1)
        with self.assertRaises(self.Refused):
            split(["3"], 2)
        self.assertEqual(self.p["parse_timeout"](["3", "p.md", "--timeout", "5"]), (3, "p.md", 5.0))
        with self.assertRaisesRegex(self.Refused, "revise needs the latest version to be rejected, and it is absent"):
            self.p["refuse_unless_rejected"](None)
        self.p["refuse_unless_rejected"]("rejected")
        with self.assertRaisesRegex(self.Refused, "must differ"):
            self.p["refuse_unchanged"]({"text": "a"}, "a")
        decided = self.p["refuse_decided"]
        decided({"text": "a"}, "approved", "b")
        for last, text, expected in (("rejected", "b", "use revise"), ("approved", "a", "nothing to submit")):
            with self.subTest(last=last), self.assertRaisesRegex(self.Refused, expected):
                decided({"text": "a"}, last, text)
        value = record([version(1, "a", ("unavailable",))])
        first = value["versions"][0]
        self.assertIs(self.p["pick_version"](value, first, "unavailable", "a"), first)
        self.assertEqual(self.p["pick_version"](value, first, "unavailable", "b")["version"], 2)

    def test_verdict_and_conformance_lines_are_exact_and_case_sensitive(self):
        verdict, conformance = self.p["parse_verdict"], self.p["parse_conformance"]
        self.assertEqual(verdict("﻿\n  \nVERDICT: APPROVED  \nbecause"), "approved")
        self.assertEqual(verdict("VERDICT: REJECTED"), "rejected")
        self.assertEqual(conformance("CONFORMANCE: CONFORMS\n"), "conforms")
        self.assertEqual(conformance("CONFORMANCE: DEVIATES\nx"), "deviates")
        for text in ("", "verdict: approved", "VERDICT: APPROVED?"):
            with self.subTest(text=text), self.assertRaises(self.p["CodexUnavailable"]):
                verdict(text)
        with self.assertRaises(self.p["CodexUnavailable"]):
            conformance("VERDICT: APPROVED")
        prompt = self.p["build_prompt"](3, [(1, "a"), (2, "b")], "THE PLAN")
        self.assertIn("of\nissue #3, verbatim", prompt)
        self.assertIn("1. a\n2. b", prompt)
        self.assertTrue(prompt.rstrip().endswith("THE PLAN"))
