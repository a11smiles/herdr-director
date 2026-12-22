"""A ruled Task converges: the unchanged head it hands in is verified, reaches Complete and is owed a new delivery review."""
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import task_publication as tp
from kit.runtime.broker import Broker
from kit.runtime.delivery_review import rerun_owed
from kit.runtime.dispatch import acknowledge
from kit.runtime.governor import Refused
from kit.runtime.review_on_demand import owed_reviews
from kit.runtime.stop_rulings import RESUME_TURNS
from kit.runtime.workflow import authorize_stage, finish_stage
from test_plan_operation_remeasure import turn, with_history
from test_plan_operation_return import HEAD, ISSUE, PR, stop, world
from test_stop_rulings import ruled


def stopped_world(test, *, ruling=True):
    """Task #7 at Complete with a Not Ready delivery review of HEAD, stopped for the Governor, who then rules."""
    cfg, store = world(test)
    with_history(cfg, store)
    _, state = store.read()
    state["actions"]["lead"]["reviewVerdict"] = dict(action="rev-1", status="Not Ready", pr=PR, head=HEAD)
    state["tasks"][str(ISSUE)]["started"]["head"] = "c" * 40
    state["deliveryReviewStops"] = {str(ISSUE): dict(issue=ISSUE, stage="delivery-review", next="reconcile-final-review", evidence="e",
                                                     last="rev-1", pr=PR, head=HEAD)}
    store.append(store.read()[0], state)
    stop(cfg, store)
    if ruling:
        ruled(cfg, store, RESUME_TURNS, closure="Operation O2's command is replaced.")
    return cfg, store


def developer_turn(store, cfg):
    """The developer's correction turn, handing in the head it was sent."""
    _, state = store.read()
    dev = authorize_stage(state, ISSUE, "development", 1)
    dev["inputHead"] = HEAD
    acknowledge(state, dev["id"], 1, "t-dev")
    return state, dev


def hand_in(cfg, state, dev):
    broker = Mock(verify_head=Mock(), premise_config=cfg)
    Broker._verify_developer_head(broker, state, dev, dict(head=HEAD))
    return broker


class ConvergenceTests(unittest.TestCase):
    def test_a_ruled_unchanged_head_reaches_complete_and_a_new_delivery_review_is_owed_with_the_stop_lifted(self):
        cfg, store = stopped_world(self)
        state, dev = developer_turn(store, cfg)
        hand_in(cfg, state, dev).verify_head.assert_called_once()
        dev["head"] = HEAD
        finish_stage(state, ISSUE, dev["id"], 1, "approved")
        for stage in ("conformance", "qa", "completion"):
            handed = turn(state, stage)
        task = state["tasks"][str(ISSUE)]
        handed.update(inputHead=HEAD)
        task.update(prReceipt=handed["id"])
        store.append(store.read()[0], state)
        patches = [patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                   patch.object(tp, "link_task"), patch.object(tp, "check_iteration")]
        for each in patches:
            each.start()
            self.addCleanup(each.stop)
        store.state["project"] = "o/r"
        job = tp.TaskPublication(dict(cfg, worktree=cfg["witness"]), store, lambda: True)
        self.addCleanup(job.close)
        for _ in range(3):
            job.advance(publish=Mock(return_value=dict(pr=PR, head=HEAD, merged=False)), materialize=Mock(),
                        complete=Mock(return_value=dict(next="complete", head=HEAD)))
        _, state = store.read()
        self.assertEqual(state["tasks"][str(ISSUE)]["stage"], "complete")
        self.assertTrue(rerun_owed(state, ISSUE, state["actions"]["rev-1"], "slot-2"), "a new delivery review of the same head is owed")
        self.assertIn(str(ISSUE), owed_reviews(state), "the on-demand list names it")
        self.assertNotIn(str(ISSUE), state.get("deliveryReviewStops", {}), "the stop on the ruled review does not block the launch")

    def test_a_ruling_that_is_not_tied_to_the_correction_leaves_the_refusal_and_the_task_to_the_ordinary_stop(self):
        cfg, store = stopped_world(self)
        state, dev = developer_turn(store, cfg)
        state["tasks"][str(ISSUE)]["governorBinding"]["receipt"] = "other"
        with self.assertRaisesRegex(Refused, "requires a new commit.*answers.json"):
            hand_in(cfg, state, dev)

    def test_a_binding_with_no_ruling_of_the_task_behind_it_is_no_ruling(self):
        cfg, store = stopped_world(self)
        state, dev = developer_turn(store, cfg)
        state["tasks"][str(ISSUE)]["governorRulings"] = []
        with self.assertRaisesRegex(Refused, "requires a new commit.*answers.json"):
            hand_in(cfg, state, dev)

    def test_every_stop_and_resume_counts_toward_the_spend_brake_that_ends_a_task_the_ruling_did_not_move(self):
        from kit.runtime import spend_brake
        cfg, store = stopped_world(self)
        _, state = store.read()
        self.assertEqual(spend_brake.spent(state, str(ISSUE))["rulings"], 1)
        self.assertLess(spend_brake.spent(state, str(ISSUE))["rulings"], spend_brake.RULINGS)


class RefusalStopResumeTests(unittest.TestCase):
    def test_a_third_refusal_stopped_by_the_process_and_resumed_is_accepted_at_the_next_turn_without_new_refusals(self):
        from pathlib import Path
        from kit.runtime import refused_handoff
        from kit.runtime.plans import save_bytes
        from test_refused_handoff import Journal, write
        from test_ruled_head import GENERIC
        cfg, store = world(self)
        with_history(cfg, store)
        _, state = store.read()
        state["actions"]["lead"]["reviewVerdict"] = dict(action="rev-1", status="Not Ready", pr=PR, head=HEAD)
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"), json.dumps(
            dict(gate="delivery-review", pr=PR, head=HEAD, criteria=["AC1"], findings=["F"], checks=[], threads=[])).encode())
        task = state["tasks"][str(ISSUE)]
        task.update(stage="development", correction=digest, gateCorrection=dict(head=HEAD, digest=digest))
        dev = authorize_stage(state, ISSUE, "development", 1)
        dev.update(inputHead=HEAD, receiptRefusal=dict(reason=GENERIC, count=3), terminal="t9")
        acknowledge(state, dev["id"], 1, "t9")
        state.update(owner=dict(machine="m", terminal="t0"))
        store.append(store.read()[0], state)
        done = refused_handoff.sweep(dict(cfg, worktree="/w"), Journal(store.state), store.state, lambda: True, write=write, clock=lambda: 10,
                                     observe=lambda *a: None, close=lambda *a: None, out=lambda text: None)
        self.assertTrue(done)
        ruled(cfg, store, RESUME_TURNS, closure="Operation O2's command is replaced.")
        state = store.state
        again = authorize_stage(state, ISSUE, "development", 1)
        again["inputHead"] = HEAD
        acknowledge(state, again["id"], 1, "t-dev")
        self.assertEqual(again["gateEvidence"], digest)
        hand_in(cfg, state, again)


if __name__ == "__main__":
    unittest.main()
