"""The on-demand delivery review, repaired: it is blocked only by a review that can still run, and it says which."""
import contextlib
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from kit.runtime import check_budget, job_cli, job_detach
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import HEAD, JOB, Inline, complete
from test_review_slot_progress import row

NOW = datetime(2026, 12, 22, 6, 7, 20, tzinfo=timezone.utc)


def open_slot(db, at, *, inventory=True, issues=(5,), prepared=None):
    """A review slot of the journal that is not finished: with its inventory (its candidates not yet served), or without."""
    slot = f"o/r/{JOB}/{at.isoformat()}"
    record = dict(job=JOB, slot=slot, state="reserved", epoch=1)
    if inventory:
        record.update(inventory="x", scanned=len(issues), left=0, issues=list(issues),
                      candidates=[row(i, i + 100, HEAD) for i in issues], preparations=prepared or {})
    db.state.setdefault("jobs", {})[slot] = record
    return slot


class RepairBase(unittest.TestCase):
    def setUp(self):
        self.db = MemoryStore()
        self.db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
        self.db.state.setdefault("tasks", {})
        self.collected = []
        self.said = []
        patcher = patch("builtins.print", lambda *words, **_: self.said.append(" ".join(map(str, words))))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job = self.service()

    def service(self):
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), self.db, lambda: True,
                                  launch=Mock(return_value=False), publish=Mock(return_value=False))
        job.collect = lambda: self.collected.append(1) or [dict(job=JOB, slot="s", started=False)]
        job.prepare_row = Mock(return_value=False)
        job.continue_prepared = Mock(return_value=False)      # a reviewer that can still be launched, not launched here
        return job

    def at(self, instant):
        """The broker's clock, as the job reads it, stood at `instant`."""
        self.job.now = lambda: instant
        return contextlib.nullcontext()

    def step(self):
        return self.job.advance(Mock(), Mock())


class BlockingTests(RepairBase):
    def test_a_slot_that_can_still_launch_a_reviewer_blocks_the_request_and_is_named_once(self):
        slot = open_slot(self.db, NOW - timedelta(minutes=3))
        complete(self.db.state, 19)
        with self.at(NOW):
            for _ in range(3):
                self.step()
        self.assertEqual(self.collected, [])
        named = [line for line in self.said if slot in line and "on demand" in line]
        self.assertEqual(len(named), 1, self.said)

    def test_a_slot_with_no_inventory_for_longer_than_a_tick_resumes_does_not_block_the_request(self):
        open_slot(self.db, NOW - timedelta(hours=3), inventory=False)
        complete(self.db.state, 19)
        with self.at(NOW):
            self.step()
        self.assertEqual(len(self.collected), 1)

    def test_a_slot_just_reserved_without_inventory_is_a_worker_running_and_blocks_the_request(self):
        open_slot(self.db, NOW - timedelta(seconds=30), inventory=False)
        complete(self.db.state, 19)
        with self.at(NOW):
            self.step()
        self.assertEqual(self.collected, [])


class OutOfProcessTests(RepairBase):
    """The on-demand collection is the scheduler's own tick, run in a worker of its own: no caller in the broker process
    holds the time budget, which is one global of the process that a concurrent promotion screen reads."""
    def collect(self, rows):
        job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w", cache="/nowhere/c"), self.db,
                              lambda: True)
        job.config = "/nowhere/broker.json"
        seen = []
        def in_process(*args, **kwargs):
            thread = threading.Thread(target=lambda: seen.append(check_budget.remaining()))
            thread.start()
            thread.join()
            return [dict(job=JOB, slot="s", started=True)]
        with patch.object(job_detach, "answer", return_value=rows) as answer, \
                patch.object(job_cli, "_collect_now", side_effect=in_process) as direct:
            result = job.collect()
        return result, answer, direct, seen

    def test_the_collection_is_the_ticks_own_worker_and_the_broker_process_holds_no_budget(self):
        rows = [dict(job=JOB, slot="s", started=True)]
        result, answer, direct, seen = self.collect(rows)
        self.assertEqual(result, rows)
        self.assertEqual(direct.call_count, 0)
        self.assertEqual(seen, [])
        self.assertIsNone(check_budget.remaining())
        (_, args, argv), _ = answer.call_args
        self.assertEqual((args.job, args.now, args.slot, args.since_ms), (JOB, True, None, None))
        self.assertEqual(argv[argv.index("inventory-due"):], ["inventory-due", "--config", "/nowhere/broker.json", "--job", JOB,
                                                              "--now", "--on-demand"])


if __name__ == "__main__":
    unittest.main()
