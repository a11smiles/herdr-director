import unittest
from unittest.mock import patch

from kit.runtime.task_recovery import assignment


class RecoveryAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.task = dict(stage="development", active=None)
        self.state = dict(tasks={"413": self.task}, actions={}, stages={})

    def current(self):
        return assignment(self.state, "413", self.task)

    def test_a_dispatch_hold_preserves_the_running_workers_ownership(self):
        self.state["directions"] = {"hold": dict(id="hold", scope="project", order=1,
                                               supersedes=None, effect="hold-dispatch")}
        self.task["active"] = "developer"
        self.state["actions"]["developer"] = dict(status="acknowledged", terminal="t3")
        active = self.current()
        self.assertEqual((active["owner"], active["next"]), ("t3", "verify-worker-receipt"))
        self.task["active"] = None
        waiting = self.current()
        self.assertEqual((waiting["owner"], waiting["next"]), ("director", "observe-owner-release"))
        self.assertNotEqual(waiting["source"], active["source"])

    def test_recovering_development_tracks_the_specific_interrupted_worker(self):
        self.task.update(stage="recover-development", interruptedWorker="first-worker")
        first = self.current()
        self.assertEqual((first["issue"], first["next"]), (413, "recover-development"))
        self.task["interruptedWorker"] = "second-worker"
        self.assertNotEqual(self.current()["source"], first["source"])

    def test_publication_recovery_tracks_the_current_head_and_qa_receipt(self):
        self.task.update(stage="publish-task-pr", publication=dict(head="a" * 40),
                         prReceipt="pr", qaReceipt="qa")
        published = self.current()
        self.assertEqual(published["next"], "verify-publish-task-pr")
        self.state["tasks"]["414"] = dict(stage="plan")
        self.assertEqual(self.current()["source"], published["source"])
        self.task["publication"]["head"] = "b" * 40
        new_head = self.current()
        self.assertNotEqual(new_head["source"], published["source"])
        self.task["qaReceipt"] = "new-qa"
        self.assertNotEqual(self.current()["source"], new_head["source"])

    def test_a_recorded_stop_names_its_own_next_step_unless_dispatch_is_the_answer(self):
        self.state["directions"] = {}
        with patch("kit.runtime.task_recovery.stop_guidance",return_value=dict(next="inspect-pr-link",receipt="r",candidate="c")):
            stopped = self.current()
            self.assertEqual((stopped["next"],stopped["owner"]),("inspect-pr-link","director"))
        with patch("kit.runtime.task_recovery.stop_guidance",return_value=dict(next="dispatch-approved-candidate")):
            self.assertEqual(self.current()["next"],"dispatch")
