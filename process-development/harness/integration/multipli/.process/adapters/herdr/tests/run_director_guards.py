"""Check both project guard entry points against the owning Director's session count."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mailbox_fixture import ProjectMailbox, project_suite


class DirectorGuards(ProjectMailbox):
    def test_read_live_session_count(self):
        for name in ("director-guards", "director_guards.py"):
            with self.subTest(name=name):
                count = self.invoke(name, ["sessions"], {"operation": "sessions"}, {"live": 3, "cap": 3})
                self.assertEqual(count, 3)


if __name__ == "__main__":
    folder = Path(__file__).resolve().parents[1]
    Selected = project_suite(DirectorGuards, [(folder/name, ["sessions"]) for name in ("director-guards", "director_guards.py")])
    unittest.main(defaultTest="Selected")
