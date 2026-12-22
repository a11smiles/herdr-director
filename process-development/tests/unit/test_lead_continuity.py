"""A Task's lead keeps its one seat while the process runs a step for that Task: no second lead is launched."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import tempfile
import unittest


class OneLead(unittest.TestCase):
    def test_a_fresh_task_walked_from_its_start_to_its_delivery_review_has_one_lead_session_ever(self):
        from liveness_world import FRESH, FreshWorld
        with tempfile.TemporaryDirectory() as root:
            world = FreshWorld(root)
            with world.installed():
                _, failed = world.walk(40)
                _, state = world.store.read()
        leads = [row for row in state["actions"].values() if row["stage"] == "issue-team" and row["issue"] == FRESH]
        self.assertEqual(failed, [])
        self.assertEqual([(row["status"], row["disposition"]) for row in leads], [("settled", "awaits-delivery-review")])


if __name__ == "__main__":
    unittest.main()
