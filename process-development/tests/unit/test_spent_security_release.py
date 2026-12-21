"""Tasks #433, #367 and #366 stood at a spent security stage; one pass of the kit gives it turns and returns each to its step."""
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import owner_stop, stop_rulings
from kit.runtime.dispatch import BudgetExhausted
from test_stop_rulings import harness
from test_spent_stage import spent

BINDING = dict(slug="o/r", root=".")
SPENT = "verify-task-completion has been refused for 30 minutes for the same reason (stage limit reached); the process tries it itself and no step is left to the team"


def security_spent(state, turns=5):
    for n in range(1, turns + 1):
        state["actions"][f"s{n}"] = dict(id=f"s{n}", issue=7, stage="security", ordinal=n, status="settled", epoch=1,
                                         disposition="exhausted" if n == turns else "revision-required", head="h" * 40)
        state["stages"].setdefault("7/security", []).append(f"s{n}")
    return state


def one_pass(test, state):
    """The owner-stop sweep, then the stop-ruling pass with a Governor that has no turn left."""
    cfg, store = harness(test, state)
    ask, now = Mock(return_value="q" * 64), 1_000
    with patch("kit.runtime.governor.decide_case", side_effect=BudgetExhausted("stage limit reached")), \
            patch("builtins.print"):
        owner_stop.advance(cfg, store, BINDING, store.read()[1], lambda: True, post=Mock(), ask=ask, clock=lambda: now)
        stop_rulings.rule(cfg, store, Mock(), evaluate=Mock(), clock=lambda: now,
                          build=lambda *args, **more: stop_rulings.case(*args, **dict(more, words=lambda cfg, key: "{}", load=lambda action: dict(observed="x"))),
                          binding=BINDING)
    return store.read()[1], ask


class SpentSecurityReleaseTests(unittest.TestCase):
    def test_task_433_parked_for_its_owner_with_the_governors_turns_spent_is_ruled_and_gets_security_turns(self):
        state = security_spent(spent())
        task = state["tasks"]["7"]
        task.update(stage="owner-decision", ownerTurns=dict(governor=11), completionCheck=dict(next="review-task-security", head="h" * 40, pr=1),
                    publication=dict(pr=1, head="h" * 40, merged=False))
        task["ownerDecision"] = dict(ask=True, asked="7" * 64, at=5, governorSpent=True, receipt="r" * 64, refused="verify-task-completion",
                                     resume="verify-task-completion", stage="verify-task-completion", stopped=SPENT,
                                     reason=SPENT + ", and the Governor's own turns for this Task are used up. Turns used: governor 16")
        state["actions"]["lead"].update(status="settled", disposition="owner-decision")
        after, ask = one_pass(self, state)
        task = after["tasks"]["7"]
        self.assertFalse(ask.called)
        self.assertEqual((task["stage"], task["ownerTurns"].get("security"), "ownerDecision" in task), ("verify-task-completion", stop_rulings.GRANT, False))

    def test_task_366_parked_on_an_idle_lead_with_the_governors_turns_spent_is_ruled_and_gets_security_turns(self):
        state = security_spent(spent())
        task = state["tasks"]["7"]
        said = ("its lead was told this step and left it undone for 15 idle minutes, and it is not a step the process can take for it: "
                "dispatch security with process-director dispatch-role 7 codex-reviewer")
        task.update(stage="owner-decision", ownerTurns=dict(governor=11), idleReplacements=dict(security=2), completionCheck=dict(next="review-task-security", head="h" * 40, pr=1),
                    publication=dict(pr=1, head="h" * 40, merged=False))
        task["ownerDecision"] = dict(ask=True, asked="6" * 64, at=5, governorSpent=True, noticed=True, receipt="r" * 64, resume="verify-task-completion",
                                     stage="security", stopped=said, reason=said + ", and the Governor's own turns for this Task are used up.")
        state["actions"]["lead"].update(status="settled", disposition="owner-decision")
        after, ask = one_pass(self, state)
        task = after["tasks"]["7"]
        self.assertFalse(ask.called)
        self.assertEqual((task["stage"], task["ownerTurns"].get("security"), "ownerDecision" in task), ("verify-task-completion", stop_rulings.GRANT, False))


if __name__ == "__main__":
    unittest.main()
