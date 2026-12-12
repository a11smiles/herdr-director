"""Check both project Herdr entry points using the assigned worker's receipt."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mailbox_fixture import ProjectMailbox, project_suite


class HerdrAdapter(ProjectMailbox):
    def test_worker_liveness_comes_from_its_own_receipt(self):
        receipt = "a" * 64
        for name in ("herdr-adapter", "herdr-adapter.py"):
            with self.subTest(name=name):
                result = self.invoke(name, ["alive", "--pane", receipt], {"operation": "session", "id": receipt},
                                     {"herdr": "live"})
                self.assertEqual(result, {"paneId": receipt, "alive": True})


if __name__ == "__main__":
    folder = Path(__file__).resolve().parents[1]
    Selected = project_suite(HerdrAdapter, [(folder/name, ["alive", "--pane", "a"*64])
                                            for name in ("herdr-adapter", "herdr-adapter.py")])
    unittest.main(defaultTest="Selected")
