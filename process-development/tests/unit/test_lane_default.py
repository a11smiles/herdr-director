"""A Task body filed without a valid Lane line gets the default lane instead of a standing refusal."""
import runtime_loaded  # noqa: F401
import unittest

from kit.runtime.lane_default import with_lane

BODY = "### Context\n\n- Parent: #12\n- Budget: 10 minutes\n- Blocked by: none\n\n### Acceptance criteria\n\n- [ ] 1. Given a, when b, then c\n"


class LaneDefaultTests(unittest.TestCase):
    def test_a_missing_or_invalid_or_repeated_lane_becomes_one_standard_lane_after_the_parent(self):
        for body, lane in ((BODY, "Standard"), (BODY.replace("- Budget", "- Lane: Huge\n- Budget"), "Standard"),
                           (BODY.replace("- Budget", "- Lane: High\n- Lane: Trivial\n- Budget"), "High"),
                           (BODY.replace("- Budget", "- Lane: Huge\n- Lane: Trivial\n- Budget"), "Trivial")):
            fixed = with_lane(body)
            self.assertEqual(fixed.count("Lane:"), 1)
            self.assertIn(f"- Parent: #12\n- Lane: {lane}\n", fixed)
        self.assertEqual(with_lane(BODY.replace("- Budget", "- Lane: High\n- Budget")), BODY.replace("- Budget", "- Lane: High\n- Budget"))

    def test_the_writer_accepts_the_defaulted_lane(self):
        import sys, runpy
        from pathlib import Path
        import kit.runtime.lane_default as module
        scripts = Path(module.__file__).resolve().parents[1] / "scripts"
        sys.path.insert(0, str(scripts))
        try:
            import delivery_check
            self.assertEqual(delivery_check.LANE.findall(with_lane(BODY)), ["Standard"])
            self.assertEqual(delivery_check.LANE.findall(BODY), [])
        finally:
            sys.path.remove(str(scripts))

    def test_scope_tasks_and_filing_specs_carry_the_default(self):
        from kit.runtime.question_hold import scope_tasks
        self.assertIn("- Lane: Standard", scope_tasks(dict(tasks=[dict(title="t", body=BODY)]))[0]["body"])
        self.assertIn("- Lane: Standard", scope_tasks(dict(task=dict(title="t", body=BODY)))[0]["body"])


if __name__ == "__main__":
    unittest.main()


from test_debt_filing import DebtFilingTests as _Base  # noqa: E402


class FilingGetsTheDefault(_Base):
    def test_a_debt_filing_whose_tasks_have_no_lane_is_written_with_the_default(self):
        from unittest.mock import Mock
        from kit.runtime.debt_filing import advance_filing
        self.spec["tasks"] = [dict(title="First", body=BODY)]
        self.queue(self.identity, self.spec)
        written, made = [], {}
        def write(binding, identity, spec, kind, parent, row):
            written.append(row["body"] if kind == "Task" else None)
            if kind == "Task":
                made[row["body"]] = 14
            return 12 if kind == "Requirement" else 14
        advance_filing(self.cfg, self.store, self.binding, self.identity, lambda: True, write=write, validate=Mock(),
                       child=lambda binding, parent, body: made.get(body), measure=lambda *_: dict(overLimit=False, otherIteration=[], tasks=[14]))
        self.assertIn("- Lane: Standard", [b for b in written if b][0])


del _Base
