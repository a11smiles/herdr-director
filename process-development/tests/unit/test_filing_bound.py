import unittest
from unittest.mock import Mock, patch

from kit.runtime import debt_filing
from kit.runtime.dispatch import reserve
from test_effects import MemoryStore


class FilingBoundTests(unittest.TestCase):
    def state(self, open_filings):
        db = MemoryStore()
        db.state.update(owner=dict(machine="m", terminal="director"),
                        incidentalFindings={"finding": dict(issue=450, status="awaiting-architect", digest="d")})
        for issue in range(1, open_filings + 1):
            reserve(db.state, issue, "backlog-filing", f"other-{issue}", 1)
        return db

    def test_open_filing_sessions_are_counted_across_the_project(self):
        db = self.state(2)
        reserve(db.state, 9, "development", "work", 1)
        self.assertEqual(debt_filing.filing_sessions(db.state), 2)
        next(iter(db.state["actions"].values()))["status"] = "settled"
        self.assertEqual(debt_filing.filing_sessions(db.state), 1)
        self.assertEqual(debt_filing.filing_sessions({}), 0)

    def test_a_finding_waits_for_a_filing_session_and_never_for_a_delivery_slot(self):
        cfg = dict(project="o/r", machine="m", witness="/nowhere/w", targets={})
        full = Mock(side_effect=AssertionError("backlog filing asked for a delivery slot"))
        db = self.state(debt_filing.FILING_SESSIONS)
        with patch.object(debt_filing, "read_plan") as packet:
            self.assertIsNone(debt_filing.assign_filing(cfg, db, {}, "finding", lambda: True, full))
            packet.assert_not_called()
        db = self.state(debt_filing.FILING_SESSIONS - 1)
        with patch.object(debt_filing, "read_plan", side_effect=RuntimeError("reached the packet")):
            with self.assertRaisesRegex(RuntimeError, "reached the packet"):
                debt_filing.assign_filing(cfg, db, {}, "finding", lambda: True, full)
        full.assert_not_called()


if __name__ == "__main__":
    unittest.main()
