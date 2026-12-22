"""A Task the Governor resumed after its delivery review is not stopped again by that same review."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime.dispatch import new_state
from kit.runtime.scheduled_review import ScheduledReview
from kit.runtime.stop_rulings import RESUME_TURNS, STOP

HEAD = "a" * 40
SLOT = "o/r/completed-work-review/13"
RULED = 1000


def resumed_task(*, stage="development"):
    """Task 12, whose three delivery reviews of HEAD answered Not Ready, was stopped for the Governor, and was ruled
    resume-with-turns: its stage is development, its completion check still holds the old `complete`."""
    state = new_state("o/r")
    state.update(epoch=1, owner=dict(machine="host", terminal="t1"))
    base = "review/42/" + HEAD + "/inputs"
    for number, cause in enumerate((base, base + "/again/1", base + "/again/2")):
        key = f"r{number}"
        state["actions"][key] = dict(id=key, issue=12, stage="delivery-review", ordinal=number + 1, epoch=1, status="settled",
                                     disposition="revision-required", cause=cause, head=HEAD, assessment="x", settledAt=500 + number,
                                     slot="o/r/completed-work-review/12")
        state["stages"].setdefault("12/delivery-review", []).append(key)
    state["tasks"] = {"12": dict(stage=stage, publication=dict(pr=42, head=HEAD), head=HEAD, historyBaseline=dict(remaining={}),
                                 completionCheck=dict(next="complete", pr=42, head=HEAD, status="Complete"),
                                 gateRechecked="r2", slotWait=RULED,
                                 governorRulings=[dict(stage=STOP, case="stop/task/x/0", at=RULED, choice=RESUME_TURNS)])}
    state["jobs"] = {SLOT: dict(job="completed-work-review", state="reviewing", inventory="i",
                                candidates=[dict(issue=12, pr=42, head=HEAD, claim="free")],
                                preparations={"12": dict(next="review-evidence", evidence="ev", pr=42, head=HEAD, inputs="inputs")})}
    return state


class ReviewRestopTests(unittest.TestCase):
    def job(self, state):
        store = SimpleNamespace(read=lambda: ("tip", state), append=Mock())
        job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), store, lambda: True)
        self.addCleanup(job.close)
        job.launch, job.publish = Mock(return_value=True), Mock(return_value=True)
        return job, store

    def test_a_task_the_governor_resumed_is_not_stopped_again_by_the_reviews_it_was_ruled_on(self):
        state = resumed_task()
        job, store = self.job(state)
        said = []
        with patch("builtins.print", lambda *words, **_: said.append(" ".join(map(str, words)))):
            for _ in range(5):
                job.advance(Mock(), Mock())
        store.append.assert_not_called()
        job.launch.assert_not_called()
        self.assertEqual((state["tasks"]["12"]["stage"], "ownerDecision" in state["tasks"]["12"]), ("development", False))
        self.assertEqual([line for line in said if "Governor" in line], [])

    def test_a_new_review_of_the_resumed_task_that_answers_not_ready_again_still_stops_it_for_the_governor(self):
        state = resumed_task(stage="complete")
        state["tasks"]["12"]["governorRulings"][0]["at"] = 400
        job, store = self.job(state)
        with patch("builtins.print"):
            self.assertTrue(job.advance(Mock(), Mock()))
        self.assertEqual(state["tasks"]["12"]["ownerDecision"]["governor"], STOP)

    def test_a_resumed_task_back_at_complete_with_the_same_evidence_has_its_review_run_again(self):
        state = resumed_task(stage="complete")
        job, store = self.job(state)
        with patch("builtins.print"):
            self.assertTrue(job.advance(Mock(), Mock()))
        job.launch.assert_called_once()
        self.assertTrue(job.launch.call_args.args[3].endswith("/again/3"))
        self.assertNotIn("ownerDecision", state["tasks"]["12"])

    def test_a_ready_verdict_settled_before_the_ruling_is_still_published(self):
        state = resumed_task(stage="complete")
        for key in ("r1", "r2"):
            state["stages"]["12/delivery-review"].remove(key)
            state["actions"].pop(key)
        state["actions"]["r0"].update(disposition="approved")
        state["tasks"]["12"].pop("gateRechecked")
        job, store = self.job(state)
        with patch("builtins.print"):
            self.assertTrue(job.advance(Mock(), Mock()))
        job.publish.assert_called_once()
        self.assertEqual(job.publish.call_args.args[2], "r0")
        job.launch.assert_not_called()

    def test_reviews_after_the_ruling_count_afresh_toward_the_limit_of_runs(self):
        state = resumed_task(stage="complete")
        base = "review/42/" + HEAD + "/inputs"
        state["actions"]["r3"] = dict(state["actions"]["r2"], id="r3", cause=base + "/again/3", settledAt=1100)
        state["stages"]["12/delivery-review"].append("r3")
        state["tasks"]["12"]["gateRechecked"] = "r3"
        job, store = self.job(state)
        with patch("builtins.print"):
            self.assertTrue(job.advance(Mock(), Mock()))
        job.launch.assert_called_once()
        self.assertNotIn("ownerDecision", state["tasks"]["12"])
