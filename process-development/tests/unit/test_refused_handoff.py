import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import issue_team, refused_handoff
from kit.runtime import broker as broker_module
from kit.runtime.dispatch import Refused, outage_turns
from kit.runtime.reviews import open_rejections
from kit.runtime.stop_rulings import STOP
from kit.runtime.worker_receipts import record_refusal

REVISED = refused_handoff.REVISED


def amended(reason=REVISED, stage="plan", **review):
    """Task #432: its first plan was rejected, its second approved, and a scope amendment sent it back to plan."""
    rows = {
        "r1": dict(id="r1", issue=432, stage="plan", ordinal=1, status="settled", disposition="revision-required",
                   finding="f1", plan="p1", epoch=3),
        "r2": dict(id="r2", issue=432, stage="plan", ordinal=2, status="settled", disposition="approved", plan="p2",
                   epoch=3, priorPlanReviews=["r1"]),
        "r3": dict(dict(id="r3", issue=432, stage=stage, ordinal=3, status="acknowledged", plan="p3", epoch=3,
                        terminal="t9", priorPlanReviews=["r1"], receiptRefusal=dict(reason=reason, count=3)), **review),
        "lead": dict(id="lead", issue=432, stage="issue-team", status="acknowledged", epoch=3, terminal="t1"),
    }
    return dict(project="o/r", epoch=3, owner=dict(machine="m", terminal="t0"), actions=rows, issueTeams={"432": "lead"},
                stages={"432/plan": ["r1", "r2", "r3"]}, reviewAssignments={"r3": {}},
                tasks={"432": dict(stage="plan", active="r3", candidatePlan="p3")})


class Journal:
    def __init__(self, state):
        self.state = state

    def read(self):
        return "tip", self.state


def write(store, snapshot, enabled, key, task, change):
    change(store.state, store.state["tasks"][key])
    return True


def sweep(state, now=10_000, info=None, said=None, closed=None):
    return refused_handoff.sweep(dict(worktree="/w"), Journal(state), state, lambda: True, write=write, clock=lambda: now,
                                 observe=lambda *a: info, close=lambda cfg, snap, row: (closed if closed is not None else []).append(row["id"]),
                                 out=(said if said is not None else []).append)


def told(state, count, at):
    step = issue_team.refused_receipt_step(state["actions"]["r3"])
    state["actions"]["lead"]["idleReminders"] = dict(step=hashlib.sha256(step.encode()).hexdigest()[:16], count=count, at=at)


class OpenFindingsTests(unittest.TestCase):
    def test_a_finding_an_approval_answered_is_not_owed_again_and_an_unanswered_one_is(self):
        state = amended()
        self.assertEqual(open_rejections(state, 432, "plan", current="r3"), [])
        state["actions"]["r2"].update(disposition="revision-required", finding="f2")
        self.assertEqual(open_rejections(state, 432, "plan", current="r3"), ["r1", "r2"])

    def test_a_turn_without_a_verdict_hides_no_finding(self):
        state = amended()
        state["actions"]["r2"].update(disposition="interrupted")
        self.assertEqual(open_rejections(state, 432, "plan", current="r3"), ["r1"])


