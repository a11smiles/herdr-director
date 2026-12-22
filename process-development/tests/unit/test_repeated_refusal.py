"""A stop that follows the same settlement refusal twice is held as a process defect at once; anything else is ruled as before."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import kit_refresh, stop_rulings
from kit.runtime.stop_rulings import HOLD, RESUME_TURNS
from test_stop_rulings import harness, ruled, stopped_task

HEAD = "h" * 40
OMITS = "the revision omits 1 required probe: ios-run (criterion: A manual workflow builds the app; entry: gh workflow run ios.yml)"


def refused_task(*refusals, heads=None, plans=None):
    """Issue 7 stopped after plan refinement turns that each ended referred-to-owner, each refused for the text it names."""
    state = stopped_task()
    for number, text in enumerate(refusals, 1):
        name = f"rf{number}"
        state["actions"][name] = dict(id=name, issue=7, stage="refinement", ordinal=number, status="settled", epoch=1,
                                      disposition="referred-to-owner", inputHead=(heads or [HEAD] * 9)[number - 1],
                                      previousPlan=(plans or [None] * 9)[number - 1], settledAt=100 + number, lastRefusal=text)
        state["stages"].setdefault("7/refinement", []).append(name)
    return state


class RepeatedRefusalTests(unittest.TestCase):
    def test_the_same_refusal_twice_holds_the_task_as_a_process_defect_with_no_governor_turn_and_no_resume(self):
        cfg, store = harness(self, refused_task(OMITS, OMITS))
        seen = ruled(cfg, store, RESUME_TURNS)
        task = store.state["tasks"]["7"]
        row = task["governorRulings"][-1]
        self.assertEqual((seen, task["stage"], task["ownerDecision"]["defect"], task["ownerDecision"]["governor"], row["choice"]),
                         ([], "owner-decision", True, "stop", HOLD))
        self.assertIn("ios-run", row["reason"])
        self.assertIn("the same refusal twice", row["reason"])
        self.assertNotIn("debt", row)
        self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [], "held: nothing is asked or reserved again")
        with self.subTest("ids, digests and times in the text do not make two refusals differ"):
            first = OMITS + " (action " + "a" * 64 + " at 2026-12-21T10:00:00Z)"
            second = OMITS + " (action " + "b" * 64 + " at 2026-12-21T11:30:00Z)"
            cfg, store = harness(self, refused_task(first, second))
            self.assertEqual(ruled(cfg, store, RESUME_TURNS), [])
            self.assertTrue(store.state["tasks"]["7"]["ownerDecision"]["defect"])

    def test_a_different_refusal_or_a_changed_round_keeps_the_installed_ruling(self):
        cases = {"three different refusals": refused_task("one thing", "another thing", "a third thing"),
                 "the second round changed the head": refused_task(OMITS, OMITS, heads=[HEAD, "g" * 40]),
                 "the second round changed the plan": refused_task(OMITS, OMITS, plans=["p1", "p2"]),
                 "only one refusal": refused_task(OMITS)}
        for label, state in cases.items():
            with self.subTest(label):
                cfg, store = harness(self, state)
                seen = ruled(cfg, store, RESUME_TURNS)
                task = store.state["tasks"]["7"]
                self.assertEqual((len(seen), task["governorRulings"][-1]["choice"], task["stage"] != "owner-decision"),
                                 (1, RESUME_TURNS, True))

    def test_a_kit_release_after_the_hold_examines_it_once_and_a_further_identical_refusal_holds_again(self):
        cfg, store = harness(self, refused_task(OMITS, OMITS))
        with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
            self.assertEqual(ruled(cfg, store, RESUME_TURNS), [])
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [])
        with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
            seen = ruled(cfg, store, RESUME_TURNS, now=9100)
            self.assertEqual(len(seen), 1, "the release gets its one turn")
            self.assertNotEqual(store.state["tasks"]["7"]["stage"], "owner-decision")
            state = store.state
            third = dict(state["actions"]["rf2"], id="rf3", ordinal=3, settledAt=900)
            state["actions"]["rf3"] = third
            state["stages"]["7/refinement"].append("rf3")
            state["tasks"]["7"].update(stage="owner-decision", ownerDecision=stop_rulings.task_stop(
                state, 7, state["tasks"]["7"], dict(stage="plan", resume="plan", receipt="n" * 64, reason="the refinement worker referred it", at=9200), 9200))
            store.state = state
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9300), [])
            self.assertTrue(store.state["tasks"]["7"]["ownerDecision"]["defect"])

    def test_a_governor_hold_after_a_refused_settlement_is_held_as_a_defect_not_turned_into_more_turns(self):
        cfg, store = harness(self, refused_task("the data the broker requires is missing from the grant"))
        ruled(cfg, store, HOLD, closure="The data the broker requires is missing from the grant.")
        task = store.state["tasks"]["7"]
        self.assertEqual((task["governorRulings"][-1]["choice"], task["stage"], task["ownerDecision"]["defect"]), (HOLD, "owner-decision", True))
        with self.subTest("a hold with no refusal behind it is filed as debt and goes on, as installed"):
            cfg, store = harness(self, stopped_task())
            ruled(cfg, store, HOLD)
            self.assertEqual(store.state["tasks"]["7"]["governorRulings"][-1]["choice"], RESUME_TURNS)


if __name__ == "__main__":
    unittest.main()
