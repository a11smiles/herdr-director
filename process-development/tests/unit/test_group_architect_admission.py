import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from kit.runtime.broker import Broker
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class ConcurrentStore(MemoryStore):
    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()

    def append(self, tip, state):
        with self.lock:
            return super().append(tip, state)


class GroupArchitectAdmissionTests(unittest.TestCase):
    def test_three_architects_share_one_admission_round_before_delivery(self):
        store = ConcurrentStore()
        store.tip = 1
        for issue in (1, 2, 3):
            begin_task(store.state, issue, [f"Deliver file {issue}"])
            store.state["tasks"][str(issue)].update(startGroup="group", slotEpoch=1,
                resources=dict(files=[str(issue)], sql=False, heavy=False))
        measured = threading.Barrier(3, timeout=5)
        working = threading.Barrier(3, timeout=5)
        def native_checks(state, issue):
            measured.wait()
            return dict(policy="launch-rules", writeFiles=[f"/repo/{issue}"], hotFiles=[])
        def launch(action):
            working.wait()
            return f"t{action['issue']}"
        broker = Broker("r", store, Mock(), {"refinement": launch}, clock=lambda: 100,
                        check_iteration=Mock(), project_admission=native_checks)
        def dispatch(issue):
            request = dict(schema=1, operation="dispatch", project="r", issue=issue,
                           stage="refinement", cause=f"director/{issue}", epoch=1,
                           expires=160, target="refinement")
            return broker.apply(request, "signed")
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(dispatch, (1, 2, 3)))
        self.assertCountEqual([row["terminal"] for row in results], ["t1", "t2", "t3"])
        self.assertEqual(broker.check_iteration.call_count, 3)
