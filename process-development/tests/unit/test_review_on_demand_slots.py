"""The review slots as the on-demand request reads them: a slot with a reviewer still out is never closed, a slot that only
waits does not hold up another Task's review, a worker that is gone frees its slot, and every refusal is said."""
import json
import tempfile
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import broker_cli, job_cli, job_detach
from kit.runtime.delivery_review import review_cause
from kit.runtime.dispatch import Refused
from kit.runtime.jobs import building
from kit.runtime.review_on_demand import blocking_slot
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import HEAD, JOB, Inline, complete
from test_review_on_demand_repairs import NOW, RepairBase, open_slot
from test_review_slot_progress import H345, row, stale_journal

CFG = dict(machine="host", worktree="/nowhere", witness="/nowhere/w", project="o/r", trainEnabled=True)
EVIDENCE = dict(next="review-evidence", pr=105, head=HEAD, evidence="e" * 8, inputs="i" * 8)
WAITING = dict(next="await-ci", pr=120, head=HEAD, checks="c" * 8, count=1)


def run_worker(db, cfg=CFG):
    """The worker of `inventory-due --now --on-demand` over a review queue that lists every Complete Task, as it runs."""
    rows = [row(int(k), t["publication"]["pr"], HEAD) for k, t in sorted(db.state["tasks"].items()) if t["stage"] == "complete"]
    rt = types.SimpleNamespace(cfg=cfg, store=db)
    args = types.SimpleNamespace(now=True, on_demand=True, job=JOB, slot=None, since_ms=None)
    with patch.object(job_cli, "project_binding", return_value=dict(slug="o/r", project={})), \
            patch.object(job_cli, "schedules", return_value=dict(jobs={JOB: dict(group="train", minutes=[0, 30])})), \
            patch.object(job_cli, "review_inventory", Mock(return_value=dict(scanned=len(rows), items=rows, left=0))), \
            patch.dict(job_cli.collect_now.__kwdefaults__, director_window=lambda cfg_, state: dict(sinceMs=0)):
        return broker_cli._collect_inline(rt, args, NOW)


def out(db, issue, prepared):
    """A reviewer admitted for this evidence and not yet settled."""
    db.state["actions"]["r%d" % issue] = dict(id="r%d" % issue, issue=issue, stage="delivery-review", head=HEAD,
                                              status="launched", cause=review_cause(prepared))
    db.state["stages"]["%d/delivery-review" % issue] = ["r%d" % issue]


class ReviewerOutTests(unittest.TestCase):
    """A slot whose reviewer is out (launched, not settled) is the only place its verdict can be published."""

    def setUp(self):
        self.db = MemoryStore()
        stale_journal(self.db, slots=[])
        self.slot = f"o/r/{JOB}/2026-12-22T11:30:00+00:00"
        # The same head, its inputs measured anew: the earlier runs do not cover it, so the slot launches a reviewer.
        new = dict(next="review-evidence", pr=836, head=H345, evidence="f" * 8, inputs="j" * 8)
        self.db.state.setdefault("jobs", {})[self.slot] = dict(job=JOB, slot=self.slot, state="reserved", epoch=1, inventory="x", scanned=1,
                                                left=0, issues=[345], candidates=[row(345, 836, H345)],
                                                preparations={"345": new}, verdicts={})
        self.launched = []
        patcher = patch("builtins.print", lambda *words, **_: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            self.job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), self.db, lambda: True,
                                       launch=self.launch, publish=Mock(return_value=True))
        self.job.collect = Mock(return_value=[])
        self.job.prepare_row = Mock(return_value=False)

    def launch(self, slot, row_, prepared, cause):
        self.db.state["actions"]["live"] = dict(id="live", issue=345, stage="delivery-review", head=H345, status="launched",
                                                cause=cause, slot=slot)
        self.db.state["stages"]["345/delivery-review"].append("live")
        self.db.tip += 1
        self.launched.append(slot)
        return True

    def passes(self, count):
        for _ in range(count):
            self.job.advance(Mock(), Mock())

    def test_a_slot_whose_reviewer_is_launched_for_a_stopped_task_stays_open_until_the_reviewer_settles(self):
        self.passes(4)
        self.assertEqual(self.launched, [self.slot])
        self.assertEqual(self.db.state["jobs"][self.slot]["state"], "reserved")
        self.db.state["actions"]["live"]["status"] = "settled"
        self.passes(2)
        self.assertEqual(self.db.state["jobs"][self.slot]["state"], "complete")
        self.assertEqual(self.launched, [self.slot])


