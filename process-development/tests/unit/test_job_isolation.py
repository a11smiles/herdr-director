import io
import unittest
from contextlib import redirect_stderr
from datetime import datetime
from unittest.mock import Mock, patch

from kit.runtime.job_cli import collect_due
from test_effects import MemoryStore


class JobIsolationTests(unittest.TestCase):
    def test_a_job_that_raises_never_stops_the_jobs_after_it_and_the_tick_still_fails(self):
        store = MemoryStore()
        store.state["owner"] = dict(machine="m", terminal="t1")
        cfg = dict(project="r", machine="m", worktree="/fixture", trainEnabled=True)
        when = datetime.fromisoformat("2026-12-07T19:17:00+00:00")
        policy = dict(timezone="UTC", jobs={"train-build": dict(group="train", minutes=[17]),
                                            "completed-work-review": dict(group="train", minutes=[17])})
        window = Mock(return_value=dict(terminal="t1", sinceMs=int(when.replace(minute=0).timestamp() * 1000)))
        ran = []
        def collect(cfg, store, state, binding, job, slot, now, **options):
            ran.append(job)
            if job == "completed-work-review":
                raise AttributeError("get")
            return dict(job=job, slot=slot)
        with patch("kit.runtime.job_cli.project_binding", return_value=dict(slug="r")), \
                patch("kit.runtime.job_cli.schedules", return_value=policy), \
                patch("kit.runtime.job_cli.collect_job", collect), redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(AttributeError):
                collect_due(cfg, store, when, Mock(), since=when.replace(minute=0), director_window=window)
        self.assertEqual(sorted(ran), ["completed-work-review", "train-build"])
        self.assertIn("Scheduled completed-work-review pending", err.getvalue())


if __name__ == "__main__":
    unittest.main()
