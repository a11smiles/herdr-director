import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import acknowledge
from kit.runtime.implementation_choice import handle_choices,proposal_problem
from kit.runtime.worker_receipts import action_area,issue_grant
from kit.runtime.workflow import begin_task,authorize_stage
from test_effects import MemoryStore


def assigned(root):
    """A developer turn with its grant, as a worker holds it."""
    store=MemoryStore()
    store.state["owner"]=dict(machine="m",terminal="t1")
    begin_task(store.state,11,["Reuse the existing verified receipt."])
    task=store.state["tasks"]["11"]
    task.update(stage="development",approvedPlan="a"*64)
    action=authorize_stage(store.state,11,"development",1)
    acknowledge(store.state,action["id"],1,"t2")
    cfg=dict(project="r",machine="m",checkoutRoot=str(root/"workers"),workerImage="image",witness=str(root/"head"),
             governorEvidence=str(root/"governor"),targets={"development":{"role":"developer"}},
             taskSources={"11":dict(revision="b"*40,repository=str(root))})
    area=action_area(cfg,action["id"])
    area.mkdir(parents=True)
    issue_grant(cfg,action,["docker","run","image"],base="b"*40,criteria=task["criteria"])
    env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
    return store,cfg,task,area,env


class ChoiceRefusalTests(unittest.TestCase):
    def test_each_limit_is_named_in_words_the_worker_can_correct(self):
        criteria=["Reuse the existing verified receipt."]
        said=lambda options,criterion=criteria[0]:proposal_problem(criterion,options,criteria)
        self.assertIsNone(said(["reuse","repeat"]))
        self.assertIn("written criteria",said(["reuse","repeat"],"Another criterion."))
        self.assertEqual(said(["only one"]),"a choice has 2 to 4 options")
        self.assertEqual(said(["a","b","c","d","e"]),"a choice has 2 to 4 options")
        self.assertIn("option 2 has 473 characters and the limit is 300",said(["short","x"*473]))
        self.assertIn("option 1 must be text",said([" padded","b"]))
        self.assertEqual(said(["same","same"]),"the options must differ from one another")

    def test_the_worker_command_refuses_an_overlong_option_before_it_signs_anything(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,_,task,area,env=assigned(root)
            path=root/"options.json"
            path.write_text(json.dumps(dict(criterion=task["criteria"][0],options=["short","x"*336])))
            reply=subprocess.run([area/"grant/process-worker","choice",path],env=env,capture_output=True,text=True,timeout=30)
            self.assertNotEqual(reply.returncode,0)
            self.assertIn("option 2 has 336 characters and the limit is 300",reply.stderr)
            self.assertEqual(list((area/"outbox").glob("choice-*")),[])

    def test_a_refused_proposal_is_answered_with_its_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store,cfg,_,area,env=assigned(root)
            path=root/"options.json"
            path.write_text(json.dumps(dict(criterion="A criterion the Task does not have.",options=["reuse","repeat"])))
            model=Mock()
            with subprocess.Popen([area/"grant/process-worker","choice",path],env=env,stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE,text=True) as cli:
                try:
                    for _ in range(200):
                        if list((area/"outbox").glob("choice-*.json")):
                            break
                        time.sleep(.02)
                    handle_choices(cfg,store,Mock(),model)
                    output,error=cli.communicate(timeout=10)
                finally:
                    if cli.poll() is None:
                        cli.kill()
            result=json.loads(output)
            self.assertEqual(result["route"],"refused",error)
            self.assertEqual(result["reason"],"The proposal was refused: the criterion is not one of this Task's written "
                             "criteria, copied exactly.")
            model.assert_not_called()


if __name__=="__main__":
    unittest.main()
