"""A development turn that answers a delivery gate correction with a new head answers it: the head is reviewed and
published, and no dispatch the process names is one its admission refuses."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from kit.runtime.dispatch import new_state
from kit.runtime.scope_amendment import settle_gates, unbound_gate
from kit.runtime.stop_rulings import gate_unmatched, held_forward, reopen
from kit.runtime.director_channel import dispatch_error
from kit.runtime.workflow import advance_held, answered_gate, settle_answered_gate
from test_effects import MemoryStore

OLD, NEW, PLAN, DIGEST = "a" * 40, "b" * 40, "p" * 64, "d" * 64


def stale_gate(answered=True, stage="development", published=True):
    """Task #123 as a turn that asked for network facts and delivered a head left it: the delivered head is NEW, and its
    gate correction (found on OLD, answered or not by the turn) is still bound to OLD."""
    state = new_state("org/repo")
    state.update(epoch=1, owner=dict(machine="local"))
    state.setdefault("tasks", {})
    state["actions"]["dev-1"] = dict(id="dev-1", issue=123, stage="development", status="settled", disposition="approved", head=OLD,
                                     plan=PLAN)
    state["actions"]["conformance-1"] = dict(id="conformance-1", issue=123, stage="conformance", status="settled",
                                             disposition="approved", inputHead=OLD, plan=PLAN)
    state["actions"]["dev-2"] = dict(id="dev-2", issue=123, stage="development", status="settled", disposition="approved",
                                     head=NEW, inputHead=OLD, plan=PLAN, networkRetry=True,
                                     gateEvidence=DIGEST if answered else "e" * 64)
    state["stages"].update({"123/development": ["dev-1", "dev-2"], "123/conformance": ["conformance-1"], "123/qa": [],
                            "123/completion": []})
    state["tasks"]["123"] = dict(stage=stage, active=None, artifact="dev-2", approvedPlan=PLAN, criteria=["AC1"], correction=DIGEST,
                                 gateCorrection=dict(head=OLD, digest=DIGEST), gateFindings=[DIGEST], resolved=[], rechecks={},
                                 ownerReopened=[], **(dict(publication=dict(pr=456, head=OLD)) if published else {}))
    return state, state["tasks"]["123"]


class AnsweredGateTests(unittest.TestCase):
    def test_the_head_a_turn_delivered_for_the_gate_answers_it_and_the_stages_it_owes_are_judged_on_that_head(self):
        state, task = stale_gate()
        self.assertEqual(answered_gate(state, task)["id"], "dev-2")
        self.assertEqual(advance_held(state, 123, task), ["development"])
        # the verdict held for the replaced head is not the new head's: conformance is owed, QA and completion follow
        self.assertEqual((task["stage"], task["correction"], "gateCorrection" in task, DIGEST in task["resolved"]),
                         ("conformance", None, False, True))
        self.assertEqual(task["rechecks"], dict(conformance="dev-2", qa="dev-2", completion="dev-2"))
        state["actions"]["conformance-2"] = dict(id="conformance-2", issue=123, stage="conformance", status="settled",
                                                 disposition="approved", inputHead=NEW, plan=PLAN)
        state["stages"]["123/conformance"].append("conformance-2")
        self.assertEqual(advance_held(state, 123, task), ["conformance"])
        self.assertEqual(task["stage"], "qa")

    def test_a_correction_no_turn_answered_stays_bound_and_is_not_settled_by_a_head_it_was_not_given(self):
        state, task = stale_gate(answered=False)
        self.assertIsNone(answered_gate(state, task))
        self.assertEqual(advance_held(state, 123, task), [])
        self.assertFalse(settle_answered_gate(state, task))
        self.assertEqual((task["stage"], task["gateCorrection"]["head"]), ("development", OLD))
        channel = SimpleNamespace(cfg=dict(machine="local", targets={}), enabled=lambda: True, broker=None)
        self.assertIn("belongs to another task head", str(dispatch_error(channel, state, 123, "development")))
        state, task = stale_gate()
        task["gateCorrection"]["head"] = NEW
        self.assertIsNone(answered_gate(state, task))

    def test_the_sweep_answers_the_correction_its_head_answered_and_closes_one_no_head_answers(self):
        store = MemoryStore()
        store.state, _ = stale_gate()
        said = []
        sweep = lambda: settle_gates({}, store, store.read()[1], lambda: True, out=said.append)
        self.assertEqual(unbound_gate(store.state, store.state["tasks"]["123"]), "answer")
        self.assertTrue(sweep())
        live = store.state["tasks"]["123"]
        self.assertEqual((live["stage"], live["correction"], "gateCorrection" in live), ("conformance", None, False))
        self.assertIn("is answered by the head development delivered for it", said[0])
        self.assertFalse(sweep())
        store.state, _ = stale_gate(answered=False)
        self.assertEqual(unbound_gate(store.state, store.state["tasks"]["123"]), "close")
        self.assertTrue(sweep())
        live = store.state["tasks"]["123"]
        self.assertEqual((live["stage"], live["correction"], "gateCorrection" in live, DIGEST in live["resolved"]),
                         ("verify-task-completion", None, False, True))
        self.assertIn("no head answers it", said[1])


class HeldStopTests(unittest.TestCase):
    def stopped(self, answered):
        state, task = stale_gate(answered=answered, stage="owner-decision")
        said = ("the process named dispatching development as the lead's step and refused that dispatch "
                "(delivery gate correction belongs to another task head)")
        task.update(ownerDecision=dict(ask=False, asked="s" * 64, at=1, defect=True, governor="stop", noticed=True, receipt="r" * 64,
                                       resume="development", stage="development", stopped=said + "; no step is left to the team",
                                       reason=said, examined=dict(kit="old", mark="old")))
        return state, task

    def reopened(self, state):
        """What the process says as it examines Task #123's defect hold again (journaled by stop_rulings.reopen)."""
        import contextlib
        import io
        store = MemoryStore()
        store.state = state
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.assertTrue(reopen(store, 1, "123", 5, False))
        return said.getvalue(), store.state

    def test_a_stop_for_a_development_dispatch_refused_for_the_gate_head_moves_on_without_a_governor_turn(self):
        state, task = self.stopped(True)
        self.assertTrue(held_forward(state, 123, "development"))
        self.assertFalse(gate_unmatched(state, 123))
        said, state = self.reopened(state)
        self.assertIn("answers the delivery gate correction it was given", said)
        self.assertIn("no Governor turn is spent", said)
        task = state["tasks"]["123"]
        self.assertEqual((task["stage"], "ownerDecision" in task, task["correction"], "gateCorrection" in task),
                         ("conformance", False, None, False))
        channel = SimpleNamespace(cfg=dict(machine="local", targets={}), enabled=lambda: True, broker=None)
        self.assertIsNone(dispatch_error(channel, state, 123, "conformance"))
        state, task = self.stopped(False)
        self.assertFalse(held_forward(state, 123, "development"))
        self.assertTrue(gate_unmatched(state, 123))
        said, state = self.reopened(state)
        self.assertIn("belongs to a head that no turn answered", said)
        task = state["tasks"]["123"]
        self.assertEqual((task["stage"], task["correction"], "gateCorrection" in task), ("verify-task-completion", None, False))


class NetworkRetrySettlementTests(unittest.TestCase):
    def test_a_retry_that_delivered_a_head_for_the_gate_correction_settles_it_instead_of_leaving_it_bound_to_the_old_head(self):
        from kit.runtime import broker as broker_module
        state, task = stale_gate()
        task.update(active="dev-2", artifact="dev-2")
        state["actions"]["dev-2"].update(status="acknowledged", disposition=None)
        request = dict(issue=123, epoch=1, target="approved")
        settle = lambda state, key, epoch, target: state["actions"][key].update(status="settled", disposition=target)
        with patch.object(broker_module, "settle", side_effect=settle):
            broker_module.Broker._settle_action(Mock(), state, state["actions"]["dev-2"], request, Mock(handoff=False, assessing=False))
        self.assertEqual((task["active"], task["stage"], task["correction"], "gateCorrection" in task), (None, "conformance", None, False))
