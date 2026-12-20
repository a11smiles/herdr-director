"""A successor draft that writes fewer files than the recorded scope decision is inside it: the decision is narrowed,
no grant is spent, and a held Task is not given a draft turn again for a refusal the rule still makes."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import operational, scope_amendment
from kit.runtime.dispatch import Refused
from test_successor_scope import Area, DRAFT, TURN, journal


def decided(state):
    task = state["tasks"]["123"]
    return task["scopeDecisions"][task["scopeDecision"]]["resources"]["files"]


class NarrowTests(unittest.TestCase):
    RES = dict(sql=False, heavy=False)

    def test_only_a_strict_non_empty_subset_with_no_more_resources_narrows(self):
        resources = dict(files=["a", "b"], **self.RES)
        for paths, other, wanted in ((["b"], None, True), (["a", "b"], None, False), ([], None, False), (["b", "c"], None, False),
                                     (["b"], dict(files=["b"], sql=True, heavy=False), False),
                                     (["b"], dict(files=["b"], **self.RES), True)):
            with self.subTest(paths=paths, other=other):
                self.assertIs(scope_amendment.narrows(resources, paths, other), wanted)

    def test_the_decision_is_replaced_by_the_narrowed_set_without_a_grant_or_a_new_review_count(self):
        state = journal(files=("a", "b"))
        before = json.dumps(state["stages"])
        identity = scope_amendment.narrow_successor(state, 123, ["b"], 9)
        task = state["tasks"]["123"]
        self.assertEqual((task["scopeDecision"], decided(state), task["resources"]["files"]), (identity, ["b"], ["b"]))
        self.assertEqual(task["scopeDecisions"][identity]["approved"], "old")
        self.assertEqual(task["scopeAmendments"], [dict(decision="dec", files=["x"])])
        self.assertEqual((task["scopeNarrowings"][0]["removed"], task["recheckClaims"], json.dumps(state["stages"])),
                         (["a"], True, before))
        # Adding a file back is a widening: it needs the grant, as before.
        self.assertIsNone(scope_amendment.narrow_successor(state, 123, ["b", "c"], 9))
        scope_amendment.widen_successor(state, 123, ["c"], "why", "lead", 10)
        self.assertEqual(decided(state), ["b", "c"])

    def test_nothing_narrows_once_the_plan_is_approved(self):
        state = journal(files=("a", "b"), approvedPlan="p")
        self.assertIsNone(scope_amendment.narrow_successor(state, 123, ["b"], 9))
        self.assertEqual(decided(state), ["a", "b"])


class HeldTests(Area):
    """The refused draft of the Area fixture lists infra/main.tf and infra/outputs.tf."""

    def state(self, files):
        state = journal(files=files, stage="owner-decision", active=None)
        state["actions"][TURN].update(status="settled", disposition="referred-to-owner")
        return state

    def test_a_draft_the_rule_still_refuses_is_unadmitted_and_one_it_now_admits_is_not(self):
        turn = lambda state: state["actions"][TURN]
        for files, wanted in ((("infra/main.tf",), True), (("infra/main.tf", "infra/outputs.tf", "x"), False),
                              (("infra/main.tf", "infra/outputs.tf"), False)):
            with self.subTest(files=files):
                state = self.state(files)
                self.assertIs(scope_amendment.refused_unadmitted({}, state, 123, turn(state)), wanted)

    def test_a_release_does_not_return_a_hold_whose_draft_is_still_refused_and_returns_it_once_admitted(self):
        for files, wanted in ((("infra/main.tf",), False), (("infra/main.tf", "infra/outputs.tf", "x"), True)):
            with self.subTest(files=files):
                state = self.state(files)
                task = state["tasks"]["123"]
                task["ownerDecision"] = dict(stage="refinement", resume="plan", governor="stop", defect=True,
                                             examined=dict(kit="old", mark="m"))
                with patch("kit.runtime.owner_stop.stopping_action", return_value=state["actions"][TURN]):
                    self.assertIs(operational.returnable(state, "123", task, "new", {}), wanted)


if __name__ == "__main__":
    unittest.main()
