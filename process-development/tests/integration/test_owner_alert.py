"""Open, answer and release an Alert on a private Herdr server through the installed helper."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock

from kit.runtime.alerts import advance_question, queue_question
from kit.runtime.dispatch import new_state,acknowledge
from kit.runtime.workflow import begin_task,authorize_stage
from kit.runtime.worker_receipts import issue_grant,action_area
from kit.runtime.implementation_choice import handle_choices
from kit.runtime.machine_capacity import reservations
from kit.runtime.plans import read_plan


class OwnerAlertTests(unittest.TestCase):
    def test_one_real_alert_survives_restart_and_keeps_the_answer_private(self):
        source = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT") or "/tmp",prefix="owner-alert-") as tmp:
            root = Path(tmp)
            env = dict(os.environ,HOME=tmp,HC_SESSION="owner-alert",HC_SOCKET=str(root/"hc"))
            env.pop("HC_TERMINAL_ID",None)
            for var in ("XDG_RUNTIME_DIR","XDG_CONFIG_HOME","XDG_STATE_HOME","XDG_DATA_HOME","XDG_CACHE_HOME"):
                directory = root/var
                directory.mkdir(mode=0o700)
                env[var] = str(directory)
            def run(args,**kw):
                return subprocess.run(args,env=env,**kw)
            def hc(*args):
                return run(["hc",*args],capture_output=True,text=True,check=True,timeout=15).stdout
            folder = root/"installed/director/bin"
            folder.mkdir(parents=True)
            helper = folder/"director-ask"
            helper.write_bytes((source/"director/bin/director-ask").read_bytes())
            helper.chmod(0o755)
            class Store:
                def read(self):
                    return self.tip,copy.deepcopy(self.state)
                def append(self,tip,state):
                    if tip != self.tip:
                        raise AssertionError("unexpected concurrent write")
                    self.tip += 1
                    self.state = copy.deepcopy(state)
            store = Store()
            store.state = new_state("r")
            store.tip = 1
            cfg = dict(machine="m",project="r",worktree=tmp,witness=str(root/"head"),installedHerdr=str(root/"installed"))
            try:
                launch = source/"director/bin/director-session"
                result = run([launch,"--cwd",tmp,"--name","fixture","--","/bin/sleep","60"],
                             text=True,capture_output=True,check=True,timeout=15)
                owner = json.loads(result.stdout)["address"]
                store.state.update(owner=dict(machine="m",terminal=owner),epoch=1)
                candidate, receipt = "a"*64, "b"*64
                store.state["tasks"] = {"7":dict(stage="plan",candidatePlan=candidate,reviewRoute="owner",
                    adjudicatedCandidate=candidate,reviewStop=dict(stage="plan",receipt=receipt))}
                case = dict(project="r",issue=7,action=f"review/plan/{receipt}/{candidate}",measurement="digest",
                            criteria=["AC1"],evidence="fixture facts",
                            options=["review-corrected-candidate","return-for-correction"],risk="high",category="implementation")
                ruling = dict(route="owner")
                self.assertIsNone(queue_question(cfg,store,1,dict(case,category="product"),ruling))
                key = queue_question(cfg,store,1,case,ruling)
                self.assertEqual(queue_question(cfg,store,1,case,ruling),key)
                item = advance_question(cfg,store,key,run)
                self.assertEqual(item["state"],"open")
                self.assertEqual(store.state["questions"][key]["terminal"], item["terminal"])
                self.assertNotIn(key, reservations(store.state, "m"), "an Alert must not occupy an issue slot")
                self.assertEqual(advance_question(cfg,store,key,run),item)
                for _ in range(80):
                    if "Type a number" in hc("read",item["terminal"]):
                        break
                    time.sleep(0.1)
                else:
                    self.fail("question never appeared in the isolated terminal")
                hc("keys",item["terminal"],"1")
                for _ in range(80):
                    answer = advance_question(cfg,store,key,run)
                    if answer["state"] == "answered":
                        break
                    time.sleep(0.1)
                self.assertEqual(answer["state"],"answered")
                self.assertEqual(read_plan(root/"head.alerts",answer["answer"]).decode(),"review-corrected-candidate")
                self.assertEqual(store.state["tasks"]["7"]["reviewPermit"],dict(candidate=candidate,receipt=receipt))
                self.assertNotIn("fixture facts",json.dumps(store.state))
                self.assertNotIn(key,reservations(store.state,"m"))
                self.assertTrue(advance_question(cfg,store,key,run)["released"])
                self.assertFalse(json.loads(hc("ls","--all","--json","--label","process.action="+key))["terminals"])
                from kit.runtime.adjudication import overdue_review
                from kit.runtime.reviews import assign_review
                from kit.runtime.plans import save_bytes
                cfg["checkoutRoot"]=str(root/"workers")
                stopped=store.state["tasks"]["7"]
                stopped.pop("reviewPermit")
                stopped.pop("reviewRoute")
                stopped.update(criteria=["AC1"],active=None)
                finding=save_bytes(action_area(cfg,receipt),b'{"kind":"criterion-gap","criterion":"AC1","observed":"failed","expected":"pass"}')
                area=action_area(cfg,receipt)
                (area/finding).rename(area/("finding-"+finding))
                action=dict(id=receipt,issue=7,stage="plan",plan=candidate,ordinal=2,settledAt=10,
                            disposition="revision-required",finding=finding)
                store.state["actions"][receipt]=action
                store.state["stages"]["7/plan"]=[receipt]
                assign_review(store.state,action,5)
                from kit.runtime.adjudication import deliver_review_assignment
                store.state["directorLaunch"]=dict(id="d"*64,machine="m",terminal=owner,state="launched")
                def locate(key,cwd):
                    self.assertEqual(key,"d"*64)
                    actual=json.loads(hc("get","--json",owner))
                    self.assertEqual(Path(actual["cwd"]).resolve(),Path(cwd).resolve())
                    return actual["address"]
                notices=[]
                def deliver(args,**kw):
                    notices.append(args)
                    return run(args,**kw)
                for _ in range(2):
                    deliver_review_assignment(cfg,store,receipt,clock=lambda:10,send=deliver,locate=locate)
                self.assertEqual(len(notices),1)
                self.assertEqual(notices[0], ["hc", "send", owner, "start"])
                self.assertEqual(store.state["reviewAssignments"][receipt]["delivery"]["state"],"sent")
                self.assertIsNone(overdue_review(cfg,store,receipt,clock=lambda:14))
                # An overdue recovery goes back to the Director; no person is asked to referee it.
                questions=dict(store.state["questions"])
                self.assertIsNone(overdue_review(cfg,store,receipt,clock=lambda:15))
                assigned=store.state["reviewAssignments"][receipt]
                self.assertEqual((assigned["redeliveries"],"delivery" in assigned,store.state["questions"]),(1,False,questions))
                deliver_review_assignment(cfg,store,receipt,clock=lambda:15,send=deliver,locate=locate)
                self.assertEqual(notices,[["hc","send",owner,"start"]]*2)
                self.assertNotIn("reviewPermit",store.state["tasks"]["7"])
                cfg.update(workerImage="fixture",checkoutRoot=str(root/"workers"),governorEvidence=str(root/"rulings"),
                           targets={"development":dict(role="developer")},taskSources={"8":dict(repository=tmp,revision="a"*40)})
                criterion="Apply the approved high-impact integration change."
                begin_task(store.state,8,[criterion])
                store.state["tasks"]["8"].update(stage="development",approvedPlan="b"*64)
                worker=authorize_stage(store.state,8,"development",1)
                acknowledge(store.state,worker["id"],1,"t8")
                area=action_area(cfg,worker["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,worker,["docker","run","fixture"],base="a"*40,criteria=[criterion])
                cmd=area/"grant/process-worker"
                worker_env=dict(env,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
                proposal=root/"decision.json"
                proposal.write_text(json.dumps(dict(criterion=criterion,options=["stage the rollout","single rollout"])))
                def high(case):
                    # The first reading rates the impact high; the ruling then finds that the options differ in what
                    # the criterion delivers, which alone is the owner's to answer.
                    answer=(dict(impact="high",impactEvidence=criterion) if case["risk"]=="unknown" else
                            dict(choice="ask-the-owner-a-product-difference",criterion=criterion,nextActor="developer",
                                 closure="A staged rollout reaches users in two steps.",decidingEvidence=criterion))
                    return dict(ruling=dict(case,actor="codex-governor",model="gpt-6.2-astra",indeterminate=False,**answer),
                                signature="fixture")
                model=Mock(side_effect=high)
                with subprocess.Popen([cmd,"choice",proposal],env=worker_env,stdout=subprocess.PIPE,text=True) as cli:
                    try:
                        for _ in range(80):
                            if list((area/"outbox").glob("choice-*.json")):
                                break
                            time.sleep(.05)
                        handle_choices(cfg,store,Mock(),model)
                        referral=json.loads(cli.communicate(timeout=5)[0])
                    finally:
                        if cli.poll() is None:
                            cli.kill()
                self.assertEqual((referral["route"],referral["product"]),("owner",True))
                alert=advance_question(cfg,store,referral["question"],run)
                for _ in range(80):
                    if "Type a number" in hc("read",alert["terminal"]):
                        break
                    time.sleep(.1)
                hc("keys",alert["terminal"],"1")
                for _ in range(80):
                    if advance_question(cfg,store,referral["question"],run)["state"]=="answered":
                        break
                    time.sleep(.1)
                handle_choices(cfg,store,Mock(),model)
                decision=json.loads(subprocess.check_output([cmd,"decision",referral["proposal"]],env=worker_env,text=True))
                self.assertEqual((decision["route"],decision["authority"],decision["choice"]),
                                 ("implement","product-owner","stage the rollout"))
                self.assertEqual(decision["receipt"],worker["id"])
                self.assertTrue(advance_question(cfg,store,referral["question"],run)["released"])
                (area/"grant"/("choice-"+referral["proposal"]+".json")).unlink()
                original_questions=copy.deepcopy(store.state["questions"])
                handle_choices(cfg,store,Mock(),model)
                restored=json.loads(subprocess.check_output([cmd,"decision",referral["proposal"]],env=worker_env,text=True))
                self.assertEqual(restored,decision)
                self.assertEqual(store.state["questions"],original_questions)
                self.assertEqual(model.call_count,2,"the first reading and the ruling, once each")
            finally:
                if (root/"hc").exists():
                    hc("server","stop")
