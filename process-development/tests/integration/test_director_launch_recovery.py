"""Interrupt launch on either side of transport, then resume from an empty Director context."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.authority import Authority
from kit.runtime.broker import Broker
from kit.runtime.director_channel import DirectorChannel, mailbox, mount_mailbox
from kit.runtime.dispatch import new_state
from kit.runtime.directions import record_direction
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.workflow import begin_task
from test_director_split import director_command
from recovery_fixture import recovery_sources


class DirectorLaunchRecoveryTests(unittest.TestCase):
    def test_started_director_dispatches_after_capacity_returns_and_escalates_only_the_overdue_task(self):
        from kit.runtime.monitor import DeliveryWatch
        from kit.runtime.task_recovery import reconcile_task_actions
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            key=root/"key"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            signers=root/"signers"
            signers.write_text("process-owner,process-journal "+key.with_suffix(".pub").read_text())
            authority=Authority(signers)
            remote=root/"journal.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            store=SignedJournal(Journal(root/"cache",str(remote)),"fixture",authority,key)
            owner=dict(machine="host",terminal="t1")
            launch="b"*64
            cfg=dict(project="fixture",machine="host",worktree=tmp,witness=str(root/"head"),
                     automaticSources=True,dispatchEnabled=True,workerImage="fixture-image",
                     directorSigningKey=str(key),targets={"plan":dict(role="reviewer")},acknowledgmentDeadlineSeconds=10)
            state=new_state("fixture")
            state.update(owner=owner,epoch=1,directorBootstrap=dict(epoch=1),
                         directorLaunch=dict(owner,id=launch,state="launched"))
            for issue in (40,41,42):
                begin_task(state,issue,["Implement the recorded behavior."])
                state["tasks"][str(issue)].update(scope_evidence="scope",candidatePlan="c"*64,
                                                  historyBaseline={"remaining":{"plan":5}})
            state["tasks"]["42"]["stage"]="verify-task-completion"
            store.append(None,state)
            record_direction(cfg,store,dict(scope={"issue":40,"action":"plan"},source="owner/hold",
                             supersedes=None,effect="hold-dispatch",instruction="Hold this review."))
            mount_mailbox(cfg,launch,["docker","run","fixture-image"])
            clock=[10]
            messages=[]
            workers=[]
            occupied={"t1","t2","t3"}  # t3 is another worker nobody records: it and the Director hold the two seats (a Task at verify-task-completion holds none)
            def send(action):
                workers.append(action["issue"])
                return "t3"
            def notify(argv,**kwargs):
                messages.append(argv)
                return subprocess.CompletedProcess(argv,0)
            def tick():
                broker=Broker("fixture",store,authority,{"plan":send},machine="host",capacity=lambda:(2,occupied))
                channel=DirectorChannel(cfg,store,broker,authority,team_transport=send)
                watch=DeliveryWatch(cfg,store,lambda:True,{},director=channel)
                try:
                    with patch("kit.runtime.task_recovery.reconcile_task_actions",
                               side_effect=lambda ch:reconcile_task_actions(ch,clock=lambda:clock[0],
                                                   locate=lambda *_:"t1",send=notify)):
                        watch.advance()
                finally:
                    watch.pool.shutdown()
                    channel.close()
            tick()
            self.assertEqual(workers,[])
            rows=store.read()[1]["taskRecovery"]
            self.assertEqual(rows["40"]["next"],"observe-owner-release")
            self.assertEqual((rows["41"]["due"],rows["42"]["escalationOwner"]),(20,"t1"))
            tip,live=store.read()
            live["issueTeams"]={"42":"lead"}
            live["actions"]["lead"]=dict(id="lead",issue=42,stage="issue-team",status="acknowledged",
                                         epoch=1,terminal="t2")
            store.append(tip,live)
            clock[0]=21
            tick()
            tick()
            self.assertEqual(len(messages),1)
            self.assertEqual(messages[0][-2:],["t2","resume"])
            clock[0]=32
            tick()
            state=store.read()[1]
            # the unanswered reminder is delivered again; no owner question is opened
            self.assertEqual((len(messages),messages[-1][-2:]),(2,["t2","resume"]))
            self.assertNotIn("fallback",state["taskRecovery"]["42"])
            self.assertEqual(state.get("questions",{}),{})
            self.assertEqual(state["taskRecovery"]["42"]["due"],20)
            tip,live=store.read()
            live["tasks"]["42"]["stage"]="complete"
            live["actions"]["lead"].update(status="settled",disposition="approved")
            store.append(tip,live)
            occupied.remove("t3")
            tick()
            self.assertEqual(workers,[41])
            live=store.read()[1]
            self.assertEqual(live["actions"][live["issueTeams"]["41"]]["stage"],"issue-team")

    def test_resume_reconciles_before_and_after_transport_without_a_second_worker(self):
        for when in ("before-send", "claimed-before-send", "after-send", "uninterrupted"):
            with self.subTest(when=when), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                key=root/"key"
                subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
                signers=root/"signers"
                signers.write_text("process-owner,process-journal "+key.with_suffix(".pub").read_text())
                auth=Authority(signers)
                remote=root/"journal.git"
                subprocess.run(["git","init","--bare","-q",remote],check=True)
                store=SignedJournal(Journal(root/"cache",str(remote)),"fixture",auth,key)
                owner=dict(machine="host",terminal="t1")
                director="b"*64
                cfg=dict(project="fixture",machine="host",worktree=tmp,witness=str(root/"head"),
                         automaticSources=True,dispatchEnabled=True,workerImage="fixture-image",
                         directorSigningKey=str(key),targets={"plan":dict(role="reviewer")})
                state=new_state("fixture")
                state.update(owner=owner,epoch=1,directorLaunch=dict(owner,id=director,state="launched"))
                begin_task(state,40,["Implement the recorded behavior."])
                state["tasks"]["40"].update(scope_evidence="scope",candidatePlan="c"*64,
                                            historyBaseline={"remaining":{"plan":5}})
                store.append(None,state)
                sent=[]
                calls=[]
                occupied={"t1","t2","t3","t4"}
                def send(action):
                    calls.append(action["id"])
                    if when=="claimed-before-send":
                        raise ConnectionError("lost sender after claiming transport")
                    sent.append(action["id"])
                    if when=="after-send":
                        raise ConnectionError("lost external launch reply")
                    return "t5"
                def fresh():
                    broker=Broker("fixture",store,auth,{"plan":send},machine="host",capacity=lambda:(5,occupied))
                    channel=DirectorChannel(cfg,store,broker,auth,team_transport=send)
                    self.addCleanup(channel.close)
                    return channel
                channel=fresh()
                mount_mailbox(cfg,director,["docker","run","fixture-image"])
                box=mailbox(cfg,director)
                def observe(receipt,parent,cwd):
                    self.assertEqual((parent,cwd),("t1",tmp))
                    return "t5" if receipt in sent else None
                with recovery_sources("fixture",lambda key:observe(key,"t1",tmp)), \
                        patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                        patch("kit.runtime.herdr.find_launch",side_effect=observe):
                    original_append=store.append
                    def interrupt(revision, proposed):
                        tip=original_append(revision,proposed)
                        if any(row.get("transport")=="not-sent" for row in proposed["actions"].values()):
                            raise ConnectionError("lost reply after durable reservation")
                        return tip
                    if when=="uninterrupted":
                        director_command(channel,box,"dispatch","40")
                    else:
                        # Inject below the verified Director entry, at the journal/transport boundary.
                        with patch.object(store,"append",interrupt if when=="before-send" else original_append), \
                                self.assertRaisesRegex(ConnectionError,"lost"):
                            director_command(channel,box,"dispatch","40")
                    channel.close()
                    channel=fresh()
                    if when=="claimed-before-send":
                        for _ in range(2):
                            director_command(channel,box,"resume")
                            action,=store.read()[1]["actions"].values()
                            self.assertEqual((action["status"],action["transport"]),("reserved","send-claimed"))
                            self.assertEqual((calls,sent),([action["id"]],[]))
                        continue
                    if when=="before-send":
                        self.assertEqual(sent,[])
                        hold=record_direction(cfg,store,dict(scope={"issue":40,"action":"plan"},
                            instruction="Hold this plan review until the fixture is available.",
                            source="owner/fixture-hold",supersedes=None,effect="hold-dispatch"))
                        result=director_command(channel,box,"resume")
                        self.assertEqual(sent,[])
                        self.assertEqual(result["brief"]["direction_history_count"],1)
                        record_direction(cfg,store,dict(scope=hold["scope"],source="owner/fixture-ready",
                            instruction="The fixture is available. Release the plan review.",supersedes=hold["id"]))
                        occupied.add("t6")
                        director_command(channel,box,"resume")
                        self.assertEqual(sent,[])
                        occupied.remove("t6")
                    for _ in range(2):
                        result=director_command(channel,box,"resume")
                        self.assertEqual(result["brief"]["owner"],owner)
                        action,=store.read()[1]["actions"].values()
                        self.assertEqual((action["status"],action.get("terminal")),("launched","t5"))
                        self.assertEqual(sent,[action["id"]])
                        self.assertEqual(calls,sent)
