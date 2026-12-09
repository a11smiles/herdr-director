import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.governor import decide_case
from kit.runtime.governor_delivery import deliver_branches
from kit.runtime.worker_receipts import action_area
from kit.runtime.workflow import authorize_stage,begin_task
from test_effects import MemoryStore


class GovernorDeliveryTests(unittest.TestCase):
    def test_another_machine_cannot_deliver_the_owners_ruling(self):
        state = dict(owner=dict(machine="owner"), governorCases={"dispute": "receipt"})
        with patch("kit.runtime.governor_delivery.action_area") as grants:
            deliver_branches(dict(machine="other"), state, Mock())
        grants.assert_not_called()

    def test_worker_reads_only_its_measured_branch_without_another_development_turn(self):
        for status,already_active in ((0,True),(1,False)):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                store=MemoryStore()
                store.state["owner"]=dict(machine="m",terminal="t1")
                begin_task(store.state,1,["Keep the first signal."])
                task=store.state["tasks"]["1"]
                task.update(stage="development",approvedPlan="approved")
                if already_active:
                    action=authorize_stage(store.state,1,"development",1)
                spec=dict(check="nested-signal-exit",subject="a"*64,branches={"pass":"retain","fail":"implement"})
                packet=dict(project="r",issue=1,action="signal-dispute",risk="low",category="implementation",
                    measurement=hashlib.sha256(b"facts").hexdigest(),evidence="facts",criteria=task["criteria"],
                    options=["measure-nested-signal-exit","retain","implement"],nextActors=["developer"],conditional=spec)
                outcome="fail" if status else "pass"
                def evaluate(case):
                    observation=dict(check=spec["check"],subject=spec["subject"],result=outcome,
                                     runs=[dict(completed=True,status=0),dict(completed=True,status=status)])
                    ruling=dict(case,actor="codex-governor",model="gpt-6.2-astra",choice=packet["options"][0],
                                criterion=task["criteria"][0],nextActor="developer",closure="First exit code is preserved.",
                                indeterminate=False,observation=observation)
                    return dict(ruling=ruling,signature="fixture")
                cfg=dict(machine="m",project="r",governorEvidence=str(root/"governor"),checkoutRoot=str(root/"workers"),
                         targets=dict(development=dict(role="developer")))
                trust=Mock()
                decide_case(store,"m",1,packet,trust,cfg["governorEvidence"],evaluate)
                if not already_active:
                    action=authorize_stage(store.state,1,"development",1)
                grant=action_area(cfg,action["id"])/"grant"
                grant.mkdir(parents=True)
                (grant/"assignment.json").write_text(json.dumps(dict(cause=action["id"],issue=1)))
                def read():
                    cmd=Path(__file__).resolve().parents[2]/"kit/bin/process-worker"
                    return json.loads(subprocess.check_output([cmd,"rulings"],env=dict(os.environ,PROCESS_WORKER_GRANT=str(grant))))
                current=store.state["tasks"]["1"]
                current["approvedPlan"]="replaced"
                deliver_branches(cfg,store.state,trust)
                self.assertEqual(read(),[])
                current["approvedPlan"]="approved"
                for _ in range(2):
                    deliver_branches(cfg,store.state,trust)
                result,=read()
                self.assertEqual((result["outcome"],result["choice"],result["receipt"]),(outcome,spec["branches"][outcome],action["id"]))
                self.assertEqual(len(store.state["stages"]["1/development"]),1)
