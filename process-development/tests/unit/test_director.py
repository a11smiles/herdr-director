import unittest
import json
import subprocess
from unittest.mock import Mock, patch
from kit.runtime.director import automation_window, finished_local_director
from kit.runtime.broker import Broker
from kit.runtime.director import claim, available_slots, open_session, retire
from test_effects import MemoryStore
from kit.runtime.dispatch import new_state, reserve, acknowledge, settle, Refused


def fresh_state(project):
    """A new dispatch state used as test setup (not the subject of the test)."""
    return new_state(project)


class DirectorTests(unittest.TestCase):
    def test_a_second_project_terminal_reuses_the_existing_director_without_a_new_launch(self):
        from kit.runtime.broker_cli import attach_director
        store=MemoryStore()
        owner=dict(machine="mac",terminal="t1")
        store.state["owner"]=owner
        with patch.dict("os.environ",HC_TERMINAL_ID="t5"), patch("kit.runtime.broker_cli.subprocess.run") as runner:
            result=attach_director(dict(machine="mac",worktree="/project"),store,"t5")
        self.assertEqual(result,dict(state="owned",**owner))
        self.assertEqual(store.tip,0)
        runner.assert_not_called()

    def test_an_assigned_worker_cannot_take_director_ownership(self):
        from kit.runtime.broker_cli import attach_director
        store=MemoryStore()
        info=dict(created_ms=1,status=dict(app="codex"),foreground=dict(pid=10),labels={"process.action":"a"*64})
        with patch.dict("os.environ",HC_TERMINAL_ID="t5"), patch("kit.runtime.broker_cli.verify_director_session",return_value=info):
            with self.assertRaisesRegex(Refused,"live project agent"):
                attach_director(dict(machine="mac",worktree="/project"),store,"t5")
        self.assertEqual(store.tip,0)
        self.assertFalse(store.state.get("directorLaunch"))
        cfg=dict(machine="mac",worktree="/project")
        live=dict(created_ms=1,status=dict(app="codex"),foreground=dict(pid=10),labels={})
        def refused(name,message,info=live,terminal="t5",environ="t5",edit=None):
            fresh=MemoryStore()
            if edit:
                edit(fresh.state)
            with self.subTest(name), patch.dict("os.environ",HC_TERMINAL_ID=environ), \
                    patch("kit.runtime.broker_cli.verify_director_session",return_value=info), \
                    patch("kit.runtime.broker_cli.caller_identity",return_value=info.get("identity","agent")), \
                    patch("kit.runtime.broker_cli.finished_local_launch",return_value=False):
                with self.assertRaisesRegex(Refused,message):
                    attach_director(cfg,fresh,terminal)
            self.assertEqual(fresh.tip,0)
        refused("another terminal","requires the calling Herdr terminal",environ="t9")
        refused("uncommissioned","commission project",edit=lambda st:st.clear())
        refused("another handoff owner","another machine owns the handoff",edit=lambda st:st.update(
            owner=None,retirement=dict(successor="other")))
        refused("no agent","live project agent",info=dict(live,identity=None))
        refused("foreign director","belongs to another Director",info=dict(live,labels={"process.director":"b"*64}))
        refused("pending elsewhere","another Director attachment is pending",
                info=dict(live,labels={"process.director":"c"*64}),edit=lambda st:st.update(
                    owner=None,directorLaunch=dict(id="c"*64,machine="mac",state="attaching",terminal="t7",caller="agent")))
        # a launch already recorded for another machine's start is returned instead of attached to
        recorded=dict(id="d"*64,machine="other",state="launched",terminal="t7",caller="agent")
        fresh=MemoryStore()
        fresh.state.update(owner=None,directorLaunch=recorded)
        with patch.dict("os.environ",HC_TERMINAL_ID="t5"), patch("kit.runtime.broker_cli.finished_local_launch",return_value=False):
            self.assertEqual(attach_director(cfg,fresh,"t5"),recorded)
        # a reserved launch is opened through the launch path rather than attached
        reserved=MemoryStore()
        reserved.state.update(owner=None,directorLaunch=dict(id="e"*64,machine="mac",state="reserved"))
        with patch.dict("os.environ",HC_TERMINAL_ID="t5"), patch("kit.runtime.broker_cli.open_director",return_value="opened") as opened:
            self.assertEqual(attach_director(cfg,reserved,"t5"),"opened")
        opened.assert_called_once_with(cfg,reserved)

    def test_attach_starts_in_calling_session_and_reuses_it_at_capacity(self):
        from kit.runtime.broker_cli import attach_director
        from kit.runtime.machine_capacity import MachineJournal
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="org/project",machine="mac",worktree=tmp,witness=str(Path(tmp)/"head"))
            store=MachineJournal(MemoryStore(),Path(tmp)/"admission",cfg["project"],"mac",lambda:(1,{"t1"}))
            info=dict(created_ms=1,status=dict(app="claude-code"),foreground=dict(pid=12),labels={})
            def label(args,**kwargs):
                self.assertEqual(args[:3],["hc","label","t1"])
                info["labels"]["process.director"]=args[3].split("=",1)[1]
            with patch.dict("os.environ",HC_TERMINAL_ID="t1"), patch("kit.runtime.broker_cli.verify_director_session",return_value=info), patch("kit.runtime.broker_cli.subprocess.run",side_effect=label) as run:
                record=attach_director(cfg,store,"t1")
                self.assertEqual(record["terminal"],"t1")
                self.assertEqual(record["state"],"launched")
                run.assert_called_once()
                with patch("kit.runtime.broker_cli.finished_local_launch",return_value=False):
                    self.assertEqual(attach_director(cfg,store,"t1"),record)
                run.assert_called_once()
            # a replacement session takes over the label of a finished launch, and a lost race is retried a bounded number of times
            from kit.runtime.journal import Conflict
            replaced=MemoryStore()
            replaced.state.update(owner=None,directorLaunch=dict(record,terminal="t1",caller="gone",state="attaching"))
            relabel=dict(info,labels={"process.director":record["id"]})
            with patch.dict("os.environ",HC_TERMINAL_ID="t1"), patch("kit.runtime.broker_cli.verify_director_session",return_value=relabel), \
                    patch("kit.runtime.broker_cli.caller_identity",return_value="agent-2"), \
                    patch("kit.runtime.broker_cli.finished_local_launch",return_value=True), \
                    patch("kit.runtime.broker_cli.subprocess.run",side_effect=lambda args,**kw:relabel["labels"].update(
                        {"process.director":args[3].split("=",1)[1]})):
                fresh=attach_director(cfg,replaced,"t1")
            self.assertEqual((fresh["state"],fresh["caller"],fresh["replaced"]),("launched","agent-2",record["id"]))
            self.assertNotEqual(fresh["id"],record["id"])
            racing=Mock()
            racing.read.side_effect=lambda:(0,dict(new_state("r"),epoch=1,owner=None))
            racing.append.side_effect=Conflict()
            with patch.dict("os.environ",HC_TERMINAL_ID="t1"), patch("kit.runtime.broker_cli.verify_director_session",return_value=dict(info,labels={})), \
                    patch("kit.runtime.broker_cli.caller_identity",return_value="agent-3"), \
                    patch("kit.runtime.broker_cli.subprocess.run") as never:
                with self.assertRaises(Conflict):
                    attach_director(cfg,racing,"t1")
            self.assertEqual(racing.append.call_count,8)
            never.assert_not_called()

    def test_recoverable_terminal_counts_only_while_its_managed_program_is_running(self):
        from kit.runtime.director import active_director_program
        receipt="a"*64
        args=["python","-IB","supervisor","type=bind,source=/run/.director-project-"+receipt+"/requests,target=/run/process-requests"]
        info=dict(keep=True,pid=12,argv=args,foreground=dict(pid=12,argv=["/usr/bin/python",*args[1:]]))
        self.assertTrue(active_director_program(info,receipt))
        self.assertFalse(active_director_program(info,"b"*64))
        info["foreground"]=dict(pid=12,argv=["/bin/zsh","-l"])
        self.assertFalse(active_director_program(info,receipt))

    def test_a_director_launch_is_opened_once_and_replaced_only_when_unclaimed_and_gone(self):
        with self.subTest('unclaimed launch replaced once after terminal disappears'):
            store=MemoryStore()
            prior=dict(machine="mac",state="launched",terminal="t1",id="a"*64)
            store.state["directorLaunch"]=prior
            launch=Mock(return_value="t2")
            observe=Mock(side_effect=AssertionError("already recorded"))
            finished=lambda record: record["id"]==prior["id"]
            replacement=open_session(store,"mac",launch,observe,finished=finished)
            self.assertEqual(replacement["terminal"],"t2")
            self.assertNotEqual(replacement["id"],prior["id"])
            self.assertEqual(open_session(store,"mac",launch,observe,finished=finished),replacement)
            launch.assert_called_once_with(replacement["id"])
        with self.subTest('lost director reply requires readback and never launches a second'):
            db = MemoryStore()
            calls = []
            def lost(receipt):
                calls.append(receipt)
                raise ConnectionError("reply was lost")
            with self.assertRaises(ConnectionError):
                open_session(db,"mac",lost,lambda _:None)
            waiting = open_session(db,"mac",lost,lambda _:None)
            with self.assertRaises(Refused):
                claim(db.read()[1],"other","t4")
            self.assertEqual(waiting["state"],"reserved")
            self.assertEqual(open_session(db,"other",lost,lambda _:"t4"),waiting)
            self.assertEqual(open_session(db,"mac",lost,lambda _:"t2")["terminal"],"t2")
            tip, state = db.read()
            claim(state,"mac","t2")
            db.append(tip,state)
            self.assertEqual(open_session(db,"mac",lost,lambda _:None)["state"],"owned")
            self.assertEqual(len(calls),1)

    def test_a_launch_is_finished_only_for_the_exact_live_director(self):
        with self.subTest('reused address is not the previous director'):
            owner = dict(machine="mac",terminal="t1")
            state = dict(owner=owner,directorLaunch=dict(owner,state="launched",id="a"*64))
            cfg = dict(machine="mac",worktree="/project")
            caller = dict(address="t1",state="live",cwd="/project",labels={},keep=True)
            for matches in ([],[{"address":"t2"}]):
                run = Mock(side_effect=[subprocess.CompletedProcess([],0,stdout=json.dumps(reply))
                                        for reply in (caller,dict(terminals=matches))])
                self.assertEqual(finished_local_director(cfg,state,run),not matches)
        with self.subTest('removed owner requires exact not found and absent launch receipt'):
            owner = dict(machine="mac",terminal="t3yn")
            state = dict(owner=owner,directorLaunch=dict(owner,state="launched",id="a"*64))
            cfg = dict(machine="mac",worktree="/project")
            def missing(kind):
                return subprocess.CalledProcessError(3,["hc","get"],stderr=json.dumps(
                    {"error":{"kind":kind,"message":'no terminal "t3yn"'}}))
            for terminals in ([],[{"address":"t3yw"}]):
                run = Mock(side_effect=[missing("not_found"),subprocess.CompletedProcess([],0,
                    stdout=json.dumps({"terminals":terminals}))])
                self.assertEqual(finished_local_director(cfg,state,run),terminals == [])
                self.assertEqual(run.call_args.args[0],["hc","ls","--json","--label","process.director="+"a"*64])
            with self.assertRaises(subprocess.CalledProcessError):
                finished_local_director(cfg,state,Mock(side_effect=missing("unavailable")))
        with self.subTest('automation needs the live started director for the exact project'):
            cfg=dict(project="r",machine="mac",worktree="/project")
            owner=dict(machine="mac",terminal="t2")
            launch=dict(owner,state="launched",id="a"*64)
            state=dict(project="r",owner=owner,directorLaunch=launch)
            info=dict(address="t2",cwd="/project",state="live",labels={"process.director":"a"*64})
            def observe(*args,**kwargs):
                return subprocess.CompletedProcess(args,0,stdout=json.dumps(info))
            self.assertIsNone(automation_window(cfg,state,observe))
            launch["startedAtMs"]=123
            self.assertEqual(automation_window(cfg,state,observe),dict(terminal="t2",sinceMs=123))
            for override in (dict(cwd="/another"),dict(labels={}),dict(state="finished"),dict(address="t4"),dict(keep=True)):
                with self.subTest(override=override),patch.dict(info,override):
                    self.assertIsNone(automation_window(cfg,state,observe))
                    self.assertEqual(finished_local_director(cfg,state,observe),override==dict(state="finished"))

    def test_same_machine_restart_archives_stale_train_only_after_confirmed_director_exit(self):
        store=MemoryStore()
        old=dict(machine="mac",terminal="t1")
        slot="r/train-build/2026-12-07T19:17:00+00:00"
        job=dict(job="train-build",state="reserved",slot=slot)
        store.state.update(owner=old,directorLaunch=dict(old,state="launched",id="a"*64),jobs={slot:job})
        repair=dict(issue=41,repairPr=50,epoch=1,status="settled",repairPublication="pending")
        store.state["actions"]["repair"]=repair
        store.tip=1
        broker=Broker("r",store,Mock(),{},clock=lambda:100,machine="mac",premise_config=dict(machine="mac",worktree="/project"))
        event=dict(schema=1,operation="retire",project="r",revision=1,**old,successor="mac",expires=101)
        with patch("kit.runtime.broker.finished_local_director",return_value=False),self.assertRaises(Refused):
            broker.apply(event,"signature")
        with patch("kit.runtime.broker.finished_local_director",return_value=True):
            broker.apply(event,"signature")
        self.assertEqual(store.state["stoppedJobs"],{slot:job})
        self.assertFalse(store.state["jobs"])
        self.assertIsNone(store.state["owner"])
        with self.assertRaises(Refused):
            claim(store.read()[1],"mac","t1")
        owner=dict(machine="mac",terminal="t3")
        store.state["directorLaunch"]=dict(owner,state="launched",id="b"*64)
        broker.apply(dict(schema=1,operation="start",project="r",revision=store.tip,**owner,expires=101),"signature")
        self.assertEqual(store.state["directorLaunch"]["startedAtMs"],100000)
        self.assertEqual(store.state["owner"],owner)
        self.assertEqual(store.state["epoch"],repair["epoch"])
        self.assertEqual(store.state["actions"],{"repair":repair})
    def test_retirement_fences_outgoing_actor_until_designated_successor_claims(self):
        state = new_state("p")
        claim(state, "old", "t1")
        retire(state, "old", "t1", "new")
        for epoch in (1, 2):
            with self.assertRaises(Refused):
                reserve(state, 1, "qa", "send", epoch)
        with self.assertRaises(Refused):
            claim(state, "third", "t2")
        self.assertEqual(claim(state, "new", "t2"), 3)
        reserve(state, 1, "qa", "send", 3)

    def test_retirement_preserves_pending_job_and_worker(self):
        state = fresh_state("p")
        claim(state, "old", "t1")
        state["jobs"] = {"slot": {"state": "reserved"}}
        with self.assertRaises(Refused):
            retire(state, "old", "t1", "new")
        state["jobs"]["slot"]["state"] = "complete"
        reserve(state, 1, "plan", "send", 1)
        with self.assertRaises(Refused):
            retire(state, "old", "t1", "new")
        self.assertEqual(state["epoch"], 1)

    def test_successor_can_record_an_acknowledged_workers_result(self):
        s = new_state("sample")
        claim(s, "m1", "t1")
        action = reserve(s, 12, "qa", "initial review", 1)
        acknowledge(s, action["id"], 1, "t3")
        retire(s, "m1", "t1", "m2")
        claim(s, "m2", "t2")
        with self.assertRaises(Refused):
            settle(s, action["id"], 1, "approved")
        settle(s, action["id"], 3, "approved")
        self.assertEqual(action["disposition"], "approved")

    def test_start_twice_and_fence_prior_owner(self):
        s = new_state("sample")
        self.assertEqual(claim(s, "m1", "t1"), 1)
        self.assertEqual(claim(s, "m1", "t1"), 1)
        with self.assertRaises(Refused):
            claim(s, "m2", "t2")
        retire(s, "m1", "t1", "m2")
        self.assertEqual(claim(s, "m2", "t2"), 3)

    def test_uncertain_action_prevents_takeover(self):
        s = new_state("sample")
        claim(s, "m", "t")
        reserve(s, 1, "plan", "why", 1)
        with self.assertRaises(Refused):
            retire(s, "m", "t", "b")

    def test_parked_and_pending_sessions_count(self):
        self.assertEqual(
            available_slots(["waiting", "live"], ["live", "pending"], 3), 0
        )
        self.assertEqual(available_slots([], ["pending"], 3), 2)
        with self.assertRaises(Refused):
            available_slots([], [], False)
