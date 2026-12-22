"""The plan reviewer's Plan contents check and conformance's Before every push check."""
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import dispatch, review_contents as rc
from test_broker_cli_destination import Fixture

PLAN_REVIEW = runpy.run_path(str(Path(rc.__file__).resolve().parents[1] / "scripts/plan_review.py"))

TURN = "d" * 64


class MarkTests(unittest.TestCase):
    def setUp(self):
        self.state = dispatch.new_state("repo1")
        self.state["epoch"] = 3

    def test_a_new_draft_turn_and_a_new_development_turn_are_marked_and_no_other_stage_is(self):
        draft = dispatch.reserve(self.state, 4, "refinement", "initial", 3)
        work = dispatch.reserve(self.state, 4, "development", "initial", 3)
        review = dispatch.reserve(self.state, 4, "conformance", "initial", 3)
        self.assertEqual((draft.get("planContents"), draft.get("beforePush")), (1, None))
        self.assertEqual((work.get("beforePush"), work.get("planContents")), (1, None))
        self.assertNotIn("beforePush", review)
        self.assertNotIn("planContents", review)

    def test_a_plan_is_judged_only_when_its_latest_draft_turn_was_marked(self):
        state = dict(stages={"4/refinement": ["old", "new"]}, actions={"old": dict(planContents=1), "new": dict()})
        self.assertFalse(rc.plan_applies(state, 4))
        state["actions"]["new"]["planContents"] = 1
        self.assertTrue(rc.plan_applies(state, 4))
        self.assertFalse(rc.plan_applies(state, 5))
        self.assertFalse(rc.plan_applies({}, 4))

    def test_a_head_is_judged_only_when_the_development_turn_that_delivered_it_was_marked(self):
        state = dict(actions={"a": dict(stage="development", beforePush=1), "b": dict(stage="development"),
                              "c": dict(stage="qa", beforePush=1)})
        self.assertTrue(rc.push_applies(state, dict(artifact="a")))
        self.assertFalse(rc.push_applies(state, dict(artifact="b")))
        self.assertFalse(rc.push_applies(state, dict(artifact="c")))
        self.assertFalse(rc.push_applies(state, dict()))
        self.assertEqual(rc.push_brief({}, state, dict(artifact="b")), "")


class PromptTests(unittest.TestCase):
    def test_the_architect_is_told_the_exact_section_and_labels_the_reviewer_looks_for(self):
        for text in ("`## Plan contents`", "`File types:`", "`Breaks:`", "`Fact-checks:`", "or `none`",
                     "rejects a plan that lacks one of the three"):
            self.assertIn(text, rc.DRAFT_NOTE)

    def test_the_plan_check_names_each_element_asks_one_round_and_forbids_new_requirements(self):
        for text in ("(i) `File types:` is absent", "(ii) `Breaks:` is absent", "(iii) `Fact-checks:` is absent",
                     "one `criterion-gap` finding for each missing element",
                     "begin `expected` with `Plan contents (i)`",
                     "presence and plausibility against the plan's own `## Scope` list only",
                     "do not invent a requirement", "report every missing element in this one review",
                     "A plan that has all three is never rejected for this check"):
            self.assertIn(text, rc.PLAN_CHECK)

    def test_the_developer_is_told_the_six_items_and_where_to_write_the_record(self):
        for text in ("/run/process-outbox/before-push.md", "six numbered lines", "each command with its exit status",
                     "`no inputs in this diff`", "`no parsers in this diff`", "`no secrets in this diff`",
                     "Conformance returns revision-required for a missing record or a blank item",
                     "Every correction push writes the record again, on the whole diff"):
            self.assertIn(text, rc.PUSH_NOTE)

    def test_the_conformance_check_demands_the_record_spot_checks_it_and_reports_in_one_round(self):
        for text in ("Return revision-required when it is missing or any of its six items is blank",
                     "re-run the stated linter or suite command where this worker can",
                     "verify the claim against the diff", "`no hand-rolled parser` is false when the diff contains one",
                     "Report every failing item in this one review", "beginning `expected` with `Before every push item N`",
                     "do not add a requirement", "never rejected for this check"):
            self.assertIn(text, rc.PUSH_CHECK)

    def test_the_packet_prompt_carries_the_plan_check_only_when_given_it_and_is_otherwise_unchanged(self):
        plain = PLAN_REVIEW["build_prompt"](3, [(1, "a")], "THE PLAN")
        checked = PLAN_REVIEW["build_prompt"](3, [(1, "a")], "THE PLAN", "\n" + rc.PLAN_CHECK + "\n")
        self.assertNotIn("Plan contents check", plain)
        self.assertIn(rc.PLAN_CHECK, checked)
        self.assertEqual(checked.replace("\n" + rc.PLAN_CHECK + "\n", ""), plain)
        self.assertIn("Answer with a first line of exactly `VERDICT: APPROVED`", checked)


