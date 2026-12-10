"""review_repair: published train records, the repair inventory slot and the routes it saves."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import review_repair as rr
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import read_plan, save_bytes
from test_effects import MemoryStore

SLOT = "o/r/review-repair/2026-12-09T09:00"
HEAD = "a" * 40


class FlakyStore(MemoryStore):
    def __init__(self):
        super().__init__()
        self.conflicts = 0

    def append(self, base, state):
        if self.conflicts:
            self.conflicts -= 1
            raise Conflict()
        return super().append(base, state)


class RepairRecordTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)

    def test_a_train_publication_or_a_confirmed_empty_train_is_the_only_record_that_can_authorize_repair(self):
        record = dict(train="train/x", head=HEAD, included=[], dropped=[dict(pr=4, head=HEAD, reason="conflict", run="run1")])
        digest = save_bytes(self.storage, canonical(record))
        found = rr.repair_record(self.storage, dict(publication=dict(record=digest, branch="train/x", head=HEAD)))
        self.assertEqual(found, (digest, record))
        with self.assertRaisesRegex(Refused, "differs from its publication"):
            rr.repair_record(self.storage, dict(publication=dict(record=digest, branch="train/x", head="b" * 40)))
        self.assertIsNone(rr.repair_record(self.storage, dict(result="complete")))
        self.assertIsNone(rr.repair_record(self.storage, dict(result="empty-train")))
        assembly = save_bytes(self.storage, canonical(dict(run="run1", record=record)))
        result = dict(exit=0, pr=None, pushed=False, problems=[], dropped=[dict(pr=4, reason="conflict", issue=9, result="commented")])
        job = lambda payload: dict(result="empty-train", assembly=assembly, receipt=save_bytes(self.storage, canonical(payload)))
        digest, kept = rr.repair_record(self.storage, job(dict(record=record, result=result)))
        self.assertEqual([row["pr"] for row in kept["dropped"]], [4])
        self.assertIsNone(rr.repair_record(self.storage, job(dict(branch="train/x", prs=[]))))
        for name, bad in (("exit", dict(result, exit=1)), ("pushed", dict(result, pushed=True)), ("pr", dict(result, pr=3)),
                          ("problems", dict(result, problems=["x"]))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "unexpected empty train publication"):
                rr.repair_record(self.storage, job(dict(record=record, result=bad)))
        with self.assertRaisesRegex(Refused, "unexpected empty train publication"):
            rr.repair_record(self.storage, job(dict(record=dict(record, included=[dict(pr=1, head=HEAD)]), result=result)))
        with self.assertRaisesRegex(Refused, "did not account for every dropped PR"):
            rr.repair_record(self.storage, job(dict(record=record, result=dict(result, dropped=[]))))


class InventoryRouteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = dict(machine="m", witness=str(Path(folder.name) / "head"))
        self.store = FlakyStore()
        self.store.state.update(project="o/r", owner=dict(machine="m"), tasks={}, stages={}, actions={})
        self.pull = lambda n: dict(pr=n, head=HEAD, comments=[], reviews=[])
        self.items = {n: dict(issue=n, status="Not Ready", item="I%d" % n, pulls=[self.pull(n + 100)], comments=[]) for n in range(1, 7)}
        self.packet = dict(iteration="Iteration 5", items=list(self.items.values()), needsReview=[3])
        rr.start_slot(self.store, 1, "review-repair", SLOT, {"review-repair"})

    def material(self, n):
        return hashlib.sha256(canonical(self.items[n])).hexdigest()

    def test_each_not_ready_issue_is_routed_by_its_current_worker_assignment_or_existing_pull(self):
        state = self.store.state
        state["landedTasks"] = {"1": {}}
        state["tasks"] = {"2": dict(active="rcpt", stage="development"),
                          "3": dict(scope_evidence="e", stage="plan"), "6": dict(scope_evidence="e", stage="done")}
        state["actions"] = {"old": dict(id="old", repairPr=105, disposition="revision-required", issue=5)}
        state["stages"] = {"5/development": ["old"]}
        state["repairQueue"] = dict(epoch=1, slot="earlier", routes=[dict(issue=4, material=self.material(4), selection=dict(receipt="kept")),
                                    dict(issue=5, material=self.material(5), selection=dict(receipt="old"))])
        with patch("kit.runtime.task_recovery.assignment", return_value=dict(receipt="assigned")):
            record = rr.save_inventory(self.cfg, self.store, 1, SLOT, self.packet)
        by = {r["issue"]: r for r in record["routes"]}
        self.assertNotIn(1, by)
        self.assertEqual((by[2]["next"], by[2]["receipt"]), ("observe-current-action", "rcpt"))
        self.assertEqual((by[3]["next"], by[3]["assignment"]), ("reconcile-existing-assignment", dict(receipt="assigned")))
        self.assertEqual(by[4]["selection"], dict(receipt="kept"))
        self.assertEqual((by[4]["next"], by[4]["pulls"]), ("verify-existing-pr", [dict(pr=104, head=HEAD)]))
        self.assertNotIn("selection", by[5])
        self.assertEqual(by[6]["next"], "verify-existing-pr")
        self.assertEqual((record["state"], record["needsReview"], record["iteration"]), ("complete", [3], "Iteration 5"))
        queue = self.store.state["repairQueue"]
        self.assertEqual((queue["slot"], queue["epoch"], queue["evidence"]), (SLOT, 1, record["receipt"]))
        self.assertEqual(json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".repair-evidence"), record["receipt"]))["iteration"], "Iteration 5")
        self.assertNotIn("directorLaunch", queue)
        self.assertEqual(rr.save_inventory(self.cfg, self.store, 1, SLOT, self.packet), record)
        state = self.store.state
        state["directorLaunch"] = dict(id="d" * 64)
        self.assertFalse(rr.current_inventory(state))
        state["repairQueue"]["directorLaunch"] = "d" * 64
        self.assertTrue(rr.current_inventory(state))

    def test_a_restarted_director_saves_one_inventory_and_only_while_it_still_owns_the_project(self):
        state = self.store.state
        state["directorLaunch"] = dict(id="d" * 64)
        self.assertIsNone(rr.save_inventory(self.cfg, self.store, 1, SLOT, self.packet, on_restart=lambda live: False))
        self.assertNotIn("repairQueue", self.store.state)
        record = rr.save_inventory(self.cfg, self.store, 1, SLOT, self.packet, on_restart=lambda live: True)
        self.assertEqual(self.store.state["repairQueue"]["directorLaunch"], "d" * 64)
        self.assertEqual(len(record["routes"]), 6)
        self.assertIsNone(rr.save_inventory(self.cfg, self.store, 1, SLOT, self.packet, on_restart=lambda live: True))
        self.store.state["owner"] = dict(machine="other")
        with self.assertRaisesRegex(Refused, "repair inventory lost ownership"):
            rr.save_inventory(self.cfg, self.store, 1, SLOT, self.packet)

    def test_the_slot_is_collected_once_for_the_owning_machine_and_conflicts_are_retried_a_bounded_number_of_times(self):
        read = Mock(return_value=self.packet)
        binding = dict(slug="o/r")
        self.store.state["jobs"][SLOT]["state"] = "reserved"
        self.store.conflicts = 2
        record = rr.collect(self.cfg, self.store, 1, SLOT, binding, "2026-12-09", read_inventory=read)
        self.assertEqual(record["state"], "complete")
        read.assert_called_once_with(binding, "2026-12-09")
        self.assertEqual(rr.collect(self.cfg, self.store, 1, SLOT, binding, "2026-12-09", read_inventory=read)["state"], "complete")
        read.assert_called_once()
        with self.assertRaisesRegex(Refused, "requires the owning project and machine"):
            rr.collect(self.cfg, self.store, 1, SLOT, dict(slug="x/y"), "2026-12-09", read_inventory=read)
        self.store.state["owner"] = dict(machine="other")
        with self.assertRaisesRegex(Refused, "requires the owning project and machine"):
            rr.collect(self.cfg, self.store, 1, SLOT, binding, "2026-12-09", read_inventory=read)
        self.store.state["owner"] = dict(machine="m")
        self.store.state["jobs"][SLOT]["state"] = "reserved"
        self.store.conflicts = 99
        with self.assertRaisesRegex(Conflict, "ownership changed during inventory"):
            rr.save_inventory(self.cfg, self.store, 1, SLOT, self.packet)
