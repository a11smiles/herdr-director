import tempfile
import unittest

from kit.runtime.director import occupied_issues
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore


class ProjectSlotReservationTests(unittest.TestCase):
    def test_start_reserves_only_available_planned_siblings_before_the_first_architect_launch(self):
        store = MemoryStore()
        store.state.update(owner={"machine": "host"}, scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        queue = {"iteration": "week", "issues": [
            {"issue": issue, "parent": parent, "status": "Planned"}
            for issue, parent in [(41, 9), (42, 9), (43, 9), (44, 9), (45, 12)]]}

        def observe(binding, row):
            return {"createdAt": "2026-12-02T00:00:00Z", "closedByPullRequestsReferences": {"totalCount": 0}}, ["One result"]

        with tempfile.TemporaryDirectory() as root:
            result = register_selected({"machine": "host", "witness": root + "/head"}, store,
                                       {"slug": "r", "root": root}, queue, [], 1, lambda: True,
                                       observe=observe, ready=lambda *_: True, origin="start",
                                       capacity=lambda: (3, set()))
        self.assertEqual(result["issue"], 41)
        self.assertEqual(occupied_issues(store.state, set()), {41, 42, 43})
        self.assertEqual(set(store.state["tasks"]), {"41", "42", "43"})
        self.assertEqual(len({task["registrationOrigin"] for task in store.state["tasks"].values()}), 3)
