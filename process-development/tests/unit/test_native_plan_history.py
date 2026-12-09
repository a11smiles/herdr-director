import unittest

from kit.runtime.plan_history import include_native


class NativePlanHistoryTests(unittest.TestCase):
    def test_context_recovery_keeps_each_completed_revision_and_the_latest_source_once(self):
        state = {}
        first, second = "a"*64, "b"*64
        def record(turns, completed):
            return dict(blob=str(turns), path="plans/history.json", planHistory=dict(
                initial=first, turns=turns, completed=completed, latest=dict(candidate=completed[-1])))
        original = record(1, [first])
        latest = record(2, [first, second])
        include_native(state, 1962, [latest, original, latest])
        self.assertEqual(state["planHistory"]["1962"], dict(initial=first, completed=[first,second],
                         turns=2, latest=dict(candidate=second), blob="2", path="plans/history.json"))

    def test_disagreeing_original_plans_are_recorded_as_ambiguous(self):
        state = {}
        rows = [dict(blob=initial, path="history.json", planHistory=dict(
                initial=initial, completed=[initial], turns=1, latest=dict(candidate=initial)))
                for initial in ("a"*64, "b"*64)]
        include_native(state, 1962, rows)
        history = state["planHistory"]["1962"]
        self.assertTrue(history["ambiguous"])
        self.assertEqual(history["initial"], "a"*64)