class MistakenRefusalTests(unittest.TestCase):
    def test_a_refusal_for_resolutions_already_recorded_ends_the_turn_uncounted_and_keeps_the_team(self):
        state, said, closed = amended(), [], []
        self.assertTrue(sweep(state, said=said, closed=closed))
        review, task = state["actions"]["r3"], state["tasks"]["432"]
        self.assertEqual((review["status"], review["disposition"], task["stage"], task["active"]),
                         ("settled", "interrupted", "plan", None))
        self.assertEqual((outage_turns(state, 432, "plan"), state["actions"]["lead"]["status"], closed), (1, "acknowledged", ["r3"]))
        self.assertIn("dispatches the plan review again", said[0])
        self.assertNotIn("receiptRefusal", review)

    def test_a_revised_plan_that_still_owes_resolutions_is_not_withdrawn(self):
        state = amended()
        state["actions"]["r2"].update(disposition="revision-required", finding="f2")
        self.assertFalse(refused_handoff.mistaken(state, state["actions"]["r3"]))
        expired = amended("expired request")
        self.assertTrue(refused_handoff.mistaken(expired, expired["actions"]["r3"]))
        expired["actions"]["r3"].pop("priorPlanReviews")
        self.assertFalse(refused_handoff.mistaken(expired, expired["actions"]["r3"]))
        inherited = amended(inheritedPlanReferences=["x/1"])
        self.assertFalse(refused_handoff.mistaken(inherited, inherited["actions"]["r3"]))
        self.assertFalse(sweep(inherited))


class RefusalRecordTests(unittest.TestCase):
    def test_an_expired_request_does_not_replace_what_the_handoff_was_refused_for(self):
        action = dict(stage="plan", receiptRefusal=dict(reason=REVISED, count=3))
        record_refusal(action, "expired request", 3, lambda: None)
        self.assertEqual(action["receiptRefusal"], dict(reason=REVISED, count=3, also="expired request"))
        first = dict(stage="qa")
        record_refusal(first, "expired request", 3, lambda: None)
        self.assertEqual(first["receiptRefusal"], dict(reason="expired request", count=3))


class StopCaseTests(unittest.TestCase):
    def test_a_refusal_its_team_cannot_correct_stops_for_the_governor_and_frees_the_seat(self):
        state, said, closed = amended("QA evidence lacks the assigned case", stage="qa"), [], []
        state["stages"] = {"432/qa": ["r3"]}
        state["tasks"]["432"]["stage"] = "qa"
        told(state, 2, 9_000)
        self.assertTrue(sweep(state, said=said, closed=closed))
        task, own = state["tasks"]["432"], state["tasks"]["432"]["ownerDecision"]
        self.assertEqual((task["stage"], own["governor"], own["stage"], own["resume"], own["asked"], own["ask"]),
                         ("owner-decision", STOP, "qa", "qa", "r3", False))
        self.assertIn("QA evidence lacks the assigned case", own["stopped"])
        self.assertEqual((state["actions"]["lead"]["disposition"], state["actions"]["r3"]["disposition"], closed),
                         ("owner-decision", "interrupted", ["r3"]))
        self.assertEqual((outage_turns(state, 432, "qa"), state["reviewAssignments"]), (1, {}))
        self.assertIn("stopped for a Governor ruling", said[0])

    def test_the_team_keeps_the_step_while_the_lead_was_not_told_twice_or_the_worker_works(self):
        reason = "QA evidence lacks the assigned case"
        early = amended(reason)
        told(early, 1, 0)
        fresh = amended(reason)
        told(fresh, 2, 9_900)
        busy = amended(reason)
        told(busy, 2, 0)
        live = dict(state="live", address="t9", status=dict(state="working"))
        for state, info in ((early, None), (fresh, None), (busy, live), (amended(reason), None)):
            self.assertFalse(sweep(state, info=info))
            self.assertEqual(state["tasks"]["432"]["stage"], "plan")
        idle = dict(live, status=dict(state="idle"))
        self.assertTrue(sweep(busy, info=idle))

    def test_a_plan_scope_decision_stays_with_its_lead_and_a_missing_lead_does_not_hold_the_stop(self):
        scope = amended("developer changes exceed the approved plan scope: a.tf", stage="development")
        self.assertEqual(refused_handoff.refused(scope), [])
        alone = amended("QA evidence lacks the assigned case")
        alone["actions"]["lead"]["status"] = "settled"
        self.assertTrue(sweep(alone))
        self.assertEqual(alone["tasks"]["432"]["ownerDecision"]["governor"], STOP)


class Store(Journal):
    def append(self, tip, state):
        self.state = state


