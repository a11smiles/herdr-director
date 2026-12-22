"""The process never lifts a Governor stop: only the Governor's ruling (or the owner's) ends one. A Task stopped because its
delivery review was run again to its limit stays stopped however the section of measurements reads."""
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime.delivery_review import AGAIN
from kit.runtime.plans import save_bytes
from kit.runtime.scheduled_review import ScheduledReview
from kit.runtime.stop_rulings import STOP
import test_delivery_review_rerun as rerun

HEAD, CAUSE, SLOT = rerun.HEAD, rerun.CAUSE, rerun.SLOT


class NoStopLiftedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="host", worktree="/nowhere", witness=self.tmp.name + "/w")
        self.archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")

    def stalled(self):
        """Registered Task 12, finished at HEAD, whose delivery review ran the installed limit and said Not Ready each time."""
        state, entry = rerun.completed(disposition="revision-required")
        del state["migrationInventory"]
        found = json.dumps(dict(criteria=[dict(number=1, result="passed", evidence="e")],
                                findings=["the QA record says BLOCKED"])).encode()
        for number in (1, 2):
            key = f"again{number}"
            state["actions"][key] = dict(state["actions"]["r5"], id=key, cause=CAUSE + AGAIN + str(number),
                                         assessment=save_bytes(self.archive, found))
            state["stages"]["12/delivery-review"].append(key)
        state["tasks"] = {"12": dict(stage="complete", publication=dict(pr=42, head=HEAD), gateRechecked="again2",
                                     historyBaseline=dict(remaining={"delivery-review": 5}),
                                     completionCheck=dict(next="complete", pr=42, head=HEAD))}
        return state, state["tasks"]["12"]

    def job(self, state):
        job = ScheduledReview(self.cfg, SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: None), lambda: True)
        self.addCleanup(job.close)
        job.launch, job.publish = Mock(return_value=True), Mock(return_value=True)
        return job

    def go(self, job, state):
        slot = state["jobs"][SLOT]
        return job.continue_prepared(state, SLOT, slot, slot["candidates"][0], slot["preparations"]["12"], (SLOT, 12))

    def stopped(self, **extra):
        state, task = self.stalled()
        task.update(stage="owner-decision", ownerDecision=dict(governor=STOP, stage="delivery-review", asked="again2",
                                                               receipt="stop", resume="development", **extra))
        return state, task

    def attempt(self, state):
        job = self.job(state)
        with patch("builtins.print"):
            for _ in range(3):
                self.go(job, state)
        return job

    def test_a_task_stopped_for_three_reviews_that_said_the_same_stays_stopped_and_no_review_is_launched(self):
        state, task = self.stopped()
        job = self.attempt(state)
        job.launch.assert_not_called()
        self.assertEqual((task["stage"], task["ownerDecision"]["governor"]), ("owner-decision", STOP))
        self.assertFalse(any(key.endswith("facts") for key in state["actions"]))

    def test_a_stop_with_a_defect_a_ruled_stop_and_a_noticed_stop_are_untouched(self):
        for name, extra in (("defect", dict(defect=True, reason="held for process repair")),
                            ("examined", dict(defect=True, examined=dict(kit="k"))), ("noticed", dict(noticed=True))):
            with self.subTest(name):
                state, task = self.stopped(**extra)
                task["governorRulings"] = [dict(stage=STOP, case="stop/task/again2/1", choice="hold-for-process-repair")]
                before = json.dumps(task, sort_keys=True)
                job = self.attempt(state)
                job.launch.assert_not_called()
                self.assertEqual(json.dumps(task, sort_keys=True), before)

    def test_a_not_ready_for_a_real_code_defect_with_every_criterion_passed_is_untouched_and_launches_nothing_new(self):
        state, task = self.stopped()
        found = json.dumps(dict(criteria=[dict(number=1, result="passed", evidence="e")],
                                findings=["SQL injection in handler.ts:40; regression in an unrelated suite"])).encode()
        for key in ("again1", "again2"):
            state["actions"][key]["assessment"] = save_bytes(self.archive, found)
        job = self.attempt(state)
        job.launch.assert_not_called()
        self.assertEqual(task["stage"], "owner-decision")
        self.assertIn("ownerDecision", task)
