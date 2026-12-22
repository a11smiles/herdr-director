"""A Task delivered while other reviewers run is reviewed as soon as a reviewer seat is free: never held for a reviewer that is
already out, never past the three seats, never two reviewers on one Task."""
import builtins
import datetime
import json
import types
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from kit.runtime import broker_cli, job_cli
from kit.runtime.dispatch import Refused
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import JOB, Inline, complete
from test_review_on_demand_repairs import NOW, RepairBase, open_slot
from test_review_slot_progress import prepared as prep
from test_review_slot_progress import row as qrow

T0 = datetime.datetime(2026, 12, 22, 12, 7, 20, tzinfo=datetime.timezone.utc)
DELIVERED = {1: 0, 2: 25, 3: 50, 4: 75, 5: 100}


class Run:
    """Five Tasks delivered within 100 s over the real on-demand request and the real slot preparation, with the reviewer
    launch of the kit's own rules (one unsettled run per Task, three seats) and a clock the test moves."""

    def __init__(self, green, review_seconds):
        self.t, self.green, self.review_seconds = [0.0], green, review_seconds
        self.db = MemoryStore()
        self.db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
        self.db.state.setdefault("tasks", {})
        self.db.state.setdefault("jobs", {})
        self.cfg = dict(machine="host", worktree="/nowhere", witness="/nowhere/w", project="o/r", trainEnabled=True)
        self.requested, self.launched, self.refused, self.said, self.raised = {}, {}, [], [], []
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            self.job = ScheduledReview(self.cfg, self.db, lambda: True, launch=self.launch, publish=self.publish)
        self.job.collect, self.job.prepare_row = self.collect, self.prepare_row
        self.job.now = lambda: T0 + datetime.timedelta(seconds=self.t[0])

    def unsettled(self):
        return sum(a["status"] != "settled" for a in self.db.state["actions"].values())

    def launch(self, slot, row, prepared, cause):
        actions = self.db.state["actions"]
        if any(a["issue"] == row["issue"] and a["status"] != "settled" for a in actions.values()):
            self.refused.append(row["issue"])
            raise Refused("prior delivery needs reconciliation")
        if self.unsettled() >= 3:
            self.refused.append(row["issue"])
            raise Refused("three hourly reviews already admitted")
        name = f"a{len(actions)}"
        actions[name] = dict(id=name, issue=row["issue"], stage="delivery-review", head=row["head"], status="running",
                             cause=cause, slot=slot, at=self.t[0])
        self.db.state["stages"].setdefault(f"{row['issue']}/delivery-review", []).append(name)
        self.db.tip += 1
        self.launched.setdefault(row["issue"], []).append(int(self.t[0]))
        return True

    def publish(self, slot, row, action):
        job = self.db.state["jobs"][slot]
        job.setdefault("verdicts", {})[str(row["issue"])] = dict(action=action)
        if all(str(c["issue"]) in job["verdicts"] for c in job["candidates"]):
            job["state"] = "complete"
        self.db.tip += 1
        return True

    def collect(self):
        rows = [qrow(int(k), t["publication"]["pr"], t["publication"]["head"]) for k, t in self.db.state["tasks"].items()
                if not any(a["issue"] == int(k) and a.get("disposition") for a in self.db.state["actions"].values())]
        rt = types.SimpleNamespace(cfg=self.cfg, store=self.db)
        args = types.SimpleNamespace(now=True, on_demand=True, job=JOB, slot=None, since_ms=None)
        with patch.object(job_cli, "schedules", return_value=dict(jobs={JOB: dict(group="train", minutes=[0, 30])})), \
                patch.object(job_cli, "project_binding", return_value=dict(slug="o/r", project={})), \
                patch.object(job_cli, "review_inventory", lambda b, archive=None: dict(scanned=len(rows), items=rows, left=0)), \
                patch.dict(job_cli.collect_now.__kwdefaults__, director_window=lambda c, s: dict(sinceMs=0)):
            return broker_cli._collect_inline(rt, args, T0 + datetime.timedelta(seconds=self.t[0]))

    def prepare_row(self, state, slot, job, row, prepared, key, observe, inventory):
        if self.t[0] < self.green[row["issue"]]:
            self.job.retry[key] = self.t[0] + 60
            waiting = dict(next="await-ci", pr=row["pr"], head=row["head"], checks="c", count=1)
            if waiting != prepared:
                self.job.record(state, slot, job, row["issue"], waiting, prepared)
            return False
        self.job.record(state, slot, job, row["issue"], prep(row["pr"], row["head"]), prepared)
        return True

    def go(self, until=1500):
        """Run the broker's pass loop: a pass that progresses is followed by another a second later, an idle one by the poll's minute."""
        self.peak, next_at = 0, 0.0
        said = lambda *words, **_: self.said.append(f"t+{int(self.t[0])} " + " ".join(map(str, words)))
        with patch("kit.runtime.scheduled_review.time.monotonic", lambda: self.t[0]), patch.object(builtins, "print", said):
            while self.t[0] < until:
                for issue, at in DELIVERED.items():
                    if at <= self.t[0] and str(issue) not in self.db.state["tasks"]:
                        complete(self.db.state, issue, head=("%x" % issue) * 40)
                        self.db.state["tasks"][str(issue)]["publication"]["pr"] = 100 + issue
                for a in self.db.state["actions"].values():
                    if a["status"] == "running" and self.t[0] - a["at"] >= self.review_seconds:
                        a.update(status="settled", disposition="approved", assessment="x")
                if self.t[0] >= next_at:
                    try:
                        progressed = self.job.advance(Mock(), Mock())
                    except Exception as error:
                        progressed = None
                        self.raised.append((int(self.t[0]), error))
                    if not progressed:
                        next_at = self.t[0] + 60
                    else:
                        self.t[0] += 1
                self.peak = max(self.peak, self.unsettled())
                if self.t[0] < next_at:
                    self.t[0] += 5
        return self