def refuse(state, error, role="plan-reviewer", owed=None, said=None):
    """The lead of #432 asked for `role`; the process names `owed` as its step and refused the dispatch with `error`."""
    owed = owed or dict(stage="plan", role="plan-reviewer", nextAction=None)
    channel = SimpleNamespace(store=Store(state))
    with patch.object(issue_team, "team_status", return_value=owed):
        done = refused_handoff.stop_refused_dispatch(channel, state["actions"]["lead"], dict(operation="dispatch-role", issue=432, role=role),
                                                     error, clock=lambda: 50, out=(said if said is not None else []).append)
    return done, channel.store.state


def idle_team():
    state = amended()
    refused_handoff.end_turn(state, state["actions"]["r3"], 40)
    return state


class RefusedDispatchTests(unittest.TestCase):
    def test_a_turn_ended_without_a_verdict_does_not_block_the_next_review_of_its_plan(self):
        state = idle_team()
        self.assertFalse(broker_module.plan_reviewed(state, 432, "p3"))
        self.assertTrue(broker_module.plan_reviewed(state, 432, "p2"))
        state["actions"]["r3"]["disposition"] = "approved"
        self.assertTrue(broker_module.plan_reviewed(state, 432, "p3"))

    def test_a_refused_dispatch_the_process_asked_for_stops_the_task_in_the_same_pass(self):
        said = []
        done, state = refuse(idle_team(), Refused("this plan already has a review receipt"), said=said)
        task, own = state["tasks"]["432"], state["tasks"]["432"]["ownerDecision"]
        self.assertTrue(done)
        self.assertEqual((task["stage"], own["governor"], own["stage"], own["resume"], own["ask"]),
                         ("owner-decision", STOP, "plan", "plan", False))
        self.assertIn("this plan already has a review receipt", own["stopped"])
        self.assertEqual(state["actions"]["lead"]["disposition"], "owner-decision")
        self.assertIn("defect in the process", said[0])

    def test_a_security_dispatch_refused_for_a_spent_stage_at_the_completion_check_stops_for_the_governor(self):
        # Task #366's live shape: its stage is verify-task-completion, its completion check names the security review,
        # and the review launch refuses with the plain "stage limit reached" of a stage whose five turns are used.
        state, said = idle_team(), []
        state["tasks"]["432"].update(stage="verify-task-completion",
                                     completionCheck=dict(head="9b9d6b8d20b1", next="review-task-security", pr=761))
        owed = dict(stage="security", role="codex-reviewer", nextAction=None)
        done, after = refuse(state, Refused("stage limit reached"), role="codex-reviewer", owed=owed, said=said)
        task, own = after["tasks"]["432"], after["tasks"]["432"]["ownerDecision"]
        self.assertTrue(done)
        self.assertEqual((task["stage"], own["governor"], own["stage"], own["resume"]),
                         ("owner-decision", STOP, "security", "verify-task-completion"))
        self.assertIn("no turn left", own["stopped"])
        self.assertEqual(after["actions"]["lead"]["disposition"], "owner-decision")
        self.assertNotIn("defect in the process", said[0])

    def test_a_wait_another_role_or_an_open_turn_is_no_stop(self):
        class Waits(Refused):
            pass
        told = dict(stage="plan", role="plan-reviewer", nextAction=dict(next="route-owner-decision"))
        for state, error, role, owed in ((idle_team(), Waits("no free seat"), "plan-reviewer", None),
                                         (idle_team(), Refused("unregistered role"), "developer", None),
                                         (amended(), Refused("a different dispatch is already in flight"), "plan-reviewer", None),
                                         (idle_team(), Refused("stopped"), "plan-reviewer", told)):
            done, after = refuse(state, error, role=role, owed=owed)
            self.assertFalse(done)
            self.assertEqual(after["tasks"]["432"]["stage"], "plan")


if __name__ == "__main__":
    unittest.main()
