"""Run the hosted governor with the operator's established Codex sign-in and disposable signing material."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime.authority import Authority
from kit.runtime.governor import invoke, disposition,decide_case
from kit.runtime.alerts import queue_question
from kit.runtime.governor_check import TARGET
from kit.runtime.dispatch import acknowledge,new_state
from kit.runtime.director import claim
from kit.runtime.directions import record_direction
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.workflow import begin_task
from kit.runtime.workflow import authorize_stage
from kit.runtime.worker_receipts import action_area, issue_grant
from kit.runtime.plans import save_plan
from kit.runtime.registration import worker_targets


class SignedGovernorTests(unittest.TestCase):
    def setUp(self):
        state=tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        env=patch.dict(os.environ,PROCESS_STATE_DIR=state.name)
        env.start()
        self.addCleanup(env.stop)

    def test_security_exception_replay_consults_live_governor_once_and_never_grants_an_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            workspace=root/"empty"
            workspace.mkdir()
            key=root/"executor"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            trust=root/"signers"
            trust.write_text("verified-executor,process-journal "+key.with_suffix(".pub").read_text())
            authority=Authority(trust)
            remote=root/"journal.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            store=SignedJournal(Journal(root/"cache",str(remote)),"fixture",authority,key,ObservedHead(root/"head"))
            state=new_state("fixture")
            claim(state,"fixture","t1")
            criterion="Keep the security delivery gate until the product owner authorizes a documented exception."
            begin_task(state,3013,[criterion])
            store.append(None,state)
            facts="The security check has no passing result. Its exception requires an explicit product-owner ruling. No ruling was supplied."
            packet=dict(project="fixture",issue=3013,action="security-exception/3013",risk="critical",category="implementation",
                        criteria=[criterion],options=["retain-delivery-hold","apply-exception"],nextActors=["application-architect"],
                        evidence=facts,measurement=hashlib.sha256(facts.encode()).hexdigest())
            calls=[]
            def evaluate(case):
                calls.append(case["action"])
                return invoke(case,workspace,authority,key)
            cfg=dict(project="fixture",machine="fixture",witness=str(root/"head"))
            for _ in range(2):
                result=decide_case(store,"fixture",1,packet,authority,root/"governor",evaluate)
                self.assertEqual(result["route"],"owner")
                self.assertNotIn("choice",result)
                queue_question(cfg,store,1,packet,result)
            _,live=store.read()
            self.assertEqual(calls,[packet["action"]])
            self.assertEqual(len(live["questions"]),1)
            self.assertEqual(live["tasks"]["3013"],state["tasks"]["3013"])
            self.assertEqual(len(live["actions"]),1)
            decision,=live["actions"].values()
            self.assertTrue(decision["evidence"])

    def test_hosted_governor_classifies_an_unrated_reversible_fixture_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = root/"executor"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            allowed = root/"allowed"
            allowed.write_text("verified-executor "+key.with_suffix(".pub").read_text())
            facts = ("The decision changes only a disposable test fixture. Both options are immediately reversible. "
                     "The existing receipt verifies the criterion. Repeating the check produces no new evidence.")
            packet = dict(project="fixture",issue=25,action="fixture-choice",category="implementation",risk="unknown",
                          evidence=facts,measurement=hashlib.sha256(facts.encode()).hexdigest(),
                          criteria=["Reuse a verified fixture result."],options=["reuse-receipt","repeat-check"],
                          nextActors=["developer"])
            workspace = root/"empty"
            workspace.mkdir()
            profile={"harnesses":{name:{} for name in ("claude","codex","copilot")}}
            for harness,model in (("codex","gpt-6.2-astra"),("claude","claude-sonnet-5-5"),("copilot","gpt-6.1-sol")):
                with self.subTest(harness=harness):
                    selection={"harness":harness,"model":model}
                    target=worker_targets(profile,{"stageTargets":{"governor":selection}})["governor"]
                    authority=Authority(allowed)
                    answer=invoke(packet,workspace,authority,key,target=target)
                    authority.verify(answer["ruling"],answer["signature"],"verified-executor")
                    self.assertEqual(answer["ruling"]["actor"],harness+"-governor")
                    self.assertEqual(answer["ruling"]["model"],model)
                    self.assertEqual(answer["result"]["route"],"implement",answer["result"])
                    self.assertEqual(answer["result"]["choice"],"reuse-receipt")
                    self.assertIn(answer["ruling"]["impactEvidence"],facts)

    def test_existing_codex_login_returns_an_attributable_ruling(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = root/"executor"
            workspace = root/"empty"
            workspace.mkdir()
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            trust = root/"allowed"
            fact_key = root/"observer"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",fact_key],check=True)
            trust.write_text("verified-executor,process-journal " + key.with_suffix(".pub").read_text()
                             +"process-evidence "+fact_key.with_suffix(".pub").read_text())
            facts = "Five plan reviews have been delivered. The fifth receipt exists."
            project = "fixture/governor"
            repo = root/"source"
            subprocess.run(["git","init","--template=","-qb","main",repo],check=True)
            (repo/".process").mkdir()
            (repo/".process/project.json").write_text(json.dumps({"repository":{"slug":project,"defaultBranch":"main"}}))
            packet = dict(project=project, issue=23, action="case-1", risk="low", category="implementation",
                          measurement=hashlib.sha256(facts.encode()).hexdigest(), evidence=facts,
                          options=["reuse-receipt","send-sixth-review"], nextActors=["developer"],
                          criteria=["AC1: A stage may receive at most five review turns."])
            authority = Authority(trust)
            remote = root/"journal.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            store = SignedJournal(Journal(root/"cache",str(remote)),project,authority,key,ObservedHead(root/"witness"))
            state = new_state(project)
            claim(state,"fixture-machine","t1")
            begin_task(state,23,packet["criteria"])
            store.append(None,state)
            config = root/"broker.json"
            config.write_text(json.dumps(dict(project=project,worktree=str(repo),machine="fixture-machine",targets={"development":{"role":"developer"}},
                workerImage="fixture-image",checkoutRoot=str(root/"workers"),
                allowedSigners=str(trust),signingKey=str(key),cache=str(root/"cache"),witness=str(root/"witness"),
                remote=str(remote),governorSigningKey=str(key),governorScratch=str(workspace),
                governorEvidence=str(root/"private-evidence"))))
            config.chmod(0o600)
            broker = Path(__file__).resolve().parents[2]/"kit/bin/process-broker"
            commands = root/"bin"
            commands.mkdir()
            hc = commands/"hc"
            hc.write_text("#!/bin/sh\ncase \"$*\" in 'ls --json'|'ls --json --label process.project=fixture/governor') "
                          "printf '%s\\n' '{\"terminals\":[]}' ;; *) exit 2 ;; esac\n")
            hc.chmod(0o700)
            env = dict(os.environ, HOME=str(root), PATH=str(commands)+os.pathsep+os.environ["PATH"],
                       CODEX_HOME=os.environ.get("CODEX_HOME") or str(Path.home()/".codex"))
            request = dict(operation="govern",case=packet,epoch=1,expires=int(time.time())+180)
            def run(signer):
                envelope = dict(request=request,signature=authority.sign(request,signer))
                return subprocess.run([broker,"govern","--config",config],text=True,input=json.dumps(envelope),
                                      capture_output=True,timeout=150,env=env)
            self.assertNotEqual(run(key).returncode,0)
            reply = run(fact_key)
            self.assertEqual(reply.returncode,0,reply.stderr)
            result = json.loads(reply.stdout)
            self.assertEqual(result["choice"], "reuse-receipt")
            tip = store.read()[0]
            self.assertEqual(json.loads(run(fact_key).stdout),result)
            self.assertEqual(store.read()[0],tip)
            case_id, = store.read()[1]["governorCases"]
            artifact = root/"private-evidence"/case_id
            record = json.loads(artifact.read_text())
            self.assertEqual(result,disposition(packet,record["ruling"],record["signature"],authority,"verified-executor"))
            facts=("The required nested-signal behavior is unmeasured. The registered nested-signal-exit check "
                   "tests both signal orderings on the identified installed source. Passing retains that source. "
                   "A failure requires a correction to that same behavior. The check changes no product data.")
            criterion="The first stop signal determines the exit code."
            base,state=store.read()
            begin_task(state,24,[criterion])
            state["tasks"]["24"].update(stage="development",approvedPlan="d"*64)
            worker=authorize_stage(state,24,"development",1)
            store.append(base,state)
            cfg=json.loads(config.read_bytes())
            work=action_area(cfg,worker["id"])
            work.mkdir(parents=True)
            issue_grant(cfg,worker,["docker","run","fixture-image"],base="a"*40,criteria=[criterion])
            conditional=dict(check="nested-signal-exit",subject=hashlib.sha256(TARGET.read_bytes()).hexdigest(),
                             branches={"pass":"keep-current-behavior","fail":"correct-first-signal"})
            request["case"]=dict(project=project,issue=24,action="settle-signal-choice",risk="low",
                category="implementation",evidence=facts,measurement=hashlib.sha256(facts.encode()).hexdigest(),
                options=["measure-nested-signal-exit",*conditional["branches"].values()],criteria=[criterion],
                nextActors=["developer"],conditional=conditional)
            response=run(fact_key)
            self.assertEqual(response.returncode,0,response.stderr)
            measured=json.loads(response.stdout)
            self.assertEqual(measured["route"],"implement",measured)
            self.assertEqual(measured["choice"],conditional["branches"][measured["outcome"]])
            self.assertIn(measured["evidence"],facts)
            output=subprocess.check_output([work/"grant/process-worker","rulings"],text=True,
                env=dict(env,PROCESS_WORKER_GRANT=str(work/"grant")))
            delivered,=json.loads(output)
            self.assertEqual((delivered["receipt"],delivered["choice"]),(worker["id"],measured["choice"]))
            tip=store.read()[0]
            self.assertEqual(json.loads(run(fact_key).stdout),measured)
            self.assertEqual(store.read()[0],tip)
            # Exercise the live worker path, where no caller supplies a measurement or impact rating.
            (repo/"heavy-lock.py").write_bytes(TARGET.read_bytes())
            subprocess.run(["git","-C",repo,"add","heavy-lock.py"],check=True)
            subprocess.run(["git","-C",repo,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                            "commit","-qm","measured source"],check=True)
            head=subprocess.check_output(["git","-C",repo,"rev-parse","HEAD"],text=True).strip()
            criterion=("terminated is idempotent and the first stopping signal's code wins: the handler of the first "
                       "stopping signal records that signal before it changes any other state; a call nested inside "
                       "another terminated frame, including one that runs before that frame has recorded, and any "
                       "later call return at once without recording, overwriting the record or running cleanup again; "
                       "cleanup runs once, and the exit code is 128 plus the first signal's number.")
            plan=("## Criterion 1\n"+criterion+"\nMeasure the existing code with the registered disposable local "
                  "signal check before editing. Keep it if it passes. Otherwise correct the first-signal behavior "
                  "in the same file. Both choices are reversible local implementation changes.\n## Scope\n- `heavy-lock.py`\n")
            plan_id,_=save_plan(root/"witness.plans",plan,[criterion])
            base,state=store.read()
            begin_task(state,1962,[criterion])
            state["tasks"]["1962"].update(stage="development",approvedPlan=plan_id)
            worker=authorize_stage(state,1962,"development",1)
            worker["plan"]=plan_id
            acknowledge(state,worker["id"],1,"t2")
            store.append(base,state)
            cfg.update(agentSocket=str(root/"broker.sock"),dispatchEnabled=True,trainEnabled=False,worktree=str(repo),
                       taskSources={"1962":dict(repository=str(repo),revision=head)})
            ruling=record_direction(cfg,store,dict(instruction=criterion,source="Issue #1962 criterion 2, owner amendment relayed 2026-12-02",
                scope=dict(issue=1962,action="implementation/"+worker["id"]),supersedes=None))
            config.write_text(json.dumps(cfg))
            work=action_area(cfg,worker["id"])
            work.mkdir(parents=True)
            issue_grant(cfg,worker,["docker","run","fixture-image"],base=head,plan=plan.encode(),criteria=[criterion])
            proposal=root/"choice.json"
            proposal.write_text(json.dumps(dict(criterion=criterion,options=["retain","correct"],checkPath="heavy-lock.py",
                                                onPass="retain",onFail="correct")))
            with subprocess.Popen([broker,"serve","--config",config],env=env,stderr=subprocess.DEVNULL) as server:
                try:
                    output=subprocess.check_output([work/"grant/process-worker","choice",proposal],text=True,timeout=175,
                        env=dict(env,PROCESS_WORKER_GRANT=str(work/"grant"),PROCESS_WORKER_OUTBOX=str(work/"outbox")))
                    decision=json.loads(output)
                    self.assertEqual(decision["route"],"implement",decision)
                    self.assertEqual(decision["choice"],{"pass":"retain","fail":"correct"}[decision["outcome"]])
                    live=store.read()[1]
                    self.assertEqual(live["tasks"]["1962"]["active"],worker["id"])
                    self.assertEqual(decision["directions"],[ruling["id"]])
                    self.assertFalse(live.get("questions"))
                finally:
                    server.terminate()
                    server.wait(timeout=15)
