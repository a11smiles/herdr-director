from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from kit.runtime.debt_filing import assign_filing, observe_filing_exit
from kit.runtime.dispatch import reserve
from kit.runtime.worker_receipts import action_area
from test_effects import MemoryStore


class FilingRetryBudgetTests(unittest.TestCase):
    def test_five_finished_workers_close_filing_intake_without_charging_the_source_tasks_reviews(self):
        db = MemoryStore()
        db.state.update(owner=dict(machine="m", terminal="director"),
                        incidentalFindings={"finding":dict(issue=413, status="awaiting-architect")})
        with TemporaryDirectory() as root:
            cfg = dict(project=db.state["project"], machine="m", worktree="/project", checkoutRoot=root)
            for ordinal in range(1, 6):
                worker = reserve(db.state, 413, "backlog-filing", "finding", 1)
                self.assertEqual(worker["ordinal"], ordinal)
                worker.update(status="launched", terminal=f"worker-{ordinal}")
                (action_area(cfg, worker["id"]) / "outbox").mkdir(parents=True)
                observe_filing_exit(cfg, db, worker, lambda: True,
                                    read=lambda *_: dict(address=worker["terminal"], state="finished"))
            self.assertEqual(db.state["actions"][worker["id"]]["disposition"], "exhausted")
            check_capacity = Mock()
            assign_filing(cfg, db, {}, "finding", lambda: True, check_capacity)
            check_capacity.assert_not_called()
            self.assertEqual(set(db.state["stages"]), {"413/backlog-filing"})
            self.assertEqual(len(db.state["actions"]), 5)
            # the spent finding is closed with that record instead of waiting for a filing that never comes
            finding = db.state["incidentalFindings"]["finding"]
            self.assertEqual((finding["status"], finding["notFiled"]), ("filed", "five filing turns ended without a filing"))
