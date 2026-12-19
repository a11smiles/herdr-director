from contextlib import nullcontext
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.analyst import assess
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.handoff import action_evidence_members
from kit.runtime.worker_receipts import action_area,issue_grant,receive
from test_effects import MemoryStore


class AnalystTests(unittest.TestCase):
    def test_signed_worker_gap_survives_restart_and_edited_scope_can_use_only_remaining_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            subprocess.run(["git","-C",root,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                            "commit","--allow-empty","-qm","fixture"],check=True)
            store=MemoryStore()
            store.state.update(owner=dict(machine="m",terminal="t1"))
            cfg=dict(witness=str(root/"head"),project="r",checkoutRoot=str(root/"workers"),machine="m",workerImage="fixture",
                     targets={"requirement-review":dict(harness="codex",role="business-analyst",model="fixture-model")})
            binding=dict(slug="r",root=tmp)
            context=dict(repository="r",requirement=dict(number=2,criteria=["Return the result."]),feature=dict(number=1),
                         tasks=[dict(number=3,state="open",criteria=["Implement the result."],dependencies=[])],questions=[],
                         size=dict(ready=True,proposedCount=1,otherIteration=[]))
            def observe(*_):
                return dict(deepcopy(context),digest=hashlib.sha256(canonical(context)).hexdigest())
            launches=[]
            def send(cfg,store,enabled,source,head,spec,command,files,action,*,writable):
                self.assertFalse(writable)
                self.assertIn("fixture-model",command)
                packet=json.loads(files["packet.json"])
                self.assertEqual(packet["context"],observe())
                if launches:
                    original,=packet["splitSources"]
                    self.assertEqual((original["receipt"],original["issue"],original["criteria"]),
                                     (launches[0],3,["Implement revision 1.","Record the count."]))
                area=action_area(cfg,action["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,action,["docker","run","fixture"])
                launches.append(action["id"])
                return "t2"
            def review(enabled=True):
                return assess(cfg,store,binding,2,lambda:enabled,lambda:(3,["t1"]),observe=observe,
                              checkout=lambda _:nullcontext(binding),send=send)
            for ordinal in range(1,6):
                context["tasks"][0]["criteria"]=[f"Implement revision {ordinal}."]
                if ordinal==1:
                    context["tasks"][0]["criteria"].append("Record the count.")
                    append=store.append
                    def crash_before_send(tip,state):
                        if any(row.get("transport")=="send-claimed" for row in state["actions"].values()):
                            raise ConnectionError("broker interrupted before send")
                        return append(tip,state)
                    with patch.object(store,"append",side_effect=crash_before_send),self.assertRaises(ConnectionError):
                        review()
                    self.assertEqual(launches,[])
                if ordinal==2:
                    context["tasks"].append(dict(number=4,state="open",criteria=["Record the count."],dependencies=[]))
                    context["size"]["proposedCount"]=2
                result=review()
                self.assertEqual(result["next"],"await-requirement-review")
                self.assertEqual(review(),result)
                receipt=result["receipt"]
                area=action_area(cfg,receipt)
                env=dict(os.environ,HC_TERMINAL_ID="t2",PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
                program=area/"grant/process-worker"
                report=dict(digest=observe()["digest"],outcomes=[dict(issue=n,results=["Return the result."]) for n in (2,3)],
                            criteria=[dict(criterion=1,expected="The result is returned.",implementation=[dict(task=3,criterion=1)],
                                           verification=[dict(task=3,criterion=1)] if ordinal>1 else [],
                                           existing=dict(implementation=[],verification=[]))],questions=[],gaps=[])
                if ordinal==1:
                    report["outcomes"][1]["results"].append("Record the count.")
                else:
                    report["outcomes"].append(dict(issue=4,results=["Record the count."]))
                    if ordinal>=3:
                        report["splitCoverage"]=[dict(receipt=launches[0],issue=3,owners=[
                            dict(outcome=1,task=3,criteria=[dict(original=1,target=1)],evidence="Task 3 returns the result."),
                            dict(outcome=2,task=4,criteria=[dict(original=2,target=1)],evidence="Task 4 records the count.")])]
                file=root/"report.json"
                file.write_text(json.dumps(report))
                subprocess.run([program,"ack"],check=True,env=env,capture_output=True)
                subprocess.run([program,"settle","approved",file],check=True,env=env,capture_output=True)
                signed=receive(cfg,store,receipt)
                self.assertIn("requirement-evidence/"+signed["assessment"],action_evidence_members(store.state))
                measured=review()
                self.assertEqual(measured["ready"],ordinal>=3,measured)
                if ordinal==1:
                    self.assertIn(dict(issue=2,criterion=1,reason="missing verification coverage"),measured["gaps"])
                    self.assertNotIn(3,[g["issue"] for g in measured["gaps"]])
                    self.assertEqual([(n["issue"],n["outcomes"]) for n in measured["notes"]],[(3,["Return the result.","Record the count."])])
                if ordinal==2:
                    self.assertEqual(measured["gaps"],[dict(issue=3,reason="missing split assignment for the original assessment")])
                self.assertEqual(review(),measured)
                self.assertEqual(len(launches),ordinal)
            # Five answered reviews of five written states leave the state written next its own five turns.
            context["tasks"][0]["criteria"]=["Changed again."]
            for turn in range(6,11):
                waiting=review()
                self.assertEqual((waiting["next"],len(launches)),("await-requirement-review",turn))
                self.assertIn(f"Requirement #2: its review {launches[-1][:12]} is out",waiting["waits"])
                store.state["actions"][launches[-1]].update(status="settled",disposition="interrupted")
            spent=review()
            self.assertEqual((spent["next"],len(launches)),("resolve-requirement-review",10))
            self.assertIn("five reviews of its present text ended without a verdict",spent["waits"])
            asked=[row for row in store.state["questions"].values() if row["action"]=="requirement-review/2"]
            self.assertEqual(len(asked),1)
            self.assertEqual(review()["next"],"resolve-requirement-review")
            self.assertEqual(len([row for row in store.state["questions"].values() if row["action"]=="requirement-review/2"]),1)
            with self.assertRaises(Refused):
                review(False)
