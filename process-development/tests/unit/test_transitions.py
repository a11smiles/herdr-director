import unittest
from kit.runtime.transitions import decide, InvalidTransition


class TransitionTests(unittest.TestCase):
    def test_lifecycle_and_owner_flags(self):
        state = "planned"
        for event, actor, next_stage in [
            ("claim", "director", "planning"),
            ("approve-plan", "codex-reviewer", "developing"),
            ("submit", "developer", "conformance"),
            ("conform", "reviewer", "qa"),
            ("qa-accept", "qa-analyst", "completion"),
            ("complete", "application-architect", "complete"),
            ("ready", "codex-reviewer", "ready"),
            ("include", "codex-train-operator", "on-train"),
            ("merge", "codex-train-operator", "merged"),
            ("close", "product-owner", "done"),
        ]:
            self.assertEqual(decide(state, event, actor, verified=True), next_stage)
            state = next_stage

    def test_all_other_roles_and_missing_proof_refused(self):
        for state, event in [
            ("complete", "ready"),
            ("merged", "close"),
            ("qa", "qa-accept"),
        ]:
            with self.assertRaises(InvalidTransition):
                decide(state, event, "developer", verified=True)
        with self.assertRaises(InvalidTransition):
            decide("ready", "include", "codex-train-operator", verified=False)
        with self.assertRaises(InvalidTransition):
            decide("qa", "claim", "director", verified=True)

    def test_timer_never_restarts_development(self):
        for stage in ["qa", "conformance", "complete", "ready", "merged", "done"]:
            with self.assertRaises(InvalidTransition):
                decide(stage, "tick", "director", verified=True)
