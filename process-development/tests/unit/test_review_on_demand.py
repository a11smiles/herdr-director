"""A delivery review is requested on demand: within one broker pass of a Task reaching Complete, not at the next :00/:30."""
import copy
import json
import tempfile
import unittest
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import job_cli
from kit.runtime.jobs import collect_delivery_queue
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore

HEAD = "a" * 40
JOB = "completed-work-review"


class Inline:
    """The one-worker pool, run at once: what a poll hands it is done when the poll returns."""
    def submit(self, call, *args):
        future = Future()
        try:
            future.set_result(call(*args))
        except Exception as error:
            future.set_exception(error)
        return future

    def shutdown(self, wait=True):
        pass


def complete(state, issue, head=HEAD, pr=None):
    state["tasks"][str(issue)] = dict(stage="complete", active=None, publication=dict(pr=pr or issue + 100, head=head),
                                      historyBaseline=dict(remaining={"delivery-review": 5}))


class OnDemandTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryStore()
        self.db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
        self.db.state.setdefault("tasks", {})
        self.collected = []
        self.said = []
        self.job = self.service()
        patcher = patch("builtins.print", lambda *words, **_: self.said.append(" ".join(map(str, words))))
        patcher.start()
        self.addCleanup(patcher.stop)

    def service(self):
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), self.db, lambda: True)
        job.collect = self.collect
        job.prepare_row = Mock(return_value=False)    # the slot's own preparation is tested in test_scheduled_review
        return job

    def collect(self):
        """The manual slot the broker takes: a reserved slot of the review job with its inventory."""
        slot = f"o/r/{JOB}/2026-12-22T06:07:{len(self.collected):02d}+00:00"
        rows = [dict(issue=int(k), pr=t["publication"]["pr"], head=t["publication"]["head"], mode="first", last=None,
                     lastVerdict=None, findingsCount=0, legacy=False, merges=[], claim="free")
                for k, t in sorted(self.db.state["tasks"].items()) if t["stage"] == "complete"]
        collect_delivery_queue(self.db, "host", 1, JOB, slot, lambda: dict(scanned=len(rows), items=rows, left=0))
        self.collected.append(slot)
        return [dict(job=JOB, slot=slot, manual=True, started=True)]

    def step(self):
        return self.job.advance(Mock(), Mock())

    def test_a_task_that_reaches_complete_has_its_review_requested_in_the_next_pass_and_it_is_said(self):
        complete(self.db.state, 19)
        self.step()
        self.assertEqual(len(self.collected), 1)
        self.assertEqual(self.db.state["jobs"][self.collected[0]]["issues"], [19])
        self.assertTrue(any("Task #19" in line and "on demand" in line for line in self.said), self.said)

    def test_the_request_is_made_within_one_poll_of_the_completion_not_at_the_half_hour(self):
        clock = Mock(return_value=0)
        with patch("kit.runtime.scheduled_review.time.monotonic", clock):
            self.job.poll()                       # idle at :00: the pass looks, finds nothing, and rests a minute
            self.job.poll()
            self.assertEqual(self.job.next_at, 60)
            complete(self.db.state, 19)           # complete at :07
            clock.return_value = 59
            self.job.poll()
            self.assertEqual(self.collected, [])
            clock.return_value = 60
            self.job.poll()
        self.assertEqual(len(self.collected), 1)

    def test_a_burst_of_tasks_completing_in_one_pass_is_one_run_over_the_whole_queue(self):
        for issue in (19, 20, 21):
            complete(self.db.state, issue)
        self.step()
        self.step()
        self.assertEqual(len(self.collected), 1)
        self.assertEqual(self.db.state["jobs"][self.collected[0]]["issues"], [19, 20, 21])

    def test_a_task_completing_while_a_review_runs_gets_exactly_one_follow_up_after_it(self):
        clock = Mock(return_value=0)
        with patch("kit.runtime.scheduled_review.time.monotonic", clock):
            complete(self.db.state, 19)
            self.step()
            complete(self.db.state, 20)
            clock.return_value = 61
            self.step()
            self.assertEqual(len(self.collected), 1)          # never a second run beside the running one
            self.db.state["jobs"][self.collected[0]]["state"] = "complete"
            self.step()
            clock.return_value = 130
            self.step()
        self.assertEqual(len(self.collected), 2)
        self.assertEqual(self.db.state["jobs"][self.collected[1]]["issues"], [19, 20])

    def test_a_head_that_already_has_its_review_is_not_requested_again(self):
        complete(self.db.state, 19)
        self.db.state["actions"]["r1"] = dict(id="r1", issue=19, stage="delivery-review", head=HEAD, status="settled",
                                              cause=f"review/119/{HEAD}")
        self.db.state["stages"]["19/delivery-review"] = ["r1"]
        self.step()
        self.assertEqual(self.collected, [])

    def test_a_restart_after_the_request_runs_it_once(self):
        complete(self.db.state, 19)
        self.step()
        self.db.state["jobs"][self.collected[0]]["state"] = "complete"
        self.job = self.service()
        self.step()
        self.assertEqual(len(self.collected), 1)

    def test_a_failing_request_keeps_the_installed_backoff_and_is_made_again_after_it(self):
        complete(self.db.state, 19)
        calls = []
        def failing():
            calls.append(1)
            raise OSError("boom")
        self.job.collect = failing
        clock = Mock(return_value=100)
        with patch("kit.runtime.scheduled_review.time.monotonic", clock):
            with self.assertRaises(OSError):
                self.step()
            clock.return_value = 399
            self.step()
            self.assertEqual(len(calls), 1)
            clock.return_value = 400
            with self.assertRaises(OSError):
                self.step()
        self.assertEqual(len(calls), 2)

    def test_with_nothing_complete_the_half_hour_slot_is_the_installed_one_and_nothing_is_requested(self):
        slot = f"o/r/{JOB}/2026-12-22T06:30:00+00:00"
        collect_delivery_queue(self.db, "host", 1, JOB, slot, lambda: dict(scanned=0, items=[], left=0))
        self.assertEqual(self.db.state["jobs"][slot]["state"], "complete")
        before = copy.deepcopy(self.db.state)
        self.assertIsNone(self.step())
        self.assertEqual((self.collected, self.db.state), ([], before))


