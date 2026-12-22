"""A ruled Task converges: the unchanged head it hands in is verified, reaches Complete and is owed a new delivery review, through the
real entries; a ruling that is not tied to the correction ends at the spend brake's existing stop."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import refused_handoff, spend_brake, task_publication as tp
from kit.runtime.broker import Broker
from kit.runtime.delivery_review import AGAIN, review_cause, review_runs, review_step
from kit.runtime.dispatch import acknowledge
from kit.runtime.governor import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.review_on_demand import owed_reviews
from kit.runtime.scheduled_review import ScheduledReview
from kit.runtime.stop_rulings import RESUME_TURNS
from kit.runtime.workflow import authorize_stage, finish_stage
from test_plan_operation_remeasure import turn, with_history
from test_plan_operation_return import HEAD, ISSUE, PR, stop, world
from test_refused_handoff import Journal, write
from test_ruled_head_rule import GENERIC
from test_stop_rulings import ruled

SLOT = "o/r/completed-work-review/2026-12-22T14:00:00+00:00"


def stopped_world(test, *, ruling=True):
    """Task #7 at Complete with a Not Ready delivery review of HEAD, stopped for the Governor, who then rules."""
    cfg, store = world(test)
    with_history(cfg, store)
    _, state = store.read()
    state["actions"]["lead"]["reviewVerdict"] = dict(action="rev-1", status="Not Ready", pr=PR, head=HEAD)
    state["actions"]["rev-1"]["cause"] = review_cause(dict(pr=PR, head=HEAD))
    state["tasks"][str(ISSUE)]["started"]["head"] = "c" * 40
    state["deliveryReviewStops"] = {str(ISSUE): dict(issue=ISSUE, stage="delivery-review", next="reconcile-final-review", evidence="e",
                                                     last="rev-1", pr=PR, head=HEAD)}
    store.append(store.read()[0], state)
    stop(cfg, store)
    if ruling:
        ruled(cfg, store, RESUME_TURNS, closure="Operation O2's command is replaced.")
    return cfg, store


def developer_turn(state):
    """The developer's correction turn, handing in the head it was sent."""
    dev = authorize_stage(state, ISSUE, "development", 1)
    dev["inputHead"] = HEAD
    acknowledge(state, dev["id"], 1, "t-dev")
    return dev


def hand_in(cfg, state, dev):
    broker = Mock(verify_head=Mock(), premise_config=cfg)
    Broker._verify_developer_head(broker, state, dev, dict(head=HEAD))
    return broker


def first_review_decision(state, runs):
    """The delivery review's next decision for the Task at the review slot."""
    return review_step(state, ISSUE, runs, SLOT)


def continue_review(job, state, row, prepared):
    """The scheduled review carries on a prepared review at the review slot."""
    return job.continue_prepared(state, SLOT, dict(), row, prepared, (SLOT, ISSUE))


def walk_to_complete(test, cfg, store, dev):
    """The unchanged head is settled, conformance, QA and completion are measured again and the publication passes carry it to Complete."""
    _, state = store.read()
    dev["head"] = HEAD
    finish_stage(state, ISSUE, dev["id"], 1, "approved")
    for stage in ("conformance", "qa", "completion"):
        handed = turn(state, stage)
    handed.update(inputHead=HEAD)
    state["tasks"][str(ISSUE)].update(prReceipt=handed["id"])
    store.append(store.read()[0], state)
    for each in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                 patch.object(tp, "link_task"), patch.object(tp, "check_iteration")):
        each.start()
        test.addCleanup(each.stop)
    store.state["project"] = "o/r"
    job = tp.TaskPublication(dict(cfg, worktree=cfg["witness"]), store, lambda: True)
    test.addCleanup(job.close)
    for _ in range(3):
        job.advance(publish=Mock(return_value=dict(pr=PR, head=HEAD, merged=False)), materialize=Mock(),
                    complete=Mock(return_value=dict(next="complete", head=HEAD)))
    return store.read()[1]


