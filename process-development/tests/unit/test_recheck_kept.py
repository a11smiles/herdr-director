"""A recheck the process asked for stays owed when the turn that took it ends without a verdict."""
import unittest

from kit.runtime import idle_worker
from kit.runtime.dispatch import acknowledge
from kit.runtime.workflow import authorize_stage, finish_stage, kept_recheck, restore_recheck, risk_recheck_owed
from test_risk_recheck_admission import HEAD, asked, published


def risk_turn(state, task):
    """The conformance turn the process asked for on the published head."""
    task.update(stage="conformance")
    turn = authorize_stage(state, 31, "conformance", 1)
    acknowledge(state, turn["id"], 1, "t9")
    turn.update(inputHead=HEAD, plan="plan1")
    return turn


class KeptRecheckTests(unittest.TestCase):
    def test_an_idle_closed_turn_gives_its_recheck_back_and_the_next_turn_carries_it(self):
        state, task = published()
        digest = asked(state, task)
        first = risk_turn(state, task)
        self.assertEqual((first["riskRecheck"], first["recheck"], task["rechecks"]), (digest, digest, {}))
        self.assertFalse(risk_recheck_owed(task, HEAD))
        idle_worker.end_turn(state, first, 50, False)
        self.assertEqual((first["disposition"], task["rechecks"]), ("interrupted", dict(conformance=digest)))
        self.assertTrue(risk_recheck_owed(task, HEAD))
        second = risk_turn(state, task)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["riskRecheck"], digest)
        # Its approval sends the published Task on to its completion check, not back through QA.
        finish_stage(state, 31, second["id"], 1, "approved")
        self.assertEqual(task["stage"], "verify-task-completion")

    def test_a_turn_ended_by_any_other_route_still_leaves_the_recheck_with_its_stage(self):
        state, task = published()
        digest = asked(state, task)
        first = risk_turn(state, task)
        # Ended the way a yielded seat ends it: nothing is written back to the Task.
        first.update(status="settled", disposition="interrupted", settledAt=50,
                     idleClosed=dict(terminal="t9", reminders=0, at=50, toolOutage=False, seatYielded=True))
        task["active"] = None
        self.assertEqual((task["rechecks"], kept_recheck(state, 31, task, "conformance")), ({}, digest))
        self.assertTrue(risk_recheck_owed(task, HEAD, kept_recheck(state, 31, task, "conformance")))
        second = risk_turn(state, task)
        self.assertEqual((second["riskRecheck"], second["recheck"]), (digest, digest))
        # A turn that gave its verdict answered the recheck: nothing is kept, and nothing is written back.
        finish_stage(state, 31, second["id"], 1, "approved")
        self.assertIsNone(kept_recheck(state, 31, task, "conformance"))
        restore_recheck(state, dict(issue=31, stage="development", recheck="x"))
        restore_recheck(state, dict(issue=99, stage="qa", recheck="x"))
        self.assertNotIn("development", task.get("rechecks", {}))


if __name__ == "__main__":
    unittest.main()
