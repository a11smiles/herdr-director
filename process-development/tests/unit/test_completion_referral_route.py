"""Task #361's shape: a development turn started on the merge the process made of the default branch delivers a head for a
delivery gate finding, the Task is sent to the completion of a head no review judged, and each completion turn refers it.
The head's own reviews come first, and a referred head is not sent to completion again."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import unittest
from contextlib import redirect_stderr

from kit.runtime.dispatch import new_state
from kit.runtime.scope_amendment import referred_target, reroute_referred, settle_gates
from kit.runtime.workflow import gate_heads, referred_route, route_referred
from test_effects import MemoryStore

F7, MERGE, AF, PLAN, DIGEST = "f" * 40, "c" * 40, "a" * 40, "p" * 64, "d" * 64


def turn(name, stage, disposition, input_head=None, **more):
    return dict(id=name, issue=361, stage=stage, status="settled", disposition=disposition, inputHead=input_head, plan=PLAN, **more)


def live(parked=True, conformance=False, qa=False, referred_on=AF):
    """Task #361 as the record shows it: head AF delivered by dev-8 (started on MERGE, the merge of F7 with main), conformance
    and QA approved F7 only, three completion turns referred."""
    state = new_state("org/repo")
    state.update(epoch=1, owner=dict(machine="local"))
    actions = [turn("dev-1", "development", "approved", head=F7), turn("conf-1", "conformance", "approved", F7),
               turn("qa-1", "qa", "approved", F7), turn("comp-1", "completion", "approved", F7),
               turn("dev-8", "development", "approved", MERGE, head=AF, networkRetry=True, gateEvidence=DIGEST),
               *[turn(f"comp-{n}", "completion", "referred-to-owner", referred_on) for n in (2, 3, 4)]]
    if conformance:
        actions.append(turn("conf-2", "conformance", "approved", AF))
    if qa:
        actions.append(turn("qa-2", "qa", "approved", AF))
    state["actions"] = {row["id"]: row for row in actions}
    for stage, prefix in (("development", "dev-"), ("conformance", "conf-"), ("qa", "qa-"), ("completion", "comp-")):
        state["stages"][f"361/{stage}"] = [row["id"] for row in actions if row["id"].startswith(prefix)]
    task = dict(stage="owner-decision" if parked else "completion", active=None, artifact="dev-8", approvedPlan=PLAN,
                criteria=["AC1"], correction=None, gateCorrection=dict(head=F7, digest=DIGEST), resolved=[], rechecks={},
                ownerReopened=[], publication=dict(pr=707, head=F7), baseRefreshed=dict(head=F7, merge=MERGE, base="m" * 40))
    if parked:
        task["ownerDecision"] = dict(ask=False, asked="s" * 64, at=1, governor="stop", noticed=True, receipt="comp-4",
                                     resume="completion", stage="completion",
                                     stopped="the completion worker referred it without delivering a change")
    state["tasks"] = {"361": task}
    return state, task


def sweep(state):
    store = MemoryStore()
    store.state = state
    said = io.StringIO()
    with redirect_stderr(said):
        return reroute_referred(store, store.read()[1], lambda: True), store.state["tasks"]["361"], said.getvalue()


class GateAnsweredAcrossTheBaseMergeTests(unittest.TestCase):
    def test_the_heads_a_gate_turn_may_start_on_are_the_found_head_and_the_merge_made_of_it(self):
        _, task = live()
        self.assertEqual(gate_heads(task, task["gateCorrection"]), {F7, MERGE})

    def test_a_merge_made_of_another_head_or_none_adds_no_head(self):
        _, task = live()
        task["baseRefreshed"] = dict(head="9" * 40, merge=MERGE)
        self.assertEqual(gate_heads(task, task["gateCorrection"]), {F7})
        del task["baseRefreshed"]
        self.assertEqual(gate_heads(task, task["gateCorrection"]), {F7})


class ReferredRouteTests(unittest.TestCase):
    def test_the_head_no_review_judged_goes_to_its_review_not_back_to_completion(self):
        state, task = live()
        self.assertEqual(referred_route(state, 361, task), "conformance")
        state, task = live(conformance=True)
        self.assertEqual(referred_route(state, 361, task), "qa")

    def test_a_head_both_reviews_approved_goes_to_the_process_measure_once_published(self):
        state, task = live(conformance=True, qa=True)
        self.assertEqual(referred_route(state, 361, task), "verify-task-completion")
        del task["publication"]
        self.assertIsNone(referred_route(state, 361, task))

    def test_a_referral_of_another_head_or_none_changes_no_route(self):
        state, task = live(referred_on=F7)
        self.assertIsNone(referred_route(state, 361, task))
        state, task = live()
        state["actions"]["comp-4"]["disposition"] = "approved"
        self.assertIsNone(referred_route(state, 361, task))

    def test_the_registered_stage_and_the_rechecks_the_head_owes_are_recorded_together(self):
        state, task = live(parked=False)
        self.assertEqual(route_referred(state, 361, task), "conformance")
        self.assertEqual((task["stage"], task["rechecks"]), ("conformance", dict(conformance="dev-8", qa="dev-8", completion="dev-8")))


class ReroutedSweepTests(unittest.TestCase):
    def test_a_parked_referral_is_resumed_at_the_review_without_a_ruling_and_the_hold_ends(self):
        state, task = live()
        self.assertEqual(referred_target(state, "361", task), "conformance")
        changed, task, said = sweep(state)
        self.assertTrue(changed)
        self.assertEqual((task["stage"], "ownerDecision" in task, task["rechecks"]),
                         ("conformance", False, dict(conformance="dev-8", qa="dev-8", completion="dev-8")))
        self.assertIn("goes to conformance", said)

    def test_a_task_registered_at_completion_moves_only_to_a_review_and_a_judged_head_stays(self):
        state, task = live(parked=False)
        changed, task, _ = sweep(state)
        self.assertEqual((changed, task["stage"]), (True, "conformance"))
        state, task = live(parked=False, conformance=True, qa=True)
        changed, task, _ = sweep(state)
        self.assertEqual((changed, task["stage"]), (False, "completion"))


class GateSweepAfterTheBaseMergeTests(unittest.TestCase):
    def test_the_head_delivered_on_the_merge_answers_the_gate_and_is_not_left_to_the_published_head(self):
        store = MemoryStore()
        store.state, task = live(parked=False)
        task["stage"] = "development"
        said = []
        self.assertTrue(settle_gates({}, store, store.read()[1], lambda: True, out=said.append))
        task = store.state["tasks"]["361"]
        self.assertEqual((task["stage"], "gateCorrection" in task, task["rechecks"]),
                         ("conformance", False, dict(conformance="dev-8", qa="dev-8", completion="dev-8")))
        self.assertIn("is answered by the head development delivered for it", said[0])
