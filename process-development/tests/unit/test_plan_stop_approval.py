"""At a plan stop the Governor can approve the plan (as written, or with named changes), and a scope grant that cannot be
made is the ordinary more-turns ruling: neither ends in a hold."""
import unittest
from unittest.mock import patch

from kit.runtime import stop_rulings
from kit.runtime.dispatch import Refused
from test_stop_rulings import harness, ruled, stopped_task

APPROVE_PLAN, APPROVE_CHANGES = stop_rulings.APPROVE_PLAN, stop_rulings.APPROVE_CHANGES


def plan_stop():
    state = stopped_task()
    task = state["tasks"]["7"]
    task.pop("approvedPlan", None)
    task["candidatePlan"] = "c" * 64
    task["ownerDecision"].update(stage="plan", resume="plan")
    return state


class PlanStop(unittest.TestCase):
    def test_the_options_at_a_plan_stop_name_approval_and_not_a_hold(self):
        cfg, store = harness(self, plan_stop())
        seen = ruled(cfg, store, APPROVE_PLAN, closure="The plan meets every criterion as written.")
        self.assertEqual(seen[0]["options"], [APPROVE_PLAN, APPROVE_CHANGES, stop_rulings.RESUME_TURNS, stop_rulings.PRODUCT])
        task = store.state["tasks"]["7"]
        self.assertEqual((task["approvedPlan"], task["stage"], "ownerDecision" in task, task.get("active")),
                         ("c" * 64, "development", False, None))
        self.assertEqual(task["governorBinding"]["case"], task["governorRulings"][-1]["case"])
        self.assertNotIn("planAmendments", task)

    def test_approval_with_named_changes_amends_the_plan_every_later_turn_is_told(self):
        cfg, store = harness(self, plan_stop())
        ruled(cfg, store, APPROVE_CHANGES, closure="Also write the sitemap to apps/site/public.")
        task = store.state["tasks"]["7"]
        self.assertEqual((task["approvedPlan"], task["stage"]), ("c" * 64, "development"))
        self.assertEqual([(row["choice"], row["statement"], row["plan"]) for row in task["planAmendments"]],
                         [(APPROVE_CHANGES, "Also write the sitemap to apps/site/public.", "c" * 64)])
        from kit.runtime import choice_ruling
        self.assertIn("Also write the sitemap", choice_ruling.brief(task))

    def test_a_stop_that_is_not_a_plan_stop_has_no_approval_option(self):
        cfg, store = harness(self, stopped_task())
        seen = ruled(cfg, store, stop_rulings.RESUME_TURNS)
        self.assertNotIn(APPROVE_PLAN, seen[0]["options"])

    def test_a_scope_grant_that_cannot_be_made_is_the_ordinary_ruling_and_declines_those_files(self):
        state = stopped_task()
        state["tasks"]["7"]["ownerDecision"]["scope"] = ["apps/site/robots.txt"]
        cfg, store = harness(self, state)
        with patch("kit.runtime.scope_amendment.widen_successor", side_effect=Refused("scope decision refused")):
            ruled(cfg, store, stop_rulings.GRANT_SCOPE, closure="The criteria need robots.txt.")
        task = store.state["tasks"]["7"]
        row = task["governorRulings"][-1]
        self.assertEqual((row["choice"], row["scopeFallback"]), (stop_rulings.RESUME_TURNS, "scope decision refused"))
        self.assertEqual(task["scopeDeclined"], ["apps/site/robots.txt"])
        self.assertNotEqual(task["stage"], "owner-decision")


if __name__ == "__main__":
    unittest.main()
