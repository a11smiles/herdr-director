import unittest

from kit.runtime import review_repair


class RepairAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.pr = dict(pr=440, head="a" * 40)
        self.rejection = dict(record="b" * 64, train="train/2026-12-09-0130",
                              drop=dict(self.pr, reason="conflict", files=["model.md"]))
        self.state = dict(epoch=7, repairQueue=dict(epoch=7, routes=[
            dict(issue=413, next="verify-existing-pr", pulls=[self.pr], trainRejection=self.rejection)]))
        self.observation = dict(self.pr, issue=413, next="resume-existing-pr")

    def test_confirmed_drop_is_assigned_only_to_the_owning_issue_and_revision(self):
        self.assertEqual(review_repair.rejection_for_assignment(self.state, self.observation), self.rejection)
        for change in (dict(issue=414), dict(head="c" * 40), dict(pr=441)):
            with self.subTest(change=change):
                self.assertIsNone(review_repair.rejection_for_assignment(self.state, dict(self.observation, **change)))

    def test_old_director_epoch_cannot_assign_the_previous_owners_repair(self):
        self.state["epoch"] += 1
        self.assertIsNone(review_repair.rejection_for_assignment(self.state, self.observation))


class RepairAdmissionTests(unittest.TestCase):
    def setUp(self):
        from kit.runtime.dispatch import new_state
        self.state = new_state("r")
        self.observation = dict(next="resume-existing-pr", issue=413, pr=440, head="a"*40)
        self.rejection = dict(record="b"*64, drop=dict(pr=440, head="a"*40, reason="conflict", files=["m.md"]))
        self.state.update(epoch=1, migrationInventory={"413":self.observation}, repairQueue=dict(epoch=1, routes=[
            dict(issue=413, next="verify-existing-pr", trainRejection=self.rejection)]))

    def test_repeated_delivery_uses_the_same_turn_and_an_unrelated_rejection_opens_none(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.review_repair import admit_repair
        with self.assertRaises(Refused):
            admit_repair(self.state, 413, dict(self.rejection, record="c"*64), 1)
        self.assertEqual(self.state["actions"], {})
        first = admit_repair(self.state, 413, self.rejection, 1)
        self.assertEqual(admit_repair(self.state, 413, self.rejection, 1)["id"], first["id"])
        self.assertEqual(self.state["stages"]["413/development"], [first["id"]])
        self.assertEqual(first["inputHead"], self.observation["head"])
        # A retry after another build supplies a newer record but resumes the original pending repair.
        later = dict(self.rejection, record="e"*64)
        self.state["repairQueue"]["routes"][0]["trainRejection"] = later
        for supplied in (self.rejection, later):
            resumed = admit_repair(self.state, 413, supplied, 1)
            self.assertEqual((resumed["id"], resumed["trainRejection"]), (first["id"], self.rejection))
        self.assertEqual(len(self.state["actions"]), 1)

    def test_verified_repair_settles_without_restarting_the_legacy_task(self):
        from unittest.mock import Mock
        from kit.runtime.broker import Broker
        from kit.runtime.dispatch import record_launch, acknowledge
        from test_effects import MemoryStore
        store = MemoryStore()
        action = review_repair.admit_repair(self.state, 413, self.rejection, 1)
        record_launch(self.state, action["id"], 1, "worker")
        acknowledge(self.state, action["id"], 1, "worker")
        store.append(0, self.state)
        verified = Mock()
        broker = Broker("r", store, Mock(), {}, clock=lambda:10, verify_head=verified)
        result = broker.apply(dict(schema=1, operation="settle", project="r", epoch=1, expires=60,
                                   issue=413, stage="development", cause=action["id"], target="approved",
                                   head="d"*40), "sig")
        verified.assert_called_once()
        self.assertEqual((result["status"], result["head"]), ("settled", "d"*40))
        self.assertNotIn("413", store.state.get("tasks", {}))
