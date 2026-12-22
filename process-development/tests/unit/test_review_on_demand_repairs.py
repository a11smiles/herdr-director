"""The on-demand delivery review, repaired: it is blocked only by a review that can still run, and it says which."""
import contextlib
import threading
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from kit.runtime import broker_cli, check_budget, job_cli, job_detach
from kit.runtime.dispatch import Refused
from kit.runtime.job_cli import slot_rows
from kit.runtime.jobs import collect_delivery_queue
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


class WorkerTests(RepairBase):
    """The worker of `inventory-due --now [--on-demand]`, through the entry point the detached tick runs."""
    CFG = dict(machine="host", worktree="/nowhere", witness="/nowhere/w", project="o/r", trainEnabled=True)

    def run_worker(self, reads, *, on_demand=True):
        rt = types.SimpleNamespace(cfg=self.CFG, store=self.db)
        args = types.SimpleNamespace(now=True, on_demand=on_demand, job=JOB, slot=None, since_ms=None)
        with patch.object(job_cli, "project_binding", return_value=dict(slug="o/r", project={})), \
                patch.object(job_cli, "schedules", return_value=dict(jobs={JOB: dict(group="train", minutes=[0, 30])})), \
                patch.object(job_cli, "review_inventory", reads), \
                patch.dict(job_cli.collect_now.__kwdefaults__, director_window=lambda cfg, state: dict(sinceMs=0)):
            return broker_cli._collect_inline(rt, args, NOW)

    def queue(self, *issues):
        return Mock(return_value=dict(scanned=len(issues), items=[row(i, i + 100, HEAD) for i in issues], left=0))

    def test_an_on_demand_slot_is_marked_as_the_process_own_request_and_not_as_a_persons(self):
        complete(self.db.state, 19)
        (made,) = self.run_worker(self.queue(19))
        record = self.db.state["jobs"][made["slot"]]
        self.assertIs(record.get("onDemand"), True)
        self.assertNotIn("manual", record)
        self.assertEqual((made["started"], made["manual"]), (True, False))
        (listed,) = slot_rows(self.CFG, self.db, JOB, made["slot"])
        self.assertEqual(listed["manual"], False)

    def test_a_panel_run_now_is_still_marked_as_asked_for_by_a_person(self):
        (made,) = self.run_worker(self.queue(19), on_demand=False)
        record = self.db.state["jobs"][made["slot"]]
        self.assertIs(record.get("manual"), True)
        self.assertNotIn("onDemand", record)
        self.assertEqual(made["manual"], True)

    def test_a_refused_start_leaves_no_slot_behind_and_says_why(self):
        unavailable = Mock(side_effect=Refused("review queue unavailable (exit 1)"))
        (made,) = self.run_worker(unavailable)
        self.assertEqual((made["started"], self.db.state.get("jobs", {})), (False, {}))
        self.assertIn("review queue unavailable", made["reason"])

    def test_a_failed_start_leaves_no_slot_behind_and_is_raised(self):
        with self.assertRaises(OSError):
            self.run_worker(Mock(side_effect=OSError("disk")))
        self.assertEqual(self.db.state.get("jobs", {}), {})

    def test_a_refused_start_of_a_panel_run_now_is_left_for_the_tick_as_before(self):
        self.run_worker(Mock(side_effect=Refused("review queue unavailable (exit 1)")), on_demand=False)
        self.assertEqual(len(self.db.state["jobs"]), 1)


class RequestJournalTests(RepairBase):
    """The request is kept in the journal: its tries, and its end when the Task leaves Complete."""
    LISTED = True

    def service(self):
        job = super().service()
        def collect():
            slot = f"o/r/{JOB}/2026-12-22T06:07:{len(self.collected):02d}+00:00"
            rows = [row(int(k), t["publication"]["pr"], HEAD) for k, t in sorted(self.db.state["tasks"].items())
                    if t["stage"] == "complete" and self.LISTED]
            collect_delivery_queue(self.db, "host", 1, JOB, slot, lambda: dict(scanned=len(rows), items=rows, left=0))
            self.collected.append(slot)
            return [dict(job=JOB, slot=slot, started=True)]
        job.collect = collect
        return job

    def close_all(self):
        for record in self.db.state.get("jobs", {}).values():
            record["state"] = "complete"

    def test_the_tries_of_a_task_the_board_does_not_list_survive_a_restart_of_the_broker(self):
        self.LISTED = False
        complete(self.db.state, 19)
        for _ in range(8):
            self.job = self.service()                  # the broker restarts before every pass
            self.step()
            self.close_all()
        self.assertEqual(len(self.collected), 3)

    def test_the_entry_of_a_task_that_left_complete_is_dropped_and_that_of_one_still_complete_is_kept(self):
        for issue in (19, 20, 22):
            complete(self.db.state, issue)
        self.step()
        self.close_all()
        self.assertEqual(sorted(self.db.state["reviewRequests"]), ["19", "20", "22"])
        self.db.state["tasks"]["19"]["stage"] = "development"      # back to development
        self.db.state["landedTasks"] = {"20": {}}                  # merged
        self.step()
        self.assertEqual(sorted(self.db.state["reviewRequests"]), ["22"])
        del self.db.state["tasks"]["22"]                           # closed
        self.step()
        self.assertEqual(self.db.state["reviewRequests"], {})

    def test_an_idle_pass_writes_nothing_to_the_journal(self):
        complete(self.db.state, 19)
        self.step()
        self.close_all()
        tip = self.db.tip
        self.step()
        self.assertEqual(self.db.tip, tip)

    def test_the_follow_up_of_a_task_that_completed_during_a_review_starts_in_the_pass_after_it_closes(self):
        clock = Mock(return_value=1000.0)
        with patch("kit.runtime.scheduled_review.time.monotonic", clock):
            complete(self.db.state, 19)
            self.step()
            complete(self.db.state, 20)
            self.step()
            self.assertEqual(len(self.collected), 1)             # never a second run beside the running one
            self.close_all()                                     # the first review ends
            self.step()                                          # the very next pass, the clock not moved
        self.assertEqual(len(self.collected), 2)
        self.assertEqual(self.db.state["jobs"][self.collected[1]]["issues"], [19, 20])


if __name__ == "__main__":
    unittest.main()
