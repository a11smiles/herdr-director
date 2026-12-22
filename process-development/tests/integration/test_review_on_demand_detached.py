"""A delivery review requested on demand, through the real detached worker: `request_collection` starts
`process-broker inventory-due --now --on-demand --worker` as a process of its own, against a stub runtime (the journal and the
review queue are files; nothing else is read), and the slot it reserves is read back from the journal."""
import json
import os
import tempfile
import unittest
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import kit.runtime
from kit.runtime import check_budget, job_detach
from kit.runtime.jobs import building
from kit.runtime.scheduled_review import ScheduledReview
from review_stub_broker import JOB, Store

HEAD = "a" * 40
STUB = Path(__file__).resolve().parent / "review_stub_broker.py"


class Inline:
    def submit(self, call, *args):
        future = Future()
        future.set_result(call(*args))
        return future

    def shutdown(self, wait=True):
        pass


class DetachedWorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.kit = Path(kit.runtime.__file__).resolve().parents[1]
        entry = self.root / "stubkit/bin/process-broker"
        entry.parent.mkdir(parents=True)
        entry.write_text("#!/usr/bin/env python3\nimport os, runpy\nrunpy.run_path(os.environ['STUB_BROKER'], run_name='__main__')\n")
        entry.chmod(0o755)
        self.said = []
        for patcher in (patch("builtins.print", lambda *words, **_: self.said.append(" ".join(map(str, words)))),
                        patch("kit.runtime.kit_root", return_value=self.root / "stubkit"),
                        patch.dict(os.environ, STUB_KIT=str(self.kit), STUB_BROKER=str(STUB), STUB_JOURNAL=str(self.root / "journal.json"),
                                   STUB_QUEUE=str(self.root / "queue.json"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("STUB_REAL_WINDOW", None)

    def world(self, **settings):
        """The journal with one Task at Complete, the queue that lists it, and the broker's own service over them."""
        state = dict(project="o/r", epoch=1, owner=dict(machine="host", terminal="t1"), actions={}, stages={}, jobs={},
                     tasks={"19": dict(stage="complete", active=None, publication=dict(pr=119, head=HEAD),
                                       historyBaseline=dict(remaining={"delivery-review": 5}))})
        (self.root / "journal.json").write_text(json.dumps(dict(tip=0, state=state)))
        (self.root / "queue.json").write_text(json.dumps(dict(scanned=1, left=0, items=[dict(
            issue=19, pr=119, head=HEAD, mode="first", last=None, lastVerdict=None, findingsCount=0, legacy=False, merges=[],
            claim="free")])))
        cfg = dict(machine="host", worktree="/nowhere", witness=str(self.root / "w"), project="o/r", trainEnabled=True,
                   cache=str(self.root / "cache"))
        cfg.update(settings)
        (self.root / "broker.json").write_text(json.dumps(cfg))
        self.store = Store(self.root / "journal.json")
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            self.job = ScheduledReview(cfg, self.store, lambda: True, config=str(self.root / "broker.json"))
        self.job.prepare_row = Mock(return_value=False)
        self.job.now = lambda: datetime(2026, 12, 22, 6, 7, 20, tzinfo=timezone.utc)
        self.cfg = cfg

    def slots(self):
        return self.store.read()[1]["jobs"]

    def test_the_request_reserves_the_slot_marked_on_demand_and_the_broker_process_holds_no_budget(self):
        self.world()
        self.assertTrue(self.job.advance(Mock(), Mock()))
        ((slot, record),) = self.slots().items()
        self.assertEqual((record["job"], record.get("onDemand"), record["issues"]), (JOB, True, [19]))
        self.assertNotIn("manual", record)
        self.assertIsNone(check_budget.remaining())
        self.assertEqual(self.store.read()[1]["reviewRequests"]["19"]["made"], True)
        self.assertEqual(sorted(path.name for path in Path(self.cfg["cache"]).glob("job-tick-*.json*")), [])

    def test_a_stopped_director_leaves_no_slot_and_the_refusal_is_said(self):
        self.world()
        os.environ["STUB_REAL_WINDOW"] = "1"
        self.assertIsNone(self.job.advance(Mock(), Mock()))
        self.assertEqual(self.slots(), {})
        self.assertTrue(any("Director is stopped" in line for line in self.said), self.said)

    def test_paused_delivery_leaves_no_slot_and_the_refusal_is_said(self):
        self.world(trainEnabled=False)
        self.assertIsNone(self.job.advance(Mock(), Mock()))
        self.assertEqual(self.slots(), {})
        self.assertTrue(any("paused" in line for line in self.said), self.said)

    def test_a_job_lock_held_by_another_worker_leaves_no_slot_and_the_refusal_is_said(self):
        self.world()
        with building(job_detach.lock_path(self.cfg, JOB)) as mine:
            self.assertTrue(mine)
            self.assertIsNone(self.job.advance(Mock(), Mock()))
        self.assertEqual(self.slots(), {})
        self.assertTrue(any("refused" in line for line in self.said), self.said)


if __name__ == "__main__":
    unittest.main()