class OneAnswerTests(unittest.TestCase):
    """Whether a slot blocks a request is one answer, the broker's and the worker's."""

    def scenes(self):
        waiting = MemoryStore()
        open_slot(waiting, NOW - timedelta(minutes=3), issues=(20,), prepared={"20": WAITING})
        running = MemoryStore()
        open_slot(running, NOW - timedelta(minutes=3), issues=(5,), prepared={"5": dict(EVIDENCE)})
        for issue in (5, 6, 7):     # all three seats are taken
            out(running, issue, EVIDENCE)
        one_out = MemoryStore()
        open_slot(one_out, NOW - timedelta(minutes=3), issues=(5,), prepared={"5": dict(EVIDENCE)})
        out(one_out, 5, EVIDENCE)
        unprepared = MemoryStore()
        open_slot(unprepared, NOW - timedelta(minutes=3), issues=(5,))
        old = MemoryStore()
        open_slot(old, NOW - timedelta(hours=3), inventory=False)
        return dict(waiting=(waiting, False), running=(running, True), one_out=(one_out, False), unprepared=(unprepared, True), old=(old, False))

    def test_the_worker_refuses_exactly_the_slots_that_block_the_broker_and_no_others(self):
        for name, (db, blocks) in self.scenes().items():
            with self.subTest(name):
                db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
                db.state.setdefault("tasks", {})
                complete(db.state, 19)
                self.assertEqual(bool(blocking_slot(db.state, NOW)), blocks)
                (made,) = run_worker(db)
                self.assertEqual(made["started"], not blocks, made)


class DeadWorkerTests(RepairBase):
    """A review slot reserved by a collecting worker that is gone is cleared at once, whatever its age."""

    def setUp(self):
        super().setUp()
        self.clock = Mock(return_value=1000.0)
        for patcher in (patch("kit.runtime.scheduled_review.time.monotonic", self.clock),):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.when = NOW
        self.job.now = lambda: self.when
        self.job.collect = self.collect
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        self.job.cfg = dict(self.job.cfg, cache=self.cache.name, project="o/r", trainEnabled=True)
        complete(self.db.state, 19)

    def collect(self):
        self.collected.append(1)
        return run_worker(self.db, dict(self.job.cfg))

    def passes(self, count):
        for _ in range(count):
            self.step()
            self.clock.return_value += 61
            self.when += timedelta(seconds=61)

    def reserved(self):
        return [s for s, r in self.db.state["jobs"].items() if r.get("onDemand") and 19 in r.get("issues", [])]

    def test_a_slot_older_than_two_hours_with_no_inventory_costs_one_worker_and_the_review_is_reserved(self):
        old = open_slot(self.db, NOW - timedelta(hours=3), inventory=False)
        self.passes(5)
        self.assertEqual(len(self.collected), 1)
        self.assertEqual(len(self.reserved()), 1)
        self.assertNotIn(old, self.db.state["jobs"])

    def test_a_worker_killed_minutes_ago_frees_its_slot_within_a_pass_and_it_is_said(self):
        dead = open_slot(self.db, NOW - timedelta(minutes=10), inventory=False)
        self.passes(2)
        self.assertEqual(len(self.reserved()), 1)
        self.assertNotIn(dead, self.db.state["jobs"])
        said = [line for line in self.said if dead.rsplit("/", 1)[-1] in line]
        self.assertTrue(any("worker" in line and "gone" in line for line in said), self.said)

    def test_a_slot_whose_worker_still_holds_the_job_lock_is_waited_for(self):
        live = open_slot(self.db, NOW - timedelta(seconds=30), inventory=False)
        with building(job_detach.lock_path(self.job.cfg, JOB)) as mine:
            self.assertTrue(mine)
            self.passes(3)
        self.assertEqual((self.collected, list(self.db.state["jobs"])), ([], [live]))

    def test_a_worker_that_hangs_past_its_own_timeout_frees_its_slot_even_with_the_lock_held(self):
        hung = open_slot(self.db, NOW - timedelta(seconds=job_detach.LIFE + 130), inventory=False)
        with building(job_detach.lock_path(self.job.cfg, JOB)):
            self.passes(2)
        self.assertNotIn(hung, self.db.state["jobs"])
        self.assertEqual(len(self.collected), 1)