class SeatsTests(unittest.TestCase):
    def run_five(self):
        return Run({i: 0 for i in DELIVERED}, 600).go()

    def test_tasks_delivered_while_a_reviewer_runs_get_a_reviewer_within_a_minute_while_a_seat_is_free(self):
        run = self.run_five()
        for issue in (2, 3):
            self.assertLessEqual(run.launched[issue][0] - DELIVERED[issue], 70, (issue, run.launched))

    def test_the_task_that_finds_all_three_seats_taken_waits_for_the_first_reviewer_to_settle_and_no_more_than_three_run(self):
        run = self.run_five()
        first_settles = run.launched[1][0] + 600
        self.assertGreaterEqual(run.launched[4][0], first_settles, run.launched)
        self.assertLessEqual(run.peak, 3)

    def test_no_task_is_ever_given_two_reviewers_on_one_head(self):
        run = self.run_five()
        self.assertTrue(all(len(times) == 1 for times in run.launched.values()), run.launched)
        self.assertEqual(sorted(run.launched), [1, 2, 3, 4, 5])


class RefusalMemoTests(unittest.TestCase):
    """A refused request names a new slot every minute; it is said once for its cause, and again only after the cause cleared."""

    def setUp(self):
        self.db = MemoryStore()
        self.db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
        self.db.state.setdefault("tasks", {})
        self.said, self.asked, self.clock = [], [], Mock(return_value=1000.0)
        for patcher in (patch("builtins.print", lambda *words, **_: self.said.append(" ".join(map(str, words)))),
                        patch("kit.runtime.scheduled_review.time.monotonic", self.clock)):
            patcher.start()
            self.addCleanup(patcher.stop)
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            self.job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), self.db, lambda: True)
        self.job.collect = self.collect
        self.job.prepare_row = Mock(return_value=False)
        self.why = "not started: project Director is stopped"

    def collect(self):
        self.asked.append(1)
        return [dict(job=JOB, slot=f"o/r/{JOB}/2026-12-22T12:{len(self.asked):02d}:00+00:00", started=False, reason=self.why)]

    def passes(self, count):
        for _ in range(count):
            self.job.advance(Mock(), Mock())
            self.clock.return_value += 61

    def lines(self):
        return [line for line in self.said if self.why in line]

    def test_the_same_refusal_naming_a_new_slot_each_minute_is_said_once(self):
        complete(self.db.state, 19)
        self.passes(4)
        self.assertEqual(len(self.asked), 4)
        self.assertEqual(len(self.lines()), 1, self.said)

    def test_a_refusal_that_recurs_after_its_cause_cleared_is_said_again(self):
        complete(self.db.state, 19)
        self.passes(4)
        del self.db.state["tasks"]["19"]
        self.passes(2)
        complete(self.db.state, 20)
        self.passes(3)
        self.assertEqual(len(self.lines()), 2, self.said)


EVIDENCE = dict(next="review-evidence", pr=105, head="a" * 40, evidence="e" * 8, inputs="i" * 8)


class OneTaskFailsTests(RepairBase):
    """One Task's refused launch or failed preparation ends no pass before the request for the Tasks delivered meanwhile."""

    def setUp(self):
        super().setUp()
        self.job.now = lambda: NOW
        complete(self.db.state, 19)

    def test_a_refused_launch_for_one_task_does_not_hold_back_the_request_for_the_task_just_delivered(self):
        open_slot(self.db, NOW - timedelta(minutes=7), issues=(5,), prepared={"5": dict(EVIDENCE)})
        del self.job.continue_prepared
        self.job.launch = Mock(side_effect=OSError("the terminal refused"))
        with self.assertRaises(OSError):
            self.step()
        self.assertEqual(len(self.collected), 1)

    def test_a_failed_preparation_for_one_task_does_not_hold_back_the_request_for_the_task_just_delivered(self):
        open_slot(self.db, NOW - timedelta(minutes=7), issues=(5,))
        self.job.prepare_row = Mock(side_effect=OSError("the checkout is gone"))
        with self.assertRaises(OSError):
            self.step()
        self.assertEqual(len(self.collected), 1)


class SeatFreedTests(unittest.TestCase):
    def test_a_launch_the_three_seats_refused_is_made_within_a_minute_of_a_reviewer_settling(self):
        run = Run({i: 0 for i in DELIVERED}, 600).go()
        settled = run.launched[2][0] + 600     # Task 4 took the seat of Task 1, Task 5 waits for the next to settle
        self.assertLessEqual(run.launched[5][0] - settled, 65, run.launched)