class WorldTests(unittest.TestCase):
    def test_the_real_manual_collection_reserves_the_slot_with_the_inventory_of_every_complete_task(self):
        db = MemoryStore()
        db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
        db.state.setdefault("tasks", {})
        for issue in (19, 20):
            complete(db.state, issue)
        rows = [dict(issue=i, pr=i + 100, head=HEAD, mode="first", last=None, lastVerdict=None, findingsCount=0, legacy=False,
                     merges=[], claim="free") for i in (19, 20)]
        now = datetime(2026, 12, 22, 6, 7, 20, tzinfo=timezone.utc)
        cfg = dict(machine="host", worktree="/nowhere", witness="/nowhere/w", project="o/r", trainEnabled=True)
        binding = dict(slug="o/r", project={})
        window = dict(sinceMs=0)
        def collect():
            return job_cli.collect_now(cfg, db, now, JOB, read_reviews=lambda b: dict(scanned=2, items=rows, left=0),
                                       director_window=lambda c, s: window)
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()), \
                patch.object(job_cli, "project_binding", return_value=binding), \
                patch.object(job_cli, "schedules", return_value=dict(jobs={JOB: dict(group="train", minutes=[0, 30])})):
            job = ScheduledReview(cfg, db, lambda: True)
            job.collect = collect
            job.advance(Mock(), Mock())
        slots = [k for k, v in db.state["jobs"].items() if v["job"] == JOB]
        self.assertEqual(len(slots), 1)
        self.assertEqual(db.state["jobs"][slots[0]]["issues"], [19, 20])
        self.assertTrue(db.state["jobs"][slots[0]]["manual"])


if __name__ == "__main__":
    unittest.main()