class RefusalSaidTests(RepairBase):
    """Every refusal of a request is said once for its slot and reason; the same one again is not said again."""

    def setUp(self):
        super().setUp()
        self.clock = Mock(return_value=1000.0)
        patcher = patch("kit.runtime.scheduled_review.time.monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.why = "not started: already running: completed-work-review 06:00 (reserved)"
        self.job.collect = lambda: [dict(job=JOB, slot=None, started=False, reason=self.why)]
        complete(self.db.state, 19)

    def passes(self, count):
        for _ in range(count):
            self.step()
            self.clock.return_value += 61

    def test_a_refusal_is_said_once_however_often_it_is_met_and_again_when_its_reason_changes(self):
        self.passes(4)
        self.assertEqual(len([line for line in self.said if self.why in line]), 1, self.said)
        self.why = "not started: project Director is stopped"
        self.passes(3)
        self.assertEqual(len([line for line in self.said if self.why in line]), 1, self.said)


class KilledWorkerTests(unittest.TestCase):
    """The worker of an on-demand request that ends without an answer leaves its fault on the slot it reserved."""

    def test_a_worker_ended_without_an_answer_is_a_fault_the_broker_reads_on_the_slot(self):
        db = MemoryStore()
        db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
        slot = open_slot(db, NOW, inventory=False)
        with tempfile.TemporaryDirectory() as cache:
            rt = types.SimpleNamespace(cfg=dict(cache=cache), store=db)
            args = types.SimpleNamespace(job=JOB, now=True, on_demand=True, slot=None, since_ms=None)
            gone = Mock(poll=Mock(return_value=-9))
            with patch("builtins.print"), self.assertRaises(Refused):
                job_detach.answer(rt, args, ["worker"], spawn=Mock(return_value=gone), now=NOW)
        self.assertIn("without an answer", db.state["jobs"][slot]["fault"])


class WaitingSlotTests(RepairBase):
    """A slot that only waits (for checks, or after a refused launch) holds up no other Task's review; one whose reviewer is
    out does, so that two reviewers never run at once."""

    def setUp(self):
        super().setUp()
        self.clock = Mock(return_value=1000.0)
        patcher = patch("kit.runtime.scheduled_review.time.monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job.now = lambda: NOW
        complete(self.db.state, 19)

    def test_a_task_that_completes_while_another_waits_for_its_checks_is_requested_in_the_next_pass(self):
        open_slot(self.db, NOW - timedelta(minutes=7), issues=(20,), prepared={"20": dict(WAITING)})
        self.step()
        self.assertEqual(len(self.collected), 1)

    def test_a_task_that_completes_while_a_reviewer_is_out_waits_and_is_requested_in_the_pass_after_the_slot_closes(self):
        slot = open_slot(self.db, NOW - timedelta(minutes=7), issues=(5,), prepared={"5": dict(EVIDENCE)})
        for issue in (5, 6, 7):     # all three seats are taken
            out(self.db, issue, EVIDENCE)
        for _ in range(3):
            self.step()
        self.assertEqual(self.collected, [])
        self.db.state["jobs"][slot]["state"] = "complete"
        self.step()
        self.assertEqual(len(self.collected), 1)

    def test_a_task_that_completes_while_a_launch_is_refused_is_requested_in_the_next_pass(self):
        open_slot(self.db, NOW - timedelta(minutes=7), issues=(5,), prepared={"5": dict(EVIDENCE)})
        del self.job.continue_prepared
        self.job.launch = Mock(side_effect=OSError("the terminal refused"))
        with self.assertRaises(OSError):
            self.step()
        self.step()
        self.assertEqual(len(self.collected), 1)


class FollowUpTests(RepairBase):
    """The Task that waits for its checks in its slot and the Task that completed meanwhile are each reviewed once."""

    def test_each_cause_is_launched_once_across_the_waiting_slot_and_the_on_demand_slot(self):
        clock = Mock(return_value=1000.0)
        patcher = patch("kit.runtime.scheduled_review.time.monotonic", clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job.now = lambda: NOW
        complete(self.db.state, 20)
        complete(self.db.state, 19)
        open_slot(self.db, NOW - timedelta(minutes=7), issues=(20,), prepared={"20": dict(WAITING)})
        launched = []
        def launch(slot, row_, prepared, cause):
            name = "a%d" % len(launched)
            self.db.state["actions"][name] = dict(id=name, issue=row_["issue"], stage="delivery-review", head=row_["head"],
                                                  status="launched", cause=cause, slot=slot)
            self.db.state["stages"].setdefault("%d/delivery-review" % row_["issue"], []).append(name)
            launched.append((row_["issue"], cause))
            return True
        checks = dict(green=False)
        def prepare(state, slot, job, row_, prepared, key, observe, inventory):
            if not checks["green"]:
                return False                       # the checks are still running
            ready = dict(EVIDENCE, pr=row_["pr"], head=row_["head"])
            self.job.record(state, slot, job, row_["issue"], ready, prepared)
            return True
        del self.job.continue_prepared
        self.job.launch, self.job.prepare_row = launch, prepare
        self.job.collect = lambda: self.collected.append(1) or run_worker(self.db)
        self.step()
        self.assertEqual(len(self.collected), 1)             # the Task that completed meanwhile is requested at once
        checks["green"] = True
        for _ in range(12):
            self.step()
            clock.return_value += 61
        self.assertEqual(sorted(issue for issue, _ in launched), [19, 20])
        self.assertEqual(len(set(launched)), 2)


class RefusedRequestTests(RepairBase):
    """A request the worker cannot answer is tried again within the minute, not after the failure back-off."""

    def test_a_worker_that_ended_without_an_answer_is_asked_again_after_a_minute(self):
        clock = Mock(return_value=1000.0)
        complete(self.db.state, 19)
        def gone():
            self.collected.append(1)
            raise Refused("completed-work-review worker ended without an answer (exit -9)")
        self.job.collect = gone
        with patch("kit.runtime.scheduled_review.time.monotonic", clock):
            with self.assertRaises(Refused):
                self.step()
            clock.return_value += 61
            with self.assertRaises(Refused):
                self.step()
        self.assertEqual(len(self.collected), 2)


if __name__ == "__main__":
    unittest.main()