class ConvergenceTests(unittest.TestCase):
    def test_a_ruled_unchanged_head_reaches_complete_and_every_review_decision_owes_it_a_new_review_with_the_stop_lifted(self):
        cfg, store = stopped_world(self)
        _, state = store.read()
        dev = developer_turn(state)
        hand_in(cfg, state, dev).verify_head.assert_called_once()
        store.append(store.read()[0], state)
        state = walk_to_complete(self, cfg, store, dev)
        self.assertEqual(state["tasks"][str(ISSUE)]["stage"], "complete")
        self.assertNotIn(str(ISSUE), state.get("deliveryReviewStops", {}), "the stop on the ruled review does not block the launch")
        prepared, row = dict(next="review-evidence", pr=PR, head=HEAD), dict(issue=ISSUE, pr=PR, head=HEAD)
        runs = review_runs(state, ISSUE, review_cause(prepared))
        self.assertEqual(first_review_decision(state, runs)[0], "again")
        self.assertIn(str(ISSUE), owed_reviews(state), "the on-demand list names it")
        job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"),
                              SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: None), lambda: True)
        self.addCleanup(job.close)
        job.launch = Mock(return_value=True)
        with patch("builtins.print"):
            self.assertTrue(continue_review(job, state, row, prepared))
        job.launch.assert_called_once_with(SLOT, row, prepared, review_cause(prepared) + AGAIN + "1")

    def test_a_ruling_that_is_not_tied_to_the_correction_leaves_the_refusal(self):
        cfg, store = stopped_world(self)
        _, state = store.read()
        dev = developer_turn(state)
        state["tasks"][str(ISSUE)]["governorBinding"]["receipt"] = "other"
        with self.assertRaisesRegex(Refused, "requires a new commit.*answers.json"):
            hand_in(cfg, state, dev)


class RefusalStopResumeTests(unittest.TestCase):
    def correction(self, cfg, store):
        """Task #7 in development on a correction that names nothing to change (an empty readable packet)."""
        with_history(cfg, store)
        _, state = store.read()
        state["actions"]["lead"]["reviewVerdict"] = dict(action="rev-1", status="Not Ready", pr=PR, head=HEAD)
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"), json.dumps(
            dict(gate="delivery-review", pr=PR, head=HEAD, criteria=["AC1"], findings=["F"], checks=[], threads=[])).encode())
        state["tasks"][str(ISSUE)].update(stage="development", correction=digest, gateCorrection=dict(head=HEAD, digest=digest))
        state.update(owner=dict(machine="m", terminal="t0"))
        store.append(store.read()[0], state)
        return digest

    def refused_stop(self, cfg, store, now):
        """The next turn is handed in unchanged and refused three times; the process stops the Task, and the Governor resumes it."""
        state = store.state
        dev = developer_turn(state)
        dev.update(receiptRefusal=dict(reason=GENERIC, count=3), terminal="t9")
        done = refused_handoff.sweep(dict(cfg, worktree="/w"), Journal(state), state, lambda: True, write=write, clock=lambda: now,
                                     observe=lambda *a: None, close=lambda *a: None, out=lambda text: None)
        self.assertTrue(done)
        ruled(cfg, store, RESUME_TURNS, closure="Operation O2's command is replaced.", now=now + 1)
        return dev

    def test_a_third_refusal_stopped_by_the_process_and_resumed_is_accepted_at_the_next_turn(self):
        cfg, store = world(self)
        digest = self.correction(cfg, store)
        self.refused_stop(cfg, store, 10)
        again = developer_turn(store.state)
        self.assertEqual(again["gateEvidence"], digest)
        hand_in(cfg, store.state, again)

    def test_a_ruling_not_tied_to_the_correction_stops_again_and_the_next_ruling_converges(self):
        cfg, store = world(self)
        digest = self.correction(cfg, store)
        self.refused_stop(cfg, store, 10)
        store.state["tasks"][str(ISSUE)]["governorBinding"]["receipt"] = "other"
        with self.assertRaisesRegex(Refused, "requires a new commit"):
            hand_in(cfg, store.state, developer_turn(store.state))
        store.state["tasks"][str(ISSUE)]["active"] = None
        self.refused_stop(cfg, store, 30)
        again = developer_turn(store.state)
        self.assertEqual(again["gateEvidence"], digest)
        hand_in(cfg, store.state, again)

    def test_rulings_that_never_tie_end_at_the_spend_brake_that_takes_no_further_turn(self):
        cfg, store = world(self)
        self.correction(cfg, store)
        key = str(ISSUE)
        rounds = 0
        while not spend_brake.cause(store.state, key) and rounds < spend_brake.RULINGS + 2:
            self.refused_stop(cfg, store, 10 + rounds * 10)
            store.state["tasks"][key]["governorBinding"]["receipt"] = "other"
            store.state["tasks"][key]["active"] = None
            rounds += 1
        self.assertEqual(rounds, spend_brake.RULINGS)
        self.assertIn("Governor rulings since its last approved turn", spend_brake.cause(store.state, key))


if __name__ == "__main__":
    unittest.main()
