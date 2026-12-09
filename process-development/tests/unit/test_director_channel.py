import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from kit.runtime.director_channel import DirectorChannel, bind_dispatch, mailbox, mount_mailbox, request_at, Refused
from kit.runtime.broker import admitted_stage
from kit.runtime.dispatch import acknowledge, new_state
from kit.runtime.workflow import begin_task, finish_stage


class DirectorChannelTests(unittest.TestCase):
    def test_invalid_intake_command_lists_the_available_intake_operations(self):
        program = Path(__file__).resolve().parents[2]/"kit/bin/process-director"
        result = subprocess.run([program, "pause-intake", "unexpected"], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        for operation in ("pause-intake", "resume-intake", "intake-status"):
            self.assertIn(operation, result.stderr)

    def test_intake_drains_existing_work_and_survives_director_restart(self):
        from test_effects import MemoryStore
        from kit.runtime.journal import Conflict
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="m",worktree=tmp,witness=tmp+"/head",workerImage="image")
            launch="d"*64
            mount_mailbox(cfg,launch,["docker","run","image"])
            area=mailbox(cfg,launch)
            owner=dict(machine="m",terminal="t1")
            store=MemoryStore()
            store.state.update(owner=owner,directorLaunch=dict(owner,id=launch,state="launched"))
            begin_task(store.state,1,["deliver"])
            tip,stale=store.read()
            begin_task(stale,2,["deliver"])
            def command(channel,name):
                program=Path(__file__).resolve().parents[2]/"kit/bin/process-director"
                env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
                with patch("kit.runtime.director_channel.find_director",return_value="t1"), subprocess.Popen(
                        [program,name],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as child:
                    try:
                        deadline=time.monotonic()+5
                        while child.poll() is None and time.monotonic()<deadline:
                            channel.process(area)
                            time.sleep(.01)
                        out,err=child.communicate(timeout=1)
                        self.assertEqual(child.returncode,0,err)
                        return json.loads(out)["taskIntakePaused"]
                    finally:
                        if child.poll() is None:child.kill()
            first=DirectorChannel(cfg,store,Mock(),Mock())
            self.addCleanup(first.close)
            self.assertTrue(command(first,"pause-intake"))
            with self.assertRaises(Conflict):store.append(tip,stale)
            after=DirectorChannel(cfg,store,Mock(),Mock())
            self.addCleanup(after.close)
            self.assertTrue(command(after,"intake-status"))
            self.assertTrue(command(after,"pause-intake"))
            self.assertEqual(store.tip,1)
            self.assertEqual(after.select([],[],[],1)["next"],"no-eligible-task")
            begin_task(store.state,1,["deliver"])
            from kit.runtime.workflow import authorize_stage
            for stage in ("plan","development","conformance","qa","completion"):
                action=authorize_stage(store.state,1,stage,1)
                acknowledge(store.state,action["id"],1,"worker")
                finish_stage(store.state,1,action["id"],1,"approved")
            self.assertEqual(store.state["tasks"]["1"]["stage"],"publish-task-pr")
            with self.assertRaisesRegex(Refused,"assignments are paused"):begin_task(store.state,2,["deliver"])
            self.assertFalse(command(after,"resume-intake"))
            begin_task(store.state,2,["deliver"])

    def test_session_command_reads_one_owned_receipt_without_spending_another_turn(self):
        from test_effects import MemoryStore
        from kit.runtime.herdr import owned_session
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="m",worktree=tmp,witness=tmp+"/head",workerImage="image")
            owner=dict(machine="m",terminal="t1")
            d="d"*64
            a="a"*64
            mount_mailbox(cfg,d,["docker","run","image"])
            area=mailbox(cfg,d)
            store=MemoryStore()
            action=dict(id=a,epoch=1,issue=31,stage="qa",terminal="t2",status="acknowledged")
            store.state.update(epoch=1,owner=owner,directorLaunch=dict(owner,id=d,state="launched"),actions={a:action},
                               workerLaunchParents={a:"previous"})
            channel=DirectorChannel(cfg,store,Mock(),Mock())
            self.addCleanup(channel.close)
            seen=[]
            def hc(args,**kwargs):
                seen.append(args[:2])
                result=({"terminals":[{"address":"t2"}]} if args[1]=="ls" else
                        dict(address="t2",parent="previous",state="live",cwd=tmp,labels={"process.action":a}))
                return subprocess.CompletedProcess(args,0,json.dumps(result))
            env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
            stale=Path(tmp)/"stale.cjs"
            stale.write_text("const fs=require('node:fs'),read=fs.readFileSync;"
                "fs.readFileSync=function(name,...rest){if(String(name).endsWith('/replies/response'))"
                "throw Object.assign(Error('stale mount entry'),{errno:-require('node:os').constants.errno.ESTALE});"
                "return read.call(this,name,...rest);};")
            env["NODE_OPTIONS"]="--require="+str(stale)
            program=Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            with patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                 patch("kit.runtime.herdr.owned_session",side_effect=lambda *args:owned_session(*args,run=hc)), \
                 subprocess.Popen([program,"session",a],env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as child:
                try:
                    for _ in range(120):
                        channel.process(area)
                        # A restarted Director's mount can retain the prior shared directory entry.
                        response=area/"replies/response"
                        if response.exists():
                            ticket=json.loads(response.read_bytes())["nonce"]
                            self.assertEqual((response.parent/ticket).read_bytes(),response.read_bytes())
                            response.unlink()
                        if child.poll() is not None:break
                        time.sleep(.02)
                    out,err=child.communicate(timeout=2)
                    self.assertEqual(child.returncode,0,err)
                finally:
                    if child.poll() is None:child.kill()
            self.assertEqual(json.loads(out),dict(project="r",issue=31,stage="qa",terminal="t2",receipt=a,
                                                  delivery="acknowledged",herdr="live"))
            self.assertEqual(seen,[["hc","ls"],["hc","get"]])
            self.assertEqual(store.state["actions"],{a:action})
            for bad in (dict(store.state,epoch=2),dict(store.state,project="other")):
                with self.assertRaises(Refused):owned_session(cfg,bad,owner,a,hc)
            self.assertEqual(len(seen),2)
    def test_director_reads_imported_review_count_after_restart_without_requesting_a_reviewer(self):
        from test_effects import MemoryStore
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="m",worktree=tmp,witness=tmp+"/head",workerImage="image")
            receipt="d"*64
            mount_mailbox(cfg,receipt,["docker","run","image"])
            area=mailbox(cfg,receipt)
            store=MemoryStore()
            owner=dict(machine="m",terminal="t1")
            last=dict(candidate="b"*64,result="rejected",feedback="The interrupted runner stays alive.")
            store.state.update(owner=owner,directorLaunch=dict(owner,id=receipt,state="launched"),
                               planHistory={"1962":dict(initial="a"*64,turns=6,completed=["a"*64,"b"*64],latest=last)})
            channel=DirectorChannel(cfg,store,Mock(),Mock())
            self.addCleanup(channel.close)
            env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
            cmd=Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            with patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                    subprocess.Popen([cmd,"review-evidence","1962"],env=env,stdout=subprocess.PIPE,text=True) as child:
                try:
                    for _ in range(120):
                        channel.process(area)
                        if child.poll() is not None:
                            break
                        time.sleep(.02)
                    output=json.loads(child.communicate(timeout=2)[0])
                finally:
                    if child.poll() is None:
                        child.kill()
            self.assertEqual(output["planReview"],dict(turnsUsed=6,changedRevisions=1,completeHistory=True,latest=last))
            self.assertEqual(store.state["actions"],{})

    def test_review_evidence_for_an_adopted_pr_reads_receipts_and_scope_without_dispatch(self):
        from test_effects import MemoryStore
        from kit.runtime.directions import record_direction
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="m",worktree=tmp,witness=tmp+"/head",workerImage="image")
            launch="d"*64
            mount_mailbox(cfg,launch,["docker","run","image"])
            area=mailbox(cfg,launch)
            store=MemoryStore()
            owner=dict(machine="m",terminal="t1")
            store.state.update(owner=owner,directorLaunch=dict(owner,id=launch,state="launched"),
                               migrationInventory={"413":dict(pr=440,head="a"*40)})
            from kit.runtime.plans import save_bytes
            report={"criteria":[{"criterion":"Render the label","result":"failed","evidence":"Label missing"}]}
            digest=save_bytes(Path(cfg["witness"]).with_suffix(".qa-evidence"),json.dumps(report).encode())
            qa=dict(id="q",issue=413,existingPr=440,stage="qa",status="settled",
                    disposition="revision-required",inputHead="a"*40,assessment=digest)
            store.state["actions"]={"q":qa,"other":dict(qa,id="other",issue=412)}
            direction=record_direction(cfg,store,dict(scope=dict(issue=413,action="conformance"),
                instruction="Keep the two incidental findings in backlog.",source="owner comment",supersedes=None))
            channel=DirectorChannel(cfg,store,Mock(),Mock())
            self.addCleanup(channel.close)
            tip=store.tip
            with patch("kit.runtime.director_channel.find_director",return_value="t1"):
                (area/"requests/request").write_text(json.dumps(dict(nonce=str(uuid4()),operation="review-evidence",issue=413)))
                channel.process(area)
            result=json.loads((area/"replies/response").read_bytes())["result"]
            self.assertEqual((result["pr"],result["observedHead"]),(440,"a"*40))
            self.assertEqual([row["id"] for row in result["reviews"]],["q"])
            self.assertEqual((result["reviews"][0]["report"],result["reviews"][0]["assessment"]),(report,digest))
            self.assertEqual([row["id"] for row in result["directions"]],[direction["id"]])
            self.assertEqual(store.tip,tip)

    def test_director_can_read_but_cannot_author_an_owner_instruction(self):
        from kit.runtime.directions import record_direction
        from test_effects import MemoryStore
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="m",worktree=tmp,witness=tmp+"/head",workerImage="image")
            receipt="d"*64
            mount_mailbox(cfg,receipt,["docker","run","image"])
            area=mailbox(cfg,receipt)
            store=MemoryStore()
            owner=dict(machine="m",terminal="t1")
            store.state.update(owner=owner,directorLaunch=dict(owner,id=receipt,state="launched"))
            instruction=record_direction(cfg,store,dict(source="operator record",instruction="Keep the pilot paused.",
                                                        scope="project",supersedes=None))
            channel=DirectorChannel(cfg,store,Mock(),Mock())
            env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
            cmd=Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            try:
                with patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                        subprocess.Popen([cmd,"direction",instruction["id"]],env=env,stdout=subprocess.PIPE,text=True) as child:
                    try:
                        for _ in range(100):
                            channel.process(area)
                            if child.poll() is not None:
                                break
                            time.sleep(.02)
                        self.assertEqual(json.loads(child.communicate(timeout=2)[0]),instruction)
                    finally:
                        if child.poll() is None:
                            child.kill()
                (area/"requests/request").write_text(json.dumps(dict(nonce=str(uuid4()),operation="record-direction")))
                with self.assertRaises(Refused):
                    request_at(area/"requests/request")
            finally:
                channel.close()
    def test_normal_next_returns_newly_registered_scope_even_though_registration_changed_the_claims(self):
        from test_effects import MemoryStore
        store=MemoryStore()
        store.state.update(owner=dict(machine="m"),scopeIntake=dict(issue=1,since="2026-11-30T00:00:00+00:00"))
        row=dict(issue=2,status="Planned",parent=5,item="item",project="P",iteration="week")
        tracker=dict(iterationField="Iteration",statusField="Status")
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/".process").mkdir()
            (Path(tmp)/".process/project.json").write_text(json.dumps(dict(tracker=tracker)))
            cfg=dict(machine="m",project="r",witness=tmp+"/head",worktree=tmp,automaticSources=True,dispatchEnabled=True)
            broker=Mock()
            broker.capacity.return_value=(3,["t1"])
            channel=DirectorChannel(cfg,store,broker,Mock())
            query=Mock(return_value=(dict(createdAt="2026-12-02T00:00:00Z",closedByPullRequestsReferences=dict(totalCount=0)),["AC1"]))
            from kit.runtime.scope_intake import register_selected
            def register(*args):
                return register_selected(*args,observe=query,ready=lambda *_:True)
            try:
                with patch("kit.runtime.director_channel.project_binding",return_value=dict(slug="r",root=tmp,project=dict(tracker=tracker))), \
                        patch("kit.runtime.director_channel.selection_queue",return_value=dict(issues=[row],iteration="week")), \
                        patch("kit.runtime.director_channel.register_selected",side_effect=register):
                    from kit.runtime.dispatch import Refused
                    with patch.object(channel,"enabled",return_value=False):
                        with self.assertRaisesRegex(Refused,"selection lost its authorized owner"):
                            channel.select([],set(),set(),store.read()[1]["epoch"])
                    self.assertNotIn("2",store.read()[1].get("tasks",{}))
                    packet=dict(nonce="nonce",streams=[])
                    self.assertIsNone(channel.next_task(packet,store.read()[1]))
                    channel.selection[2].result(timeout=3)
                    broker.capacity.return_value=(3,["t1","t2","t3"])
                    result=channel.next_task(packet,store.read()[1])
                    self.assertEqual((result["next"],result["issue"]),("dispatch",2))
                    self.assertEqual(store.read()[1]["tasks"]["2"]["scope_evidence"],result["scope"])
            finally:
                channel.close()

    def test_director_requests_one_read_only_selection_without_blocking_the_broker(self):
        from threading import Event
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="owner/project", machine="m", worktree=tmp, witness=tmp+"/head",workerImage="image")
            receipt = "f"*64
            mount_mailbox(cfg,receipt,["docker","run","image","codex"])
            area = mailbox(cfg,receipt)
            owner = dict(machine="m",terminal="t1")
            state = dict(owner=owner, epoch=7, actions={}, tasks={"42":{"stage":"plan"},"43":{"stage":"completion"},
                                                                 "44":{"stage":"complete"}},
                         directorLaunch=dict(id=receipt, state="launched", **owner))
            store, broker = Mock(), Mock()
            store.read.return_value = ("tip",state)
            broker.capacity.return_value = (3,["t1"])
            channel = DirectorChannel(cfg,store,broker,Mock())
            release, entered = Event(), Event()
            broker.capacity.return_value=(3,["t1","t2","t3"])
            with patch.object(channel,"select") as full:
                self.assertEqual(channel.next_task(dict(nonce="full",streams=[]),state),
                                 dict(next="no-eligible-task",reason="project issue cap reached"))
                full.assert_not_called()
            broker.capacity.return_value=(3,["t1"])
            def observe(streams, claimed, active,epoch):
                self.assertEqual(epoch,7)
                self.assertEqual((streams,claimed,active),(("stream:tools",),{42,43,44},{42,43}))
                entered.set()
                if not release.wait(4):
                    raise RuntimeError("selection blocked the mailbox")
                return dict(issue=20,next="register-scope")
            env = dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
            cmd = Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            with patch.object(channel,"select",side_effect=observe) as select, \
                    patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                    subprocess.Popen([cmd,"next","stream:tools"],env=env,stdout=subprocess.PIPE,text=True) as process:
                try:
                    for _ in range(100):
                        channel.process(area)
                        if entered.wait(.02):
                            break
                    self.assertTrue(entered.is_set())
                    pending = channel.selection[2]
                    self.assertEqual(channel.next_task(dict(nonce="paused",streams=[]),
                        dict(state,taskIntakePaused=True))["next"],"no-eligible-task")
                    self.assertIsNone(channel.next_task(dict(nonce="resumed",streams=[]),state))
                    self.assertIs(channel.selection[2],pending)
                    channel.process(area)
                    self.assertFalse((area/"replies/response").exists())
                    release.set()
                    for _ in range(100):
                        channel.process(area)
                        if (area/"replies/response").exists():
                            break
                        time.sleep(.02)
                    self.assertEqual(json.loads(process.communicate(timeout=3)[0]),dict(issue=20,next="register-scope"))
                    select.assert_called_once()
                    store.append.assert_not_called()
                    broker.apply.assert_not_called()
                finally:
                    release.set()
                    channel.close()
                    if process.poll() is None:
                        process.kill()

    def test_registered_director_reads_its_correlated_answer_after_clear(self):
        from kit.runtime.plans import save_bytes
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="p",machine="m",worktree=tmp,witness=tmp+"/head",workerImage="image")
            receipt, qid = "c"*64, "a"*64
            mount_mailbox(cfg,receipt,["docker","run","image","codex"])
            area = mailbox(cfg,receipt)
            digest = save_bytes(Path(tmp)/"head.alerts",b"Inspect the approved measurement")
            state = dict(owner=dict(machine="m",terminal="t1"),questions={qid:dict(issue=9,state="answered",answer=digest)},
                         directorLaunch=dict(id=receipt,state="launched",machine="m",terminal="t1"))
            store = Mock()
            store.read.return_value = ("tip",state)
            channel = DirectorChannel(cfg,store,Mock(),Mock())
            env = dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
            cmd = Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            with subprocess.Popen([cmd,"answer",qid],env=env,text=True,stdout=subprocess.PIPE) as process:
                try:
                    with patch("kit.runtime.director_channel.find_director",return_value="t1"):
                        for _ in range(100):
                            channel.process(area)
                            if (area/"replies/response").exists():
                                break
                            time.sleep(.02)
                    answer = json.loads(process.communicate(timeout=3)[0])
                    self.assertEqual(answer,dict(id=qid,issue=9,answer="Inspect the approved measurement",applied=False))
                finally:
                    if process.poll() is None:
                        process.kill()

    def test_running_broker_returns_stop_without_sending_or_spending_a_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="p", machine="m", worktree=tmp, witness=tmp+"/head", workerImage="image")
            receipt = "c"*64
            mount_mailbox(cfg,receipt,["docker","run","image","codex"])
            area = mailbox(cfg,receipt)
            state = new_state("p")
            state.update(epoch=1,owner=dict(machine="m",terminal="t1"),
                         directorLaunch=dict(id=receipt,state="launched",machine="m",terminal="t1"))
            begin_task(state,9,["AC1"])
            stop = dict(stage="plan",receipt="b"*64,finding="f"*64)
            state["tasks"]["9"].update(scope_evidence="s",candidatePlan="new",reviewStop=stop)
            state["actions"][stop["receipt"]] = {"plan":"old"}
            state["stages"]["9/plan"] = ["a"*64,stop["receipt"]]
            store = Mock()
            store.read.return_value = ("tip",state)
            broker = Mock()
            channel = DirectorChannel(cfg,store,broker,Mock())
            packet = dict(nonce=str(uuid4()),operation="dispatch",issue=9)
            (area/"requests/request").write_text(json.dumps(packet))
            with patch("kit.runtime.director_channel.find_director",return_value="t1"):
                channel.process(area)
                channel.process(area)
            reply = json.loads((area/"replies/response").read_text())
            self.assertFalse(reply["accepted"])
            self.assertEqual(reply["stop"]["next"],"await-governor-receipt")
            self.assertEqual(reply["stop"]["receipt"],stop["receipt"])
            broker.apply.assert_not_called()
            store.append.assert_not_called()

    def test_stopped_dispatch_returns_the_named_handoff_with_exit_five(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox, replies = root/"in", root/"out"
            inbox.mkdir()
            replies.mkdir()
            program = Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            env = dict(os.environ, PROCESS_DIRECTOR_REQUESTS=str(inbox), PROCESS_DIRECTOR_REPLIES=str(replies))
            proc = subprocess.Popen([program,"dispatch","9"],env=env,text=True,stdout=subprocess.PIPE)
            try:
                for _ in range(100):
                    if (inbox/"request").exists():
                        break
                    time.sleep(.02)
                event = request_at(inbox/"request")
                stop = {"issue":9,"stage":"plan","next":"await-governor-receipt","receipt":"registered"}
                staged = replies/"staging"
                staged.write_text(json.dumps(dict(nonce=event["nonce"],accepted=False,stop=stop)))
                staged.rename(replies/"response")
                self.assertEqual(json.loads(proc.communicate(timeout=3)[0]), stop)
                self.assertEqual(proc.returncode, 5)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
    def test_replayed_director_request_never_dispatches_the_next_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            state = new_state("p")
            state["epoch"] = 1
            begin_task(state,2,["AC1"])
            packet = {"issue":2,"nonce":"old"}
            with self.assertRaises(Refused):
                bind_dispatch(area,packet,state)
            from kit.runtime.migration import history_baseline
            state["tasks"]["2"].update(scope_evidence="a"*64,historyBaseline=history_baseline({"newTask":True}))
            self.assertEqual(bind_dispatch(area,dict(packet,nonce="draft"),state),(None,"refinement"))
            state["tasks"]["2"]["candidatePlan"]="b"*64
            self.assertEqual(bind_dispatch(area,packet,state),(None,"plan"))
            action = admitted_stage(state,2,"plan","director/old",1)
            acknowledge(state,action["id"],1,"t1")
            finish_stage(state,2,action["id"],1,"approved")
            self.assertEqual(bind_dispatch(area,packet,state),(action,None))
            self.assertEqual(bind_dispatch(area,dict(packet,nonce="fresh"),state),(None,"development"))

    def test_executable_reads_only_its_own_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="project", witness=tmp+"/head", workerImage="image")
            receipt = "a"*64
            argv = mount_mailbox(cfg, receipt, ["docker", "run", "image", "codex"])
            self.assertTrue(any("/run/process-replies,readonly" in arg for arg in argv))
            area = mailbox(cfg, receipt)
            kit = area / "worker-kit"
            self.assertIn(f"type=bind,source={kit},target=/run/process-kit,readonly",argv)
            self.assertIn(f"type=bind,source={kit}/bin/process-director,target=/usr/local/bin/process-director,readonly",argv)
            self.assertFalse((kit/"state").exists())
            env = dict(os.environ, PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),
                       PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
            program = Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            self.assertNotEqual(subprocess.run([program,"dispatch"], env=env, capture_output=True).returncode, 0)
            response = area/"replies/response"
            response.write_text(json.dumps(dict(nonce="stale", accepted=True, result="wrong")))
            with subprocess.Popen([program, "resume"], env=env, stdout=subprocess.PIPE, text=True) as cli:
                try:
                    for _ in range(100):
                        if (area/"requests/request").exists():
                            break
                        time.sleep(.02)
                    packet = request_at(area/"requests/request")
                    self.assertEqual(packet["operation"], "resume")
                    staged = response.with_suffix(".new")
                    staged.write_text(json.dumps(dict(nonce=packet["nonce"], accepted=True, result="current")))
                    os.replace(staged, response)
                    self.assertEqual(json.loads(cli.communicate(timeout=3)[0]), "current")
                finally:
                    if cli.poll() is None:
                        cli.kill()

    def test_reader_refuses_extra_controls_and_oversized_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"request"
            for data in ('{"operation":"start","nonce":"","machine":"other"}', "a"*257):
                path.write_text(data)
                with self.assertRaises(Refused):
                    request_at(path)