class RecordTests(unittest.TestCase):
    def test_a_record_is_read_from_the_developers_outbox_and_a_missing_one_reads_as_none(self):
        with tempfile.TemporaryDirectory() as scratch:
            cfg = dict(project="o/p", checkoutRoot=scratch)
            from kit.runtime.worker_receipts import action_area
            self.assertIsNone(rc.read_record(cfg, TURN))
            outbox = action_area(cfg, TURN) / "outbox"
            outbox.mkdir(parents=True)
            (outbox / rc.RECORD).write_text("  \n")
            self.assertIsNone(rc.read_record(cfg, TURN))
            (outbox / rc.RECORD).write_text("1. ruff: exit 0\n")
            self.assertEqual(rc.read_record(cfg, TURN), "1. ruff: exit 0")
            (outbox / rc.RECORD).unlink()
            (outbox / rc.RECORD).symlink_to(outbox / "elsewhere")
            self.assertIsNone(rc.read_record(cfg, TURN))

    def test_an_unreadable_directory_binary_or_huge_record_never_raises(self):
        with tempfile.TemporaryDirectory() as scratch:
            cfg = dict(project="o/p", checkoutRoot=scratch)
            from kit.runtime.worker_receipts import action_area
            outbox = action_area(cfg, TURN) / "outbox"
            outbox.mkdir(parents=True)
            record = outbox / rc.RECORD
            record.mkdir()
            self.assertIsNone(rc.read_record(cfg, TURN))
            record.rmdir()
            record.write_text("1. ok")
            record.chmod(0)
            try:
                self.assertIn(rc.read_record(cfg, TURN), (None, "1. ok"))
            finally:
                record.chmod(0o644)
            record.write_bytes(b"\xff\xfe\x00 binary")
            self.assertIsInstance(rc.read_record(cfg, TURN), str)
            record.write_bytes(b"x" * 5_000_000)
            self.assertEqual(len(rc.read_record(cfg, TURN)), rc.RECORD_LIMIT)

    def test_conformance_is_given_the_record_or_told_there_is_none(self):
        state = dict(actions={TURN: dict(stage="development", beforePush=1)})
        task = dict(artifact=TURN)
        with patch.object(rc, "read_record", return_value="1. ruff: exit 0"):
            brief = rc.push_brief({}, state, task)
        self.assertIn(rc.PUSH_CHECK, brief)
        self.assertTrue(brief.endswith("Record:\n1. ruff: exit 0"))
        with patch.object(rc, "read_record", return_value=None):
            self.assertTrue(rc.push_brief({}, state, task).endswith("Record: the developer left none."))


class BriefTests(unittest.TestCase):
    def test_each_stage_brief_carries_its_text_only_for_work_begun_under_the_rule(self):
        with tempfile.TemporaryDirectory() as scratch:
            marked = Fixture("refinement", scratch, previousPlan="old", planContents=1)
            marked.send()
            self.assertIn(rc.DRAFT_NOTE, marked.brief)
            old = Fixture("refinement", scratch, previousPlan="old")
            old.send()
            self.assertNotIn("## Plan contents", old.brief)

            dev = Fixture("development", scratch, beforePush=1)
            dev.send()
            self.assertIn(rc.PUSH_NOTE, dev.brief)
            mid = Fixture("development", scratch)
            mid.send()
            self.assertNotIn("before-push.md", mid.brief)

            plan = Fixture("plan", scratch, plan="digest1")
            plan.state["stages"] = {"7/refinement": ["draft"]}
            plan.state["actions"]["draft"] = dict(planContents=1)
            plan.send()
            self.assertIn(rc.PLAN_CHECK, plan.brief)
            plain = Fixture("plan", scratch, plan="digest1")
            plain.send()
            self.assertNotIn("Plan contents check", plain.brief)

            review = Fixture("conformance", scratch, task=dict(artifact="art"))
            review.state["actions"]["art"] = dict(stage="development", beforePush=1)
            with patch.object(rc, "read_record", return_value=None):
                review.send()
            self.assertIn("Return revision-required when it is missing", review.brief)
            self.assertIn("Record: the developer left none.", review.brief)
            early = Fixture("conformance", scratch, task=dict(artifact="art"))
            early.state["actions"]["art"] = dict(stage="development")
            early.send()
            self.assertNotIn("Before every push", early.brief)


if __name__ == "__main__":
    unittest.main()
