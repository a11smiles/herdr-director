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
    def test_conflicting_sibling_claim_is_remeasured_before_any_worker_launch(self):
        from kit.runtime.admission import LaunchHeld
        store = MemoryStore()
        store.tip = 1
        for issue in (1, 2):
            begin_task(store.state, issue, ["Deliver the update"])
            store.state["tasks"][str(issue)].update(startGroup="group", slotEpoch=1)
        def measure(state, issue):
            claim = dict(policy="launch-rules", writeFiles=["/repo/shared"], hotFiles=[])
            if state["tasks"]["2"].get("launchAdmission"):
                raise LaunchHeld("overlapping write scope")
            tip, sibling = store.read()
            sibling["tasks"]["2"]["launchAdmission"] = claim
            store.append(tip, sibling)
            return claim
        send = Mock()
        broker = Broker("r", store, Mock(), {"refinement": send}, clock=lambda: 100,
                        project_admission=measure)
        with self.assertRaisesRegex(LaunchHeld, "overlapping write scope"):
            broker.apply(dict(schema=1, operation="dispatch", project="r", issue=1, epoch=1,
                              stage="refinement", target="refinement", expires=160, cause="director/1"), "signed")
        send.assert_not_called()

    def test_three_architects_share_one_admission_round_before_delivery(self):
        from kit.runtime.effects import team_request
        store = ConcurrentStore()
        store.tip = 1
        for issue in (1, 2, 3):
            begin_task(store.state, issue, [f"Deliver file {issue}"])
            store.state["tasks"][str(issue)].update(startGroup="group", slotEpoch=1,
                resources=dict(files=[str(issue)], sql=False, heavy=False))
            lead=f"lead-{issue}"
            store.state.setdefault("issueTeams",{})[str(issue)]=lead
            store.state["actions"][lead]=dict(id=lead,epoch=1,issue=issue,stage="issue-team",
                                              terminal=f"architect-{issue}",status="acknowledged")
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
            token=team_request.set(dict(lead=f"lead-{issue}",nonce=str(issue),selfStage="refinement"))
            try:
                return broker.apply(request, "signed")
            finally:
                team_request.reset(token)
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(dispatch, (1, 2, 3)))
        self.assertCountEqual([row["terminal"] for row in results], ["t1", "t2", "t3"])
        self.assertEqual(broker.check_iteration.call_count, 3)
