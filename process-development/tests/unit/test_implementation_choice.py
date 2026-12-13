import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import acknowledge,reserve,settle,Refused
from kit.runtime.directions import record_direction
from kit.runtime.implementation_choice import choice_packet,handle_choices
from kit.runtime.worker_receipts import action_area,issue_grant
from kit.runtime.workflow import begin_task,authorize_stage
from test_effects import MemoryStore


class ImplementationChoiceTests(unittest.TestCase):
    def test_signed_worker_choice_returns_the_existing_stages_decision_and_replays_after_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="t1")
            begin_task(store.state,11,["Reuse the existing verified receipt."])
            task=store.state["tasks"]["11"]
            task.update(stage="development",approvedPlan="a"*64)
            action=authorize_stage(store.state,11,"development",1)
            acknowledge(store.state,action["id"],1,"t2")
            cfg=dict(project="r",machine="m",checkoutRoot=str(root/"workers"),workerImage="image",
                     witness=str(root/"head"),governorEvidence=str(root/"governor"),targets={"development":{"role":"developer"}},
                     taskSources={"11":dict(revision="b"*40,repository=tmp)})
            area=action_area(cfg,action["id"])
            area.mkdir(parents=True)
            issue_grant(cfg,action,["docker","run","image"],base="b"*40,criteria=task["criteria"])
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
            path=root/"options.json"
            proposal=dict(criterion=task["criteria"][0],options=["reuse","repeat"])
            path.write_text(json.dumps(proposal))
            with self.assertRaises(Refused):
                choice_packet(cfg,store.state,action,dict(proposal,evidence="invented evidence"))
            def calculate(packet):
                self.assertNotIn("repeat",packet["evidence"])
                self.assertIn(cfg["taskSources"]["11"]["revision"],packet["evidence"])
                return dict(ruling=dict(packet,choice="reuse",criterion=proposal["criterion"],nextActor="developer",
                    closure="Cite the receipt.",impact="low",impactEvidence=proposal["criterion"],decidingEvidence=proposal["criterion"],
                    actor="codex-governor",model="gpt-6.2-astra",indeterminate=False),signature="fixture")
            model=Mock(side_effect=calculate)
            handle_choices(cfg,store,Mock(),model)
            model.assert_not_called()
            cmd=area/"grant/process-worker"
            with subprocess.Popen([cmd,"choice",path],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as cli:
                try:
                    for _ in range(100):
                        if list((area/"outbox").glob("choice-*.json")):
                            break
                        time.sleep(.02)
                    handle_choices(cfg,store,Mock(),model)
                    output,error=cli.communicate(timeout=4)
                    self.assertEqual(cli.returncode,0,error)
                finally:
                    if cli.poll() is None:
                        cli.kill()
            result=json.loads(output)
            self.assertEqual((result["route"],result["choice"],result["receipt"]),("implement","reuse",action["id"]))
            handle_choices(cfg,store,Mock(),model)
            digest=next((area/"outbox").glob("choice-*.json")).stem.removeprefix("choice-")
            replay=subprocess.check_output([cmd,"decision",digest],env=env,text=True)
            self.assertEqual(json.loads(replay),result)
            model.assert_called_once()
            self.assertEqual(store.state["tasks"]["11"]["active"],action["id"])
            # A later worker with the same facts may recover the original choice under its own grant.
            settle(store.state,action["id"],1,"revision-required")
            successor=reserve(store.state,11,"development","verified-correction",1,approved_correction=True)
            store.state["tasks"]["11"]["active"]=successor["id"]
            acknowledge(store.state,successor["id"],1,"t3")
            new_area=action_area(cfg,successor["id"])
            new_area.mkdir()
            issue_grant(cfg,successor,["docker","run","image"],base="b"*40,criteria=task["criteria"])
            new_env=dict(env,PROCESS_WORKER_GRANT=str(new_area/"grant"),PROCESS_WORKER_OUTBOX=str(new_area/"outbox"))
            with subprocess.Popen([new_area/"grant/process-worker","choice",path],env=new_env,stdout=subprocess.PIPE,text=True) as cli:
                try:
                    for _ in range(100):
                        if list((new_area/"outbox").glob("choice-*.json")):
                            break
                        time.sleep(.02)
                    handle_choices(cfg,store,Mock(),model)
                    recovered=json.loads(cli.communicate(timeout=4)[0])
                    self.assertEqual(recovered,dict(result,receipt=successor["id"]))
                finally:
                    if cli.poll() is None:
                        cli.kill()
            model.assert_called_once()
            # A crash after the signed result was written can leave the original reservation unsettled.
            case_id=next(iter(store.state["governorCases"].values()))
            governor_action=store.state["actions"][case_id]
            governor_action.update(status="reserved")
            governor_action.pop("evidence")
            governor_action.pop("disposition")
            (new_area/"grant"/("choice-"+digest+".json")).unlink()
            handle_choices(cfg,store,Mock(),model)
            self.assertEqual(store.state["actions"][case_id]["status"],"settled")
            self.assertEqual(json.loads((new_area/"grant"/("choice-"+digest+".json")).read_bytes())["choice"],"reuse")
            model.assert_called_once()
            instruction="Use the certified source for this decision."
            recorded=record_direction(cfg,store,dict(instruction=instruction,
                source="recorded owner instruction",scope=dict(issue=11,action="implementation/"+successor["id"]),
                supersedes=None))
            handle_choices(cfg,store,Mock(),model)
            self.assertEqual(model.call_count,2)
            self.assertIn(instruction,model.call_args.args[0]["evidence"])
            handle_choices(cfg,store,Mock(),model)
            self.assertEqual(model.call_count,2)
            updated=json.loads(subprocess.check_output([new_area/"grant/process-worker","decision",digest],env=new_env,text=True))
            self.assertEqual(updated["directions"],[recorded["id"]])
