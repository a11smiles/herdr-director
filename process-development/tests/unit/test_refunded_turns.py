"""Turns spent on a finding the process later overturned are given back to their stage."""
import copy
import unittest

from kit.runtime import owner_stop
from kit.runtime.dispatch import exhausted_stages, last_turn, new_state, overturned_reviews, refunded_turns
from kit.runtime.owner_stop import refundable, restore_refunded

HEAD = "h" * 40


def history(verdict="approved", dismissed=False):
    """Issue 7: a rejection, the developer's unchanged-head answer, the dispute review, a new head and its review."""
    state = new_state("r")
    state["epoch"] = 1
    def add(key, stage, ordinal, **fields):
        state["actions"][key] = dict(id=key, issue=7, stage=stage, ordinal=ordinal, status="settled", epoch=1, **fields)
        state["stages"].setdefault(f"7/{stage}", []).append(key)
    add("c1", "conformance", 1, disposition="revision-required", inputHead="g" * 40, finding="f1")
    add("d2", "development", 2, disposition="approved", inputHead="g" * 40, head=HEAD, reviewReceipt="c1")
    add("c2", "conformance", 2, disposition="revision-required", inputHead=HEAD, finding="f2")
    add("d3", "development", 3, disposition="approved", inputHead=HEAD, head=HEAD, reviewReceipt="c2")
    add("c3", "conformance", 3, disposition=verdict, inputHead=HEAD, finding="f3",
        dispute=dict(receipt="c2", development="d3", head=HEAD, stage="conformance", **({"dismissed": True} if dismissed else {})))
    add("c4", "conformance", 4, disposition="approved", inputHead=HEAD)
    add("c5", "conformance", 5, disposition="exhausted", inputHead="n" * 40, finding="f5", settledAt=9)
    state["tasks"] = {"7": dict(stage="owner-decision", active=None, criteria=["AC1"])}
    state["issueTeams"] = {"7": "lead"}
    state["actions"]["lead"] = dict(id="lead", issue=7, stage="issue-team", epoch=1, status="acknowledged")
    return state


class RefundTests(unittest.TestCase):
    def test_an_overturned_rejection_its_dispute_review_and_the_unchanged_development_turn_do_not_count(self):
        state = history()
        self.assertEqual(overturned_reviews(state, 7), ({"c2"}, {"c3"}))
        self.assertEqual([refunded_turns(state, 7, stage) for stage in ("conformance", "development", "qa", "plan")], [2, 1, 0, 0])
        self.assertEqual(refunded_turns(state, 8, "conformance"), 0)
        # the fifth settled turn was only the third counted one; the seventh is the fifth
        self.assertFalse(last_turn(state, state["actions"]["c5"]))
        self.assertTrue(last_turn(state, dict(issue=7, stage="conformance", ordinal=7)))
        self.assertTrue(last_turn(state, dict(issue=7, stage="development", ordinal=6)))
        self.assertEqual(exhausted_stages(state, {}, 7, ["conformance", "development"]), [])
        state["stages"]["7/conformance"] += ["c5", "c5"]
        self.assertEqual(exhausted_stages(state, {}, 7, ["conformance", "development"]), ["conformance"])
        # an upheld finding refunds nothing
        upheld = history(verdict="revision-required")
        self.assertEqual((overturned_reviews(upheld, 7), refunded_turns(upheld, 7, "conformance")), ((set(), set()), 0))
        self.assertTrue(last_turn(upheld, upheld["actions"]["c5"]))
        # a Governor dismissal overturns both rejections whatever the last review says, and before it is dispatched
        dismissed = history(verdict="revision-required", dismissed=True)
        self.assertEqual((overturned_reviews(dismissed, 7), refunded_turns(dismissed, 7, "conformance")), (({"c2"}, set()), 1))
        dismissed["tasks"]["7"]["disputeCase"] = dict(state="dismissed", receipt="c3", first="c2")
        self.assertEqual(overturned_reviews(dismissed, 7), ({"c2", "c3"}, set()))
        self.assertEqual((refunded_turns(dismissed, 7, "conformance"), refunded_turns(dismissed, 7, "development")), (2, 1))
        # a turn the process ended because the Task had to wait on a Question is refunded to its stage
        asked = history()
        asked["actions"]["c1"]["idleClosed"] = dict(question=518)
        self.assertEqual(refunded_turns(asked, 7, "conformance"), refunded_turns(history(), 7, "conformance") + 1)

    def test_a_task_stopped_while_overturned_turns_were_owed_returns_to_its_review_stage(self):
        state = history()
        task = state["tasks"]["7"]
        state["reviewAssignments"] = {"c5": dict(issue=7)}
        last = refundable(state, 7, task)
        self.assertEqual(last["id"], "c5")
        for label, change in (("gate", lambda s: s["tasks"]["7"].update(gateDecision=dict(reason="x"))),
                              ("launch", lambda s: s["tasks"]["7"].update(exhaustedLaunch="c5")),
                              ("owner kept it parked", lambda s: s["tasks"]["7"].update(ownerDecision=dict(held=True))),
                              ("stopped for a plan scope decision", lambda s: s["tasks"]["7"].update(ownerDecision=dict(governor="stop", scope=["infra/main.tf"], scopeHandoff=dict(id="h")))),
                              ("no verdict", lambda s: s["actions"]["c5"].pop("finding")),
                              ("really the last turn", lambda s: s["actions"]["c3"].update(disposition="revision-required"))):
            with self.subTest(label):
                other = copy.deepcopy(state)
                change(other)
                self.assertIsNone(refundable(other, 7, other["tasks"]["7"]))
        # not yet parked: the sweep restores it instead of parking; the lead stays
        fresh = copy.deepcopy(state)
        owner_stop.forward_or_park(fresh, 7, fresh["tasks"]["7"], 1)
        self.assertEqual((fresh["tasks"]["7"]["stage"], fresh["actions"]["c5"]["disposition"], fresh["actions"]["lead"]["status"]),
                         ("conformance", "revision-required", "acknowledged"))
        self.assertNotIn("ownerDecision", fresh["tasks"]["7"])
        # already parked, told and asked: the park is undone, its Alert goes stale and a lead is admitted again
        task["ownerDecision"] = dict(stage="conformance", resume="conformance", receipt="c5", reason="r", ask=True, noticed=True, question="q")
        state["actions"]["lead"].update(status="settled", disposition="owner-decision")
        restore_refunded(state, 7, task, refundable(state, 7, task))
        self.assertEqual((task["stage"], task["active"], state["actions"]["c5"]["disposition"]), ("conformance", None, "revision-required"))
        self.assertNotIn("ownerDecision", task)
        self.assertNotIn("reviewStop", task)
        self.assertEqual((state["actions"]["lead"]["disposition"], state["reviewAssignments"]), ("interrupted", {}))
        self.assertTrue(owner_stop.stale(state, dict(issue=7), dict(action="owner-stop/c5")))
        self.assertIsNone(refundable(state, 7, task))


if __name__ == "__main__":
    unittest.main()
