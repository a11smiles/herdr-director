"""The result file of a detached check: an on-demand request leaves none behind, and the cache sweeps what any check left."""
import datetime
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import job_detach
from test_effects import MemoryStore

AT = datetime.datetime(2026, 12, 22, 6, 7, 20, tzinfo=datetime.timezone.utc)
JOB = "completed-work-review"


def request(on_demand=True):
    return SimpleNamespace(job=JOB, now=True, on_demand=on_demand, since_ms=None, slot=None, worker=None, config="c")


class ResultFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name)
        self.store = MemoryStore()
        self.store.state.update(project="o/r", jobs={})
        self.rt = SimpleNamespace(cfg=dict(cache=str(self.cache)), store=self.store)

    def left(self):
        return sorted(path.name for path in self.cache.iterdir() if path.name.startswith("job-tick-") and not path.name.endswith(".lock"))

    def late_worker(self, argv):
        """The worker of a request, as it runs after the caller has left: it collects and ends, writing where it was told."""
        mine = SimpleNamespace(job=JOB, now=True, on_demand=True, since_ms=None, slot=None, config="c",
                               worker=Path(argv[argv.index("--worker") + 1]))
        job_detach.work(self.rt, mine, lambda failed: [dict(slot="s", started=True)])

    def test_the_result_of_a_request_that_ran_longer_than_the_wait_is_not_left_in_the_cache(self):
        seen = []
        job_detach.answer(self.rt, request(), ["x"], spawn=lambda argv, log: seen.append(argv) or Mock(poll=Mock(return_value=None)),
                          wait=0, now=AT)
        self.late_worker(seen[0])
        self.assertEqual(self.left(), [])

    def test_the_result_of_a_request_answered_in_time_is_read_and_removed(self):
        def spawn(argv, log):
            self.late_worker(argv)
            return Mock(poll=Mock(return_value=0))
        rows = job_detach.answer(self.rt, request(), ["x"], spawn=spawn, wait=20, now=AT)
        self.assertEqual(rows, [dict(slot="s", started=True)])
        self.assertEqual(self.left(), [])

    def test_results_a_day_old_are_swept_and_the_locks_and_the_fresh_ones_are_kept(self):
        old = time.time() - 2 * 86400
        for name in ("job-tick-completed-work-review-aaa.json", "job-tick-train-build-bbb.json.waiting"):
            (self.cache / name).write_text("{}")
            os.utime(self.cache / name, (old, old))
        (self.cache / "job-tick-train-build.lock").write_text("")
        os.utime(self.cache / "job-tick-train-build.lock", (old, old))
        (self.cache / "job-tick-train-build-ccc.json").write_text("{}")
        job_detach.answer(self.rt, request(False), ["x"], spawn=lambda argv, log: Mock(poll=Mock(return_value=None)), wait=0, now=AT)
        self.assertEqual(sorted(path.name for path in self.cache.iterdir() if path.name.startswith("job-tick-")),
                         ["job-tick-train-build-ccc.json", "job-tick-train-build.lock"])


if __name__ == "__main__":
    unittest.main()
