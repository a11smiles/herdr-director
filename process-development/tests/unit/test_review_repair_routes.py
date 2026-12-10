"""review_repair.route_existing: adopting a verified Not Ready item through limited selection."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime import review_repair as rr
from kit.runtime.broker import CapacityFull
from kit.runtime.journal import Conflict
from test_effects import MemoryStore


class FlakyStore(MemoryStore):
    def __init__(self):
        super().__init__()
        self.conflicts = 0

    def append(self, base, state):
        if self.conflicts:
            self.conflicts -= 1
            raise Conflict()
        return super().append(base, state)


class RouteExistingTests(unittest.TestCase):
    def setUp(self):
        self.store = FlakyStore()
        route = dict(issue=3, next="verify-existing-pr", pulls=[dict(pr=9, head="a" * 40)])
        self.store.state.update(owner=dict(machine="m"), directorLaunch=dict(id="d"), tasks={}, actions={}, landedTasks={},
                                repairQueue=dict(epoch=1, directorLaunch="d", slot="s", evidence="ev", routes=[route]))
        self.enabled = True
        self.director = Mock(store=self.store, cfg=dict(machine="m", automaticSources=True, worktree="/w"),
                             enabled=lambda: self.enabled)
        self.director.select.return_value = dict(next="dispatch", issue=3, receipt="rc")

    def route(self, **patches):
        with patch("kit.runtime.broker.require_capacity", side_effect=patches.get("capacity")):
            return rr.route_existing(self.director)

    def saved(self):
        return self.store.state["repairQueue"]["routes"][0]

    def test_a_current_route_is_selected_once_and_its_result_recorded_with_the_slot_that_checked_it(self):
        self.route()
        self.assertEqual(self.director.select.call_args.kwargs["eligible"], {3})
        self.assertEqual(self.director.select.call_args.kwargs["required_status"], "Not Ready")
        self.assertEqual((self.saved()["selection"], self.saved()["checkedSlot"]), (dict(next="dispatch", issue=3, receipt="rc"), "s"))
        self.route()
        self.director.select.assert_called_once()
        # a selected repair that asks for revision is released again for the next pass
        self.saved().pop("selection")
        self.saved().pop("checkedSlot")
        self.store.state["actions"]["rc"] = dict(id="rc", repairPr=9, disposition="revision-required")
        self.director.select.return_value = dict(next="dispatch", issue=3, receipt="rc")
        self.route()
        self.assertEqual(self.director.select.call_count, 2)
        self.assertNotIn("selection", self.saved())
        self.assertNotIn("checkedSlot", self.saved())

    def test_a_stopped_unconfigured_stale_or_full_director_selects_nothing(self):
        self.enabled = False
        self.route()
        self.enabled = True
        self.director.cfg["automaticSources"] = False
        self.route()
        self.director.cfg["automaticSources"] = True
        self.store.state["repairQueue"]["directorLaunch"] = "old"
        with patch.object(rr, "refresh_after_start") as refresh, patch("kit.runtime.config.project_binding", return_value="binding"):
            self.route()
        refresh.assert_called_once_with(self.director, "binding")
        self.store.state["repairQueue"]["directorLaunch"] = "d"
        self.store.state["retirement"] = True
        self.route()
        self.store.state.pop("retirement")
        self.route(capacity=CapacityFull("full"))
        self.director.select.assert_not_called()
        self.store.state["tasks"]["3"] = {}
        self.route()
        self.director.select.assert_not_called()

    def test_changes_during_selection_discard_the_result_and_conflicts_are_bounded(self):
        self.director.select.side_effect = rr.RepairCriteriaMissing("no criteria")
        self.route()
        self.assertEqual(self.saved()["selection"], dict(issue=3, next="route-owner-decision", stage="development", reason="no criteria"))
        for name, change in (("slot", lambda s: s["repairQueue"].update(slot="other")),
                             ("selection", lambda s: s["repairQueue"]["routes"][0].update(selection=dict(receipt="x"))),
                             ("checked", lambda s: s["repairQueue"]["routes"][0].update(checkedSlot="s")),
                             ("stopped", lambda s: s["owner"].update(machine="other"))):
            with self.subTest(name):
                queue = self.store.state["repairQueue"]
                queue.update(slot="s")
                queue["routes"][0].pop("selection", None)
                queue["routes"][0].pop("checkedSlot", None)
                self.store.state["owner"] = dict(machine="m")
                self.director.select.side_effect = lambda *a, **k: (change(self.store.state), dict(next="dispatch", issue=3))[1]
                self.route()
                self.assertNotEqual(self.saved().get("selection"), dict(next="dispatch", issue=3))
        self.store.state["repairQueue"]["routes"][0].pop("selection", None)
        self.store.state["repairQueue"]["routes"][0].pop("checkedSlot", None)
        self.store.state.update(owner=dict(machine="m"))
        self.store.state["repairQueue"]["slot"] = "s"
        self.director.select.side_effect = None
        self.store.conflicts = 99
        with self.assertRaisesRegex(Conflict, "repair selection needs reconciliation"):
            self.route()
