import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.authority import Authority
from kit.runtime.worker_receipts import ReceiptCollector, action_area, issue_grant, receive, verify_qa_report
from kit.runtime.dispatch import Refused,reserve,record_launch
from kit.runtime.broker import admitted_stage
from kit.runtime.plans import read_plan,save_bytes
from test_effects import MemoryStore


class WorkerReceiptTests(unittest.TestCase):
    def test_rate_limit_release_after_broker_restart_resumes_only_the_same_worker(self):
        import time
        from kit.runtime.dispatch import acknowledge
        from kit.runtime.monitor import release_rate_holds
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore()
            store.state["owner"] = {"machine":"fixture","terminal":"t1"}
            action = reserve(store.state,17,"qa","test gate",1)
            record_launch(store.state, action["id"], 1, "t2")
            acknowledge(store.state, action["id"], 1, "t2")
            cfg = dict(project="r",machine="fixture",checkoutRoot=tmp,workerImage="image")
            area = action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","image"])
            stages = store.read()[1]["stages"]
            now = int(time.time())
            report = Path(tmp)/"hold.json"
            report.write_text(json.dumps(dict(bucket="graphql",wakeAt=now+60)))
            cmd = [area/"grant/process-worker","rate-limit",report]
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
            with subprocess.Popen(cmd,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as worker:
                try:
                    for _ in range(100):
                        if list((area/"outbox").glob("rate-limit-*.json")):
                            break
                        if worker.poll() is not None:
                            self.fail(worker.stderr.read())
                        time.sleep(.03)
                    collector = ReceiptCollector(cfg,store)
                    collector.poll()
                    holds = store.read()[1]["actions"][action["id"]]["rateHolds"]
                    digest, = holds
                    self.assertEqual((holds[digest]["bucket"],holds[digest]["wakeAt"]),("graphql",now+60))
                    self.assertGreaterEqual(holds[digest]["observedAt"],now)
                    from kit.runtime.stall_watch import tick
                    tick(cfg,store,1,now-120,60,60)
                    def unexpected_probe(*args):
                        raise AssertionError("held worker was probed for a stall")
                    observation = tick(cfg,store,1,now,60,60,observe=unexpected_probe)
                    self.assertEqual(observation["workers"][action["id"]]["status"],"rate-limited")
                    self.assertEqual(observation["stalls"],[])
                    for machine,at,enabled in (("other",now+60,True),("fixture",now+59,True),("fixture",now+60,False)):
                        release_rate_holds(dict(cfg,machine=machine),store,action["id"],lambda:enabled,at)
                        self.assertIsNone(worker.poll())
                        self.assertFalse((area/"grant"/("wake-"+digest+".json")).exists())
                    ReceiptCollector(cfg,store).poll()
                    release_rate_holds(cfg,store,action["id"],lambda:True,now+60)
                    out,error = worker.communicate(timeout=5)
                    self.assertEqual(worker.returncode,0,error)
                    reply = json.loads(out)
                    self.assertEqual(reply,dict(receipt=action["id"],request=digest,wakeAt=now+60))
                    initial_tip = store.tip
                    self.assertEqual(store.state["actions"][action["id"]]["rateHolds"][digest]["releasedAt"],now+60)
                    (area/"grant"/("wake-"+digest+".json")).unlink()
                    release_rate_holds(cfg,store,action["id"],lambda:True,now+61)
                    self.assertEqual(store.tip,initial_tip)
                    packet_path = area/"outbox"/("rate-limit-"+digest+".json")
                    expired = json.loads(packet_path.read_bytes())
                    expired["request"]["expires"] = now-1
                    private_key = Path(tmp)/"signing-fixture"
                    private_key.touch(mode=0o600)
                    private_key.write_bytes((area/"grant/key").read_bytes())
                    expired["signature"] = Authority(area/"allowed").sign(expired["request"],private_key)
                    packet_path.write_text(json.dumps(expired))
                    replay = subprocess.check_output(cmd,env=env,text=True,timeout=5)
                    self.assertEqual(json.loads(replay),reply)
                    renewed = json.loads(packet_path.read_bytes())
                    self.assertGreater(renewed["request"]["expires"],now)
                    Authority(area/"allowed").verify(renewed["request"],renewed["signature"],"worker-"+action["id"])
                    self.assertEqual(store.state["stages"],stages)
                finally:
                    if worker.poll() is None:
                        worker.kill()

    def test_qa_test_wrapper_forwards_the_admitted_exit_and_refuses_an_unassigned_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",checkoutRoot=tmp,workerImage="image")
            action=dict(id="a"*64,epoch=1,stage="qa",issue=1852)
            area=action_area(cfg,action["id"])
            area.mkdir()
            command=["node","-e","console.log('completed check'); process.exit(7)"]
            issue_grant(cfg,action,["docker","run","image"],qa_commands=[command])
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
            runner=[area/"grant/process-worker","test"]
            other=subprocess.run([*runner,"true"],env=env,text=True,capture_output=True)
            self.assertNotEqual(other.returncode,0)
            self.assertEqual(list((area/"outbox").iterdir()),[])
            finished=subprocess.run([*runner,*command],env=env,text=True,capture_output=True)
            self.assertEqual((finished.returncode,finished.stdout.strip()),(7,"completed check"))
            record,=(area/"outbox").glob("test-*.json")
            report=json.loads(record.read_bytes())
            self.assertEqual((report["receipt"],report["exit"],report["state"]),(action["id"],7,"exited"))

    def test_2808_pipe_proof_preserves_the_temporary_deadline_or_delivers_the_required_regression(self):
        import sys
        from unittest.mock import Mock
        from kit.runtime.broker import Broker
        from kit.runtime.plans import save_plan
        from kit.runtime.probe_evidence import probe_contracts,verify_proof
        from kit.runtime.train_source import git
        for retained in (False,True):
            with self.subTest(retained=retained),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                repo=root/"delivery"
                repo.mkdir()
                git(repo,"init","--template=","-qb","main")
                git(repo,"config","user.name","Fixture")
                git(repo,"config","user.email","fixture@localhost")
                criterion="Release the pipe writer." if not retained else "Maintain a regression for releasing the pipe writer."
                def commit(message):
                    git(repo,"add",".")
                    git(repo,"commit","-qm",message)
                    return git(repo,"rev-parse","HEAD")
                program=repo/"driver.py"
                program.write_text("def finish(fd): pass\n")
                red_head=commit("Leave the pipe writer open")
                # Only the outer runner sets a deadline. The delivered regression checks EOF.
                check="import os\nfrom driver import finish\nr,w=os.pipe()\nfinish(w)\nassert os.read(r,1)==b''\nprint('observed EOF')\n"
                def observe(head):
                    try:
                        run=subprocess.run([sys.executable,"-B","-c",check],cwd=repo,capture_output=True,text=True,timeout=1)
                        return dict(head=head,exit=run.returncode,observation=(run.stdout or run.stderr).strip())
                    except subprocess.TimeoutExpired:
                        return dict(head=head,exit=124,observation="The owned read pipe stayed open at the probe deadline.")
                red=observe(red_head)
                self.assertEqual(red["exit"],124)
                program.write_text("import os\ndef finish(fd): os.close(fd)\n")
                base=commit("Release the pipe writer")
                cfg=dict(project="r",machine="host",checkoutRoot=tmp,witness=tmp+"/head",workerImage="image")
                store=MemoryStore()
                prior="a"*64
                review="b"*64
                area=action_area(cfg,prior)
                area.mkdir()
                subprocess.run(["git","clone","--bare","-q",repo,area/("verified-"+base+".git")],check=True)
                probe=dict(id="pipe",criterion=criterion,entry="driver.finish",target="owned pipe",postcondition="reader observes EOF",
                           windows=["shutdown"],environments=["python"],prerequisites=[],actions=[],teardownActions=[],redRequired=True)
                if retained:
                    probe["retainedTest"]=dict(path="test_pipe.py",requirementQuote=criterion)
                text=f"## Criterion 1\n{criterion}\nObserve EOF on the owned reader.\n```process-probes\n{json.dumps([probe])}\n```\n## Scope\n- `driver.py`\n- `test_pipe.py`\n"
                plan,_=save_plan(root/"head.plans",text,[criterion])
                finding=dict(kind="criterion-gap",criterion=criterion,expected="EOF",observed="missing observation",proof="pipe")
                state=store.state
                state.update(owner=dict(machine="host"),tasks={"2808":dict(stage="conformance",active=None,artifact=prior,
                             approvedPlan=plan,criteria=[criterion],resolved=[],correction=None,probeContracts=probe_contracts(text,[criterion]))})
                state["actions"][prior]=dict(id=prior,issue=2808,stage="development",head=base,status="settled",disposition="approved")
                state["actions"][review]=dict(id=review,issue=2808,stage="conformance",inputHead=base,status="settled",
                                              disposition="revision-required",plan=plan,finding="f"*64)
                state["stages"].update({"2808/conformance":[review],"2808/development":[prior]})
                broker=Broker("r",store,Mock(),{"development":lambda _: "t2"},machine="host",load_finding=lambda _:finding)
                action=broker.apply(dict(operation="correct-finding",project="r",issue=2808,schema=1,expires=4102444800,
                                         epoch=1,receipt=review),"signature")
                assigned=action["proofAssignment"]
                self.assertEqual(assigned["purpose"],"retained" if retained else "disposable")
                area=action_area(cfg,action["id"])
                area.mkdir()
                issue_grant(cfg,action,["docker","run","image","harness"],base=base,plan=text.encode(),criteria=[criterion])
                green_head=base
                if retained:
                    (repo/"test_pipe.py").write_text(check)
                    green_head=commit("Maintain the EOF regression")
                report=dict(assignment=assigned,command="exercise driver.finish with an owned pipe",red=red,green=observe(green_head))
                self.assertEqual(report["green"]["exit"],0)
                if not retained:
                    (repo/"test_pipe.py").write_text(check)
                    extra=commit("Attempt to ship the disposable probe")
                    with self.assertRaisesRegex(Refused,"preserve the delivery head"):
                        verify_proof(assigned,dict(report,green=observe(extra)),base,extra,repo)
                    git(repo,"switch","--detach",base)
                file=root/"probe.json"
                file.write_text(json.dumps(report))
                env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
                for args in (["ack"],["settle","approved",file]):
                    subprocess.run([area/"grant/process-worker",*args],cwd=repo,env=env,capture_output=True,check=True)
                receipt=receive(cfg,store,action["id"])
                self.assertEqual(json.loads(read_plan(root/"head.review-evidence",receipt["assessment"])),report)
                next_review=admitted_stage(store.state,2808,"conformance","check recorded proof",1,require_plan=True)
                self.assertEqual((next_review["inputHead"],next_review["proofEvidence"]),(green_head,receipt["assessment"]))

    def test_revised_plan_resolves_only_the_criterion_gap_while_the_incidental_report_waits(self):
        from kit.runtime.broker import Broker
        from kit.runtime.plans import read_plan, save_plan
        from kit.runtime.reviews import rejected_sequence
        from kit.runtime.worker_receipts import load_review
        from kit.runtime.workflow import begin_task
        from unittest.mock import Mock

        criterion = "An empty list returns EMPTY."
        store = MemoryStore()
        store.state["owner"] = dict(machine="host", terminal="director")
        begin_task(store.state, 7, [criterion])
        with tempfile.TemporaryDirectory() as tmp:
            plans = Path(tmp) / "head.plans"
            cfg = dict(project="r", machine="host", checkoutRoot=tmp, workerImage="image", witness=tmp+"/head")
            previous = None
            for version, steps in enumerate(("Return NONE for an empty list.", "Test and return EMPTY for an empty list."), 1):
                # Restart both the submitting broker and the collector at every handoff.
                broker = Broker("r", store, Mock(), dict(plan=Mock(return_value="reviewer")),
                                machine="host", clock=lambda:10, archive_plan=lambda text,criteria:save_plan(plans,text,criteria),
                                read_plan_text=lambda digest:read_plan(plans,digest).decode(),
                                load_finding=lambda prior:load_review(cfg,prior))
                request = dict(schema=1, epoch=1, issue=7, project="r", expires=20)
                text = f"## Criterion 1\n> {criterion}\n{steps}\n## Scope\n- `formatter.py`\n"
                digest = broker.apply(dict(request,operation="submit-plan",previous=previous,text=text),"scope")["plan"]
                action = broker.apply(dict(request,operation="dispatch",stage="plan",target="plan",cause=str(version)),"director")
                area = action_area(cfg,action["id"])
                area.mkdir()
                history = rejected_sequence(store.state,7,"plan",plans,lambda prior:load_review(cfg,prior),current=action["id"])
                issue_grant(cfg,action,["docker","run","image"],criteria=[criterion],plan=text.encode(),review_history=history)
                env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                           HC_TERMINAL_ID="reviewer")
                def worker(*args):
                    subprocess.run([area/"grant/process-worker",*args],env=env,check=True,capture_output=True)
                worker("ack")
                report = area/"report.json"
                if version == 1:
                    report.write_text(json.dumps(dict(title="Usage dashboard",observed="No usage dashboard.",
                                                      outcome="A dashboard displays usage.")))
                    worker("incidental",report)
                    gap = dict(kind="criterion-gap",criterion=criterion,expected="EMPTY",observed="NONE")
                    report.write_text(json.dumps(dict(kind="plan-findings",findings=[gap])))
                    worker("settle","revision-required",report)
                    first = action["id"]
                else:
                    self.assertEqual([r["references"] for r in history],[[first+"/1"]])
                    self.assertEqual(history[0]["finding"]["findings"],[gap])
                    report.write_text(json.dumps(dict(plan=digest,resolutions=[dict(reference=first+"/1",evidence=steps)])))
                    worker("settle","approved",report)
                ReceiptCollector(cfg,store).poll()
                self.assertEqual(store.state["actions"][action["id"]]["status"],"settled")
                previous = digest
            task = store.state["tasks"]["7"]
            self.assertEqual((task["approvedPlan"],task["stage"],task["criteria"]),(digest,"development",[criterion]))
            finding, = store.state["incidentalFindings"].values()
            self.assertEqual(finding["status"],"awaiting-architect")
            self.assertEqual(len(store.state["stages"]["7/plan"]),2)

    def test_signed_incidental_report_survives_settlement_without_changing_verdict_or_turns(self):
        store=MemoryStore()
        state=store.state
        state.update(owner=dict(machine="host",terminal="t1"),tasks={"7":dict(stage="plan",active=None,
                     criteria=["one"],correction=None,candidatePlan="a"*64)})
        action=admitted_stage(state,7,"plan","director/plan",1,require_plan=True)
        record_launch(state,action["id"],1,"t2")
        store.append(0,state)
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="host",checkoutRoot=tmp,workerImage="image",witness=tmp+"/witness")
            area=action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","image","harness"],criteria=["one"])
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
            file=area/"incidental"
            file.write_text(json.dumps(dict(title="Handle omitted display names",observed="An empty name yields an empty label.",
                                            outcome="An empty name displays the configured fallback.")))
            question=area/"product-question"
            question.write_text(json.dumps(dict(parent=3,title="Which display name is public?",body="### Question\nWhich name should be public?")))
            for args in (["ack"],["incidental",file],["incidental",file],["product-question",question],
                         ["product-question",question],["settle","approved"]):
                subprocess.run([area/"grant/process-worker",*args],env=env,capture_output=True,check=True)
            invalid=area/"outbox"/("incidental-"+"b"*64+".json")
            invalid.write_text('{"request":{}, "signature":"invalid"}')
            collector=ReceiptCollector(cfg,store,clock=lambda:10)
            with patch("sys.stderr"):
                collector.poll()
            self.assertEqual(store.state["tasks"]["7"]["stage"],"development")
            self.assertEqual(len(store.state["stages"]["7/plan"]),1)
            self.assertEqual(len(store.state["incidentalFindings"]),1)
            product,=store.state["productQuestions"].values()
            self.assertEqual((product["issue"],product["source"],product["status"]),(7,action["id"],"pending"))
            self.assertFalse(store.state.get("questions"))
            finding=next(iter(store.state["incidentalFindings"].values()))
            self.assertEqual((finding["issue"],finding["source"],finding["status"]),(7,action["id"],"awaiting-architect"))
            tip=store.tip
            invalid.unlink()
            ReceiptCollector(cfg,store,clock=lambda:20).poll()
            self.assertEqual(store.tip,tip)
            # The original task can land before the architect files this debt.
            state=store.state
            state["landedTasks"]={"7":dict(status="Done")}
            identity=next(iter(state["incidentalFindings"]))
            filing=reserve(state,7,"backlog-filing",identity,1)
            storage=Path(tmp)/"witness.incidental-evidence"
            context=dict(source=dict(number=7),features=[dict(number=3,title="Profiles")],labels=["debt"],milestones=["Later"])
            filing["evidence"]=save_bytes(storage,json.dumps(dict(finding=identity,context=context)).encode())
            record_launch(state,filing["id"],1,"t3")
            store.append(tip,state)
            folder=action_area(cfg,filing["id"])
            folder.mkdir()
            issue_grant(cfg,filing,["docker","run","image","harness"])
            env.update(PROCESS_WORKER_GRANT=str(folder/"grant"),PROCESS_WORKER_OUTBOX=str(folder/"outbox"),HC_TERMINAL_ID="t3")
            def item(title):
                return dict(title=title,body="### Acceptance criteria\n- [ ] 1. Empty name displays a fallback.\n\nSource #7")
            spec=dict(finding=identity,feature=3,milestone="Later",labels=["debt"],requirement=item("Display fallback"),
                      tasks=[item("Render fallback")])
            file.write_text(json.dumps(spec))
            for args in (["ack"],["settle","approved",file]):
                subprocess.run([folder/"grant/process-worker",*args],env=env,capture_output=True,check=True)
            receive(cfg,store,filing["id"])
            self.assertEqual(store.state["incidentalFindings"][identity]["status"],"ready-to-file")
            self.assertEqual(len(store.state["stages"]["7/plan"]),1)

    def test_signed_architect_draft_requires_a_separate_codex_review_before_development(self):
        store=MemoryStore()
        state=store.state
        state.update(owner=dict(machine="host",terminal="t1"),tasks={"7":dict(stage="plan",active=None,criteria=["one"],
                                                                             resourceAssessment="await-draft")})
        action=admitted_stage(state,7,"refinement","director/draft",1,require_plan=True)
        record_launch(state,action["id"],1,"t2")
        store.append(0,state)
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="host",checkoutRoot=tmp,workerImage="image",witness=tmp+"/witness")
            area=action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","image","harness"],criteria=["one"])
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
            text="## Criterion 1\n> one\nVerify the result.\n## Scope\n- `a.py`\n"
            file=area/"draft"
            file.write_text(json.dumps(dict(issue=7,previous=None,text=text,resources=dict(sql=False,heavy=True))))
            for args in (["ack"],["settle","approved",file]):
                subprocess.run([area/"grant/process-worker",*args],env=env,capture_output=True,check=True)
            receive(cfg,store,action["id"])
            state=store.state
            task=state["tasks"]["7"]
            self.assertEqual(task["stage"],"plan")
            self.assertNotIn("approvedPlan",task)
            self.assertEqual(task["resources"],dict(files=["a.py"],sql=False,heavy=True))
            self.assertTrue(task["recheckClaims"])
            self.assertEqual(read_plan(Path(tmp)/"witness.plans",task["candidatePlan"]).decode(),text)
            for stage in ("development","refinement"):
                with self.assertRaises(Refused):
                    admitted_stage(state,7,stage,"extra",1,require_plan=True)
            review=admitted_stage(state,7,"plan","independent",1,require_plan=True)
            self.assertEqual((review["ordinal"],review["plan"]),(1,task["candidatePlan"]))

    def test_security_worker_signs_report_for_its_pr_without_advancing_the_task_before_publication(self):
        store = MemoryStore()
        head = "a"*40
        state = store.state
        state["owner"] = dict(machine="host",terminal="t1")
        state["tasks"]={"7":dict(stage="verify-task-completion")}
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="r",machine="host",checkoutRoot=tmp,workerImage="image",witness=tmp+"/witness")
            storage = Path(tmp)/"witness.pr-evidence"
            packet = dict(issue=7,pr=77,head=head,model="independent",blockAtLevel="R3")
            digest = save_bytes(storage,json.dumps(packet).encode())
            action = reserve(state,7,"security","security/"+digest,1)
            action.update(pr=77,head=head,evidence=digest)
            record_launch(state,action["id"],1,"t2")
            store.append(0,state)
            area = action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","image","harness"])
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                       HC_TERMINAL_ID="t2")
            report = dict(issue=7,pr=77,head=head,evidence=digest,verdict="pass",findings=[])
            file = area/"result.json"
            file.write_text(json.dumps(report))
            for args in (["ack"],["settle","approved",file]):
                subprocess.run([area/"grant/process-worker",*args],env=env,capture_output=True,check=True)
            approved = receive(cfg,store,action["id"])
            self.assertEqual(json.loads(read_plan(storage,approved["assessment"])),report)
            self.assertEqual(store.state["tasks"]["7"],dict(stage="verify-task-completion"))

    def test_qa_approval_archives_criterion_evidence_at_the_verified_head_before_completion(self):
        store = MemoryStore()
        state = store.state
        state["owner"] = dict(machine="host",terminal="t1")
        head,plan = "a"*40,"b"*64
        action = reserve(state,7,"qa","review",1)
        action.update(inputHead=head,plan=plan)
        record_launch(state,action["id"],1,"t2")
        state["actions"]["dev"] = dict(head=head)
        state["tasks"]={"7":dict(criteria=["one"],stage="qa",artifact="dev",approvedPlan=plan,
                                 correction=None,active=action["id"])}
        store.append(0,state)
        report = dict(issue=7,head=head,plan=plan,criteria=[dict(criterion="one",evidence="verified output")],
                      report="QA result at "+head)
        for changed in (dict(report,head="f"*40),dict(report,criteria=[]),dict(report,plan="wrong")):
            with self.assertRaises(Refused):
                verify_qa_report(state,action,changed)
        verify_qa_report(state,action,report)
        probe=dict(id="lock",criterion="one",entry="public gate",target="owned ref",
                   postcondition="lock absent",prerequisites=["private clone"],windows=["fetch"],
                   environments=["system"],actions=["TERM"],teardownActions=[],redRequired=True)
        state["tasks"]["7"]["probeContracts"]=[probe]
        row=dict(entry=probe["entry"],target=probe["target"],postcondition=probe["postcondition"],
                 prerequisites=probe["prerequisites"],window="fetch",environment="system",actions=["TERM"],
                 teardownActions=[],ownedTarget="unique clone/ref",observedTarget="unique clone/ref",
                 windowObserved=True,beforeTeardown=True,fixture="d"*64,observation="ref lock sampled at gate exit")
        red=dict(row,phase="red",head="c"*40,holds=False)
        green=dict(row,phase="green",head=head,holds=True)
        with self.assertRaises(Refused):
            verify_qa_report(state,action,report)
        report["probes"]={"lock":[red,green]}
        store.append(store.tip,state)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="r",machine="host",checkoutRoot=tmp,workerImage="image",witness=tmp+"/witness")
            area = action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","image","harness"])
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                       HC_TERMINAL_ID="t2")
            command = [area/"grant/process-worker"]
            missing = subprocess.run(command+["settle","approved"],env=env,capture_output=True)
            self.assertNotEqual(missing.returncode,0)
            file = area/"report.json"
            file.write_text(json.dumps(report))
            for args in (["ack"],["settle","approved",file]):
                subprocess.run(command+args,env=env,capture_output=True,check=True)
            approved = receive(cfg,store,action["id"])
            self.assertEqual(store.state["tasks"]["7"]["stage"],"completion")
            self.assertEqual(store.state["tasks"]["7"]["qaReceipt"],approved["id"])
            self.assertEqual(json.loads(read_plan(Path(tmp)/"witness.qa-evidence",approved["assessment"])),report)

    def test_collector_recovers_after_restart_without_reapplying_consumed_receipts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="fixture", checkoutRoot=tmp)
            good, bad = "a"*64, "b"*64
            for action in (good, bad):
                box = action_area(cfg, action)/"outbox"
                box.mkdir(parents=True)
                (box/"ack.json").touch()
            def consume(cfg, store, action, *, enabled):
                if action == bad:
                    raise ValueError("invalid receipt")
                return {"status": "settled" if (action_area(cfg, action)/"outbox/settle.json").exists()
                        else "acknowledged"}
            with patch("kit.runtime.worker_receipts.receive", side_effect=consume) as receiver:
                with patch("sys.stderr"):
                    ReceiptCollector(cfg, None).poll()
                self.assertTrue((action_area(cfg, good)/"received-ack").exists())
                (action_area(cfg, good)/"outbox/settle.json").touch()
                with patch("sys.stderr"):
                    ReceiptCollector(cfg, None).poll()
                    ReceiptCollector(cfg, None).poll()
                self.assertTrue((action_area(cfg, good)/"received-settle").exists())
                self.assertEqual(sum(call.args[2] == good for call in receiver.call_args_list), 2)
                self.assertFalse((action_area(cfg, bad)/"received-ack").exists())

    def test_worker_signs_only_ack_or_disposition_and_preserves_first_outcome(self):
        action = dict(id="a"*64,epoch=4,stage="plan",issue=7)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="example/test",checkoutRoot=tmp,workerImage="image")
            area = action_area(cfg,action["id"])
            area.mkdir(mode=0o700)
            issue_grant(cfg,action,["docker","run","image","harness"])
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                     HC_TERMINAL_ID="t2")
            def run(*args):
                return subprocess.run([area/"grant/process-worker",*args],env=env,
                                      text=True,capture_output=True)
            self.assertNotEqual(run("dispatch").returncode,0)
            self.assertEqual(run("ack").returncode,0)
            reply = json.loads((area/"outbox/ack.json").read_text())
            self.assertEqual(reply["request"]["target"],"t2")
            self.assertEqual(reply["request"]["project"],"example/test")
            trust = Authority(area/"allowed")
            trust.verify(reply["request"],reply["signature"],"worker-"+action["id"])
            with self.assertRaises(ValueError):
                trust.verify(reply["request"],reply["signature"],"process-owner")
            self.assertEqual(run("settle","approved").returncode,0)
            self.assertEqual(run("settle","approved").returncode,0)
            self.assertNotEqual(run("settle","revision-required").returncode,0)
            self.assertNotEqual(run("settle","skip").returncode,0)
