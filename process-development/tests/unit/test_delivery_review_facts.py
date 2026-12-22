"""A finished Task the process kept re-running the review of, on a record that was stale when written, gets exactly one more
delivery review, now shown what the process measured at that head; no other Task, and no later verdict, is touched."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime.dispatch import BudgetExhausted
from kit.runtime.delivery_review import AGAIN, RERUNS, admit_review
from kit.runtime.plans import save_bytes
from kit.runtime.scheduled_review import ScheduledReview
from kit.runtime.stop_rulings import STOP
import test_delivery_review_rerun as rerun

HEAD, CAUSE, SLOT = rerun.HEAD, rerun.CAUSE, rerun.SLOT
FACTS = AGAIN + "facts"


class FactsReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="host", worktree="/nowhere", witness=self.tmp.name + "/w")
        self.archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")

    def stalled(self, criteria=("passed",), disposition="revision-required", verdict=True, ready=False):
        """Registered Task 12, finished at HEAD, whose delivery review ran the installed limit and said Not Ready each time."""
        state, entry = rerun.completed(disposition=disposition)
        del state["migrationInventory"]
        found = json.dumps(dict(criteria=[dict(number=n + 1, result=r, evidence="e") for n, r in enumerate(criteria)],
                                findings=["the QA record says BLOCKED"])).encode()
        for number in (1, 2):
            key = f"again{number}"
            state["actions"][key] = dict(state["actions"]["r5"], id=key, cause=CAUSE + AGAIN + str(number),
                                         assessment=save_bytes(self.archive, found) if verdict else None)
            state["stages"]["12/delivery-review"].append(key)
        last = state["actions"]["again2"]
        last.update(disposition="approved" if ready else disposition)
        if not verdict:
            last.pop("assessment")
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

    def test_the_stalled_task_gets_one_fresh_review_and_only_one_and_the_installed_limit_stands_after_it(self):
        state, task = self.stalled()
        job, said = self.job(state), []
        with patch("builtins.print", lambda *words, **_: said.append(" ".join(map(str, words)))):
            self.assertTrue(self.go(job, state))
            job.launch.assert_called_once()
            self.assertEqual(job.launch.call_args.args[3], CAUSE + AGAIN + "facts")
            self.assertIn("shown what the process measured", " ".join(said))
            # the review is recorded as an admitted turn: the process runs no second one for this head
            state["actions"]["facts"] = dict(state["actions"]["again2"], id="facts", cause=CAUSE + FACTS, status="acknowledged")
            state["stages"]["12/delivery-review"].append("facts")
            job.launch.reset_mock()
            self.assertFalse(self.go(job, state))
            # it says Not Ready again, the gates are measured again: the installed rule stops it for the Governor, as before
            state["actions"]["facts"].update(status="settled", disposition="revision-required", assessment="x")
            task["gateRechecked"] = "facts"
            self.assertTrue(self.go(job, state))
        job.launch.assert_not_called()
        self.assertEqual((task["ownerDecision"]["governor"], len(state["stages"]["12/delivery-review"])), (STOP, 5 + 3))
        self.assertGreater(len(state["stages"]["12/delivery-review"]) - 5, RERUNS)

    def test_a_task_already_stopped_for_three_reviews_that_said_the_same_is_released_for_that_one_review_and_it_is_said(self):
        state, task = self.stalled()
        job, said = self.job(state), []
        with patch("builtins.print", lambda *words, **_: said.append(" ".join(map(str, words)))):
            task.update(stage="owner-decision", ownerDecision=dict(governor=STOP, stage="delivery-review", asked="again2",
                                                                  receipt="stop", resume="development"))
            self.assertTrue(self.go(job, state))
            job.launch.assert_not_called()
            self.assertEqual(task["stage"], "complete")
            self.assertNotIn("ownerDecision", task)
            self.assertIn("released", " ".join(said))
            self.assertTrue(self.go(job, state))
        self.assertEqual(job.launch.call_args.args[3], CAUSE + AGAIN + "facts")
        # a stop for another review, or one the Governor has ruled on, is not released
        other, task = self.stalled()
        task.update(stage="owner-decision", ownerDecision=dict(governor=STOP, stage="delivery-review", asked="elsewhere"))
        self.assertFalse(self.go(self.job(other), other))
        self.assertEqual(task["stage"], "owner-decision")

    def test_a_ready_task_one_without_a_verdict_and_one_with_a_failed_criterion_get_no_such_review(self):
        for name, kwargs in (("ready", dict(ready=True)), ("no verdict", dict(verdict=False, disposition="interrupted")),
                             ("failed criterion", dict(criteria=("passed", "failed")))):
            with self.subTest(name):
                state, task = self.stalled(**kwargs)
                job = self.job(state)
                with patch("builtins.print"):
                    self.go(job, state)
                job.launch.assert_not_called()
                self.assertNotIn("facts", " ".join(state["actions"]))


class FactsAdmissionTests(unittest.TestCase):
    def test_the_one_review_is_admitted_past_an_exhausted_stage_without_spending_the_installed_reruns(self):
        state, entry = rerun.completed()
        admit = lambda held, cause: admit_review(held, 12, "delivery-review", cause, 1, slot=SLOT, evidence="ev")
        with self.assertRaises(BudgetExhausted):
            admit(copy.deepcopy(state), CAUSE + AGAIN + "1")
        again = admit(state, CAUSE + FACTS)
        self.assertEqual((again["ordinal"], again["status"], entry.get("reviewExtensions", [])), (6, "reserved", []))
        self.assertIs(admit(state, CAUSE + FACTS), again)
        self.assertEqual(entry["ownerTurns"], {"delivery-review": 1})
