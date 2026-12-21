import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from kit.runtime.job_cli import _collect_due
from test_effects import MemoryStore


class PromotionSlotSurvivesDirectorRelaunch(unittest.TestCase):
    def test_a_promotion_slot_archived_by_a_relaunch_is_collected_again(self):
        """Live: stoppedJobs holds train-promotion/2026-12-09T06:30. The successor window starts after the slot instant,
        so the slot (and its train) waited for the next slot 12 hours later."""
        store = MemoryStore()
        slot = "r/train-promotion/2026-12-21T06:30:00+00:00"
        store.state["owner"] = dict(machine="m", terminal="t1")
        store.state["stoppedJobs"] = {slot: dict(job="train-promotion", slot=slot, state="reserved", epoch=1)}
        cfg = dict(project="r", machine="m", worktree="/fixture", trainEnabled=True)
        now = datetime.fromisoformat("2026-12-21T06:45:00+00:00")
        started = int(datetime.fromisoformat("2026-12-21T06:40:00+00:00").timestamp() * 1000)
        observe = Mock(return_value=dict(branch="train/2026-12-21-0130", train=None))
        policy = dict(timezone="UTC", jobs={"train-promotion": dict(group="train", times=["06:30"])})
        binding = dict(slug="r", project=dict(train=dict(readyStatus="Ready")))
        with patch("kit.runtime.job_cli.project_binding", return_value=binding), \
                patch("kit.runtime.job_cli.schedules", return_value=policy):
            rows = _collect_due(cfg, store, now, Mock(), None, job_name=None, read_questions=None, read_progress=Mock(return_value={}), read_riders=None, since=now.replace(minute=44), observe=observe,
                               director_window=lambda *_: dict(terminal="t1", sinceMs=started))
        self.assertEqual([r["slot"] for r in rows], [slot])
        observe.assert_called_once()
        with patch("kit.runtime.job_cli.project_binding", return_value=binding), \
                patch("kit.runtime.job_cli.schedules", return_value=policy):
            again = _collect_due(cfg, store, now.replace(minute=46), Mock(), None, job_name=None, read_questions=None, read_progress=Mock(return_value={}), read_riders=None, since=now, observe=observe,
                                director_window=lambda *_: dict(terminal="t1", sinceMs=started))
        self.assertEqual(observe.call_count, 1)  # complete slot is not observed again
        self.assertEqual([r["state"] for r in again], ["complete"] if again else [])


if __name__ == "__main__":
    unittest.main()
