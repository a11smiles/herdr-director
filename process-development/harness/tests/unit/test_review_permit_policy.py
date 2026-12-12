import json
from pathlib import Path
import subprocess
import sys
import unittest

from kit.runtime.dispatch import Refused,reserve
from kit.runtime.native_review_permits import consume,issue_permit
from kit.runtime.plan_history import progress
from test_effects import MemoryStore


class ReviewPermitPolicyTests(unittest.TestCase):
    def test_changing_entry_points_after_a_rejection_preserves_the_two_review_stop(self):
        from kit.runtime.dispatch import acknowledge,record_launch,settle
        from kit.runtime.reviews import record_stop
        for native_first in (True,False):
            store=MemoryStore()
            store.state["owner"]={"machine":"m","terminal":"director"}
            store.state["tasks"]={"7":{}}
            subject=dict(issue=7,operation="submit",version=0,candidate="b"*64,head="a"*40)
            worker=dict(harness="codex",model="selected",evidence="1"*64)
            for ordinal,native in enumerate((native_first,not native_first),1):
                if native:
                    receipt=consume(store,"m","r",subject,"ordinary",lambda:10,lambda:True,ordinal-1,
                                    worker=worker)["action"]
                else:
                    receipt=reserve(store.state,7,"plan","central",1)["id"]
                current=store.state
                record_launch(current,receipt,1,"worker")
                acknowledge(current,receipt,1,"worker")
                settle(current,receipt,1,"revision-required")
                if not native:
                    current["actions"][receipt]["finding"]="f"*64
                    record_stop(current,current["tasks"]["7"],current["actions"][receipt])
            changed=dict(subject,candidate="c"*64,version=1,operation="revise")
            with self.assertRaisesRegex(Refused,"stopped"):
                consume(store,"m","r",changed,"ordinary",lambda:10,lambda:True,0,worker=worker)
            if not native_first:
                with self.assertRaisesRegex(Refused,"stopped"):
                    reserve(store.state,7,"plan","switch back",1)
            else:
                self.assertEqual(store.state["tasks"]["7"]["reviewStop"]["receipt"],receipt)
            request=dict(schema=1,operation="issue-review-permit",project="r",epoch=1,subject=changed,
                         source="Recorded Director decision",reason="Verify the exact corrected plan",expires=20)
            issue_permit(store,"m","r",request,lambda:10)
            allowed=consume(store,"m","r",changed,"launch",lambda:10,lambda:True,0,worker=worker)
            self.assertEqual(store.state["actions"][allowed["action"]]["ordinal"],3)
    def test_native_worker_admission_and_budget_are_one_recoverable_reservation(self):
        from kit.runtime.dispatch import acknowledge,record_launch,settle
        from kit.runtime.broker import CapacityFull
        store=MemoryStore()
        store.state["owner"]={"machine":"m","terminal":"director"}
        subject=dict(issue=7,operation="submit",version=0,candidate="b"*64,head="a"*40)
        worker=dict(harness="copilot",model="selected",evidence="1"*64)
        def admit(capacity=None):
            return consume(store,"m","r",subject,"ordinary",lambda:10,lambda:True,3,worker=worker,capacity=capacity)
        with self.assertRaises(CapacityFull):
            admit(lambda:(1,["director"]))
        self.assertFalse(store.state.get("nativeReviewCharges"))
        receipt=admit()["action"]
        self.assertEqual(admit()["action"],receipt)
        with self.assertRaisesRegex(Refused,"prior native reviewer"):
            reserve(store.state,7,"plan","fresh session",1)
        self.assertEqual(reserve(store.state,7,"conformance","separate",1)["ordinal"],1)
        action=store.state["actions"][receipt]
        self.assertEqual((action["ordinal"],action["assignedAgent"]), (4,{"harness":"copilot","model":"selected"}))
        record_launch(store.state,receipt,1,"reviewer")
        acknowledge(store.state,receipt,1,"reviewer")
        settle(store.state,receipt,1,"approved")
        self.assertEqual(admit()["action"],receipt)
        self.assertEqual(reserve(store.state,7,"plan","next",1)["ordinal"],5)
    def test_native_plan_charge_survives_context_reload_and_reports_incomplete_history(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m")
        subject=dict(issue=7,operation="submit",version=0,candidate="b"*64,head="a"*40)
        consume(store,"m","r",subject,"ordinary",lambda:10,lambda:True,0)
        report=progress(store.read()[1],7)
        self.assertEqual(report["turnsUsed"],1)
        self.assertFalse(report["completeHistory"])

    def test_hook_leaves_unrelated_commands_alone_and_refuses_invalid_review_input(self):
        root=Path(__file__).resolve().parents[2]
        for directory in (root/"kit",root/"integration/multipli/.process"):
            hook=directory/"adapters/claude/hooks/review-limit.py"
            for raw,code in ((json.dumps(dict(tool_input=dict(command="git status"))),0),("{",2)):
                result=subprocess.run([sys.executable,"-IB",hook],input=raw,capture_output=True,text=True)
                self.assertEqual(result.returncode,code,result.stderr)

    def test_native_launch_spends_the_same_fifth_turn_reserved_by_the_shared_dispatcher(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m")
        subject=dict(issue=7,operation="conform",version=3,candidate="b"*64,head="a"*40)
        request=dict(schema=1,operation="issue-review-permit",project="r",epoch=1,subject=subject,
                     source="Recorded Director decision",reason="Verify the corrected output",expires=20)
        def admit(phase,used):
            return consume(store,"m","r",subject,phase,lambda:10,lambda:True,used)
        issue_permit(store,"m","r",request,lambda:10)
        self.assertEqual(admit("hook",4)["status"],"checked")
        self.assertFalse(store.state.get("nativeReviewCharges"))
        self.assertEqual(admit("launch",4)["status"],"spent")
        self.assertEqual(issue_permit(store,"m","r",request,lambda:10)["status"],"spent")
        with self.assertRaisesRegex(Refused,"stage limit"):
            reserve(store.state,7,"conformance","new caller",1)
        self.assertEqual(reserve(store.state,7,"qa","independent stage",1)["ordinal"],1)
