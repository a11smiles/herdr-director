import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

from kit.runtime.director import (active_director_program,archive_stopped_jobs,caller_identity,claim,
                                  finished_local_director,finished_local_launch,next_bootstrap_cycle,occupied_issues,
                                  open_session,retire,available_slots)
from kit.runtime.dispatch import Refused
from kit.runtime.herdr import live_terminals
from kit.runtime.journal import Conflict
from test_effects import MemoryStore


def reply(**fields):
    return subprocess.CompletedProcess([],0,stdout=json.dumps(fields))


class DirectorProgramTests(unittest.TestCase):
    def test_caller_and_program_identity_accept_only_the_recorded_foreground(self):
        info=dict(foreground=dict(pid=9),status=dict(app="codex"),created_ms=5)
        self.assertEqual(caller_identity(info),dict(created=5,pid=9,app="codex"))
        for label,change in (("unknown app",lambda i:i["status"].update(app="vim")),
                             ("no pid",lambda i:i["foreground"].update(pid=0)),
                             ("boolean pid",lambda i:i["foreground"].update(pid=True)),
                             ("no start time",lambda i:i.update(created_ms="5")),
                             ("no foreground",lambda i:i.pop("foreground"))):
            with self.subTest(label):
                changed={k:dict(v) if isinstance(v,dict) else v for k,v in info.items()}
                change(changed)
                self.assertIsNone(caller_identity(changed))
        self.assertTrue(active_director_program({},"r"))
        self.assertFalse(active_director_program(dict(keep=True,pid=0,argv=["a","b"]),"r"))
        self.assertFalse(active_director_program(dict(keep=True,pid=3,argv=["a"],foreground=dict(pid=3,argv=["a"])),"r"))


class FinishedLaunchTests(unittest.TestCase):
    def test_a_launch_is_finished_only_when_its_exact_terminal_or_receipt_is_gone(self):
        cfg=dict(machine="mac",worktree="/project")
        base=dict(machine="mac",state="launched",terminal="t1",id="a"*64)
        owner=dict(machine="mac",terminal="t1")
        self.assertFalse(finished_local_director(cfg,dict(directorLaunch=dict(base,state="reserved"),owner=owner)))
        self.assertFalse(finished_local_director(cfg,dict(directorLaunch=dict(base,machine="other"),owner=owner)))
        self.assertFalse(finished_local_director(cfg,{}))
        self.assertFalse(finished_local_launch(cfg,dict(base,state="reserved")))
        self.assertFalse(finished_local_launch(cfg,dict(base,id="")))
        caller=dict(created=1,pid=4,app="codex")
        live=dict(address="t1",state="live",foreground=dict(pid=4),status=dict(app="codex"),created_ms=1)
        mine={"process.director":"a"*64}
        for label,launch,info,checkout,expected in (
                ("other address",base,dict(address="t9",labels={}),True,False),
                ("labels malformed",base,dict(address="t1",labels=[]),True,False),
                ("attaching caller live",dict(base,state="attaching",caller=caller),dict(live,labels={}),True,False),
                ("same caller live",dict(base,caller=caller),dict(live,labels=mine),True,False),
                ("replaced caller live",dict(base,caller=dict(caller,pid=5)),dict(live,labels=mine),True,True),
                ("finished elsewhere",base,dict(address="t1",labels=mine,state="finished",cwd="/else"),False,False),
                ("finished here",base,dict(address="t1",labels=mine,state="finished",cwd="/project"),True,True)):
            with self.subTest(label), patch("kit.runtime.director.director_checkout",return_value=checkout):
                run=Mock(side_effect=[reply(**info),reply(terminals=[])])
                self.assertEqual(finished_local_launch(cfg,launch,run),expected)
        slash=dict(base,terminal="w/t1")
        self.assertFalse(finished_local_launch(cfg,slash,Mock(return_value=reply(address="w/t1",labels={}))))
        error=subprocess.CalledProcessError(3,["hc"],stderr=json.dumps(dict(error=dict(kind="not_found",message='no terminal "w/t1"'))))
        with self.assertRaises(subprocess.CalledProcessError):
            finished_local_launch(cfg,slash,Mock(side_effect=error))
        with self.assertRaises(subprocess.CalledProcessError):
            finished_local_launch(cfg,base,Mock(side_effect=subprocess.CalledProcessError(2,["hc"])))


class OpenSessionTests(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore()
        self.launch=Mock(return_value="t2")

    def test_open_session_reuses_owners_or_foreign_launches_and_adopts_observed_terminals(self):
        empty=MemoryStore()
        empty.state=None
        with self.assertRaisesRegex(Refused,"commission project"):
            open_session(empty,"mac",self.launch,Mock())
        self.store.state["owner"]=dict(machine="other",terminal="t7")
        self.assertEqual(open_session(self.store,"mac",self.launch,Mock()),dict(state="owned",machine="other",terminal="t7"))
        self.store.state["owner"]=None
        self.store.state["retirement"]=dict(successor="elsewhere")
        with self.assertRaisesRegex(Refused,"another machine"):
            open_session(self.store,"mac",self.launch,Mock())
        self.store.state.pop("retirement")
        foreign=dict(machine="other",id="f"*32,state="reserved")
        self.store.state["directorLaunch"]=foreign
        self.assertEqual(open_session(self.store,"mac",self.launch,Mock()),foreign)
        mine=dict(machine="mac",id="a"*64,state="launched",terminal="t1")
        self.store.state["directorLaunch"]=mine
        self.assertEqual(open_session(self.store,"mac",self.launch,Mock()),mine)
        self.assertEqual(open_session(self.store,"mac",self.launch,Mock(),finished=lambda r:False),mine)
        pending=dict(machine="mac",id="b"*64,state="reserved")
        self.store.state["directorLaunch"]=pending
        self.assertEqual(open_session(self.store,"mac",self.launch,Mock(return_value=None)),pending)
        adopted=open_session(self.store,"mac",self.launch,Mock(return_value="t5"))
        self.assertEqual((adopted["id"],adopted["terminal"]),("b"*64,"t5"))
        self.launch.assert_not_called()

    def test_open_session_retries_busy_journals_and_refuses_changed_reservations(self):
        real=self.store.append
        self.store.append=Mock(side_effect=Conflict())
        with self.assertRaisesRegex(Conflict,"journal busy"):
            open_session(self.store,"mac",self.launch,Mock())
        self.launch.assert_not_called()
        calls=[]
        def after_launch(base,state):
            calls.append(state["directorLaunch"]["state"])
            if len(calls)==2:
                raise Conflict()
            return real(base,state)
        self.store.append=after_launch
        record=open_session(self.store,"mac",self.launch,Mock())
        self.assertEqual((calls,record["terminal"]),(["reserved","launched","launched"],"t2"))
        # a lost launch reply is later found with a different receipt or terminal
        def replaced(receipt):
            self.store.state["directorLaunch"]=dict(id="other",machine="mac",state="reserved")
            return "t3"
        self.store.append=real
        self.store.state["directorLaunch"]=None
        self.store.state["owner"]=None
        with self.assertRaisesRegex(Refused,"reservation changed"):
            open_session(self.store,"mac",replaced,Mock())
        def conflicting(receipt):
            self.store.state["directorLaunch"]=dict(id=receipt,machine="mac",state="launched",terminal="t9")
            return "t3"
        self.store.state["directorLaunch"]=None
        with self.assertRaisesRegex(Refused,"conflicting Director launch"):
            open_session(self.store,"mac",conflicting,Mock())
        self.store.append=Mock(side_effect=lambda b,s:(_ for _ in ()).throw(Conflict()) if s["directorLaunch"]["state"]=="launched" else real(b,s))
        self.store.state["directorLaunch"]=None
        with self.assertRaisesRegex(Conflict,"receipt reconciliation"):
            open_session(self.store,"mac",self.launch,Mock())


class OwnershipTests(unittest.TestCase):
    def state(self,**extra):
        return dict(dict(owner=dict(machine="m",terminal="t"),epoch=2,actions={},jobs={},directorLaunch=dict(id="i",terminal="t",machine="m")),**extra)

    def test_retirement_refuses_unreconciled_work_and_replaces_a_local_director_in_place(self):
        with self.assertRaisesRegex(Refused,"only the current"):
            retire(self.state(),"m","other","s")
        for successor in (None,"",7,"x"*201):
            with self.subTest(successor=successor), self.assertRaisesRegex(Refused,"invalid successor"):
                retire(self.state(),"m","t",successor)
        for label,extra,message in (
                ("uncertain delivery",dict(actions=dict(a=dict(status="launched"))),"uncertain deliveries"),
                ("repair",dict(actions=dict(a=dict(status="settled",repairPr=4,repairPublication="pending"))),"repair publication"),
                ("job",dict(jobs=dict(s=dict(state="reserved"))),"job slots"),
                ("links",dict(pendingTaskLinks=[1]),"Requirement links"),
                ("debt number",dict(debtRequirements=dict(d=dict())),"Requirement links"),
                ("question number",dict(filedProductQuestions=dict(q=dict())),"Requirement links"),
                ("alert",dict(questions=dict(q=dict(state="open"))),"live owner Alert")):
            with self.subTest(label), self.assertRaisesRegex(Refused,message):
                retire(self.state(**extra),"m","t","s")
        retired=self.state()
        retire(retired,"m","t","s")
        self.assertEqual((retired["epoch"],retired["owner"],retired["retirement"]["launch"]["id"]),(3,None,"i"))
        bare=self.state()
        bare.pop("directorLaunch")
        retire(bare,"m","t","s")
        self.assertNotIn("launch",bare["retirement"])
        with self.assertRaisesRegex(Refused,"original machine"):
            retire(self.state(),"m","t","s",replace_local=True)
        with self.assertRaisesRegex(Refused,"original machine"):
            retire(self.state(),"m","t","m",replace_local=True)
        local=self.state(actions=dict(a=dict(status="acknowledged",epoch=2,terminal="w1"),
                                      b=dict(status="reserved",epoch=2,transport="send-claimed"),c=dict(status="reserved",epoch=1)))
        retire(local,"m","t","m",replace_local=True)
        self.assertEqual((local["workerLaunchParents"],local["owner"],local["retirement"]["localRepairRecovery"]),
                         (dict(a="t",b="t"),None,True))

    def test_claim_accepts_only_the_confirmed_owner_or_successor_and_cycles_the_bootstrap(self):
        with self.assertRaisesRegex(Refused,"invalid Director address"):
            claim(self.state(),"",  "t")
        with self.assertRaisesRegex(Refused,"unconfirmed Director launch"):
            claim(self.state(),"m","other")
        self.assertEqual(claim(self.state(),"m","t"),2)
        free=self.state(owner=None)
        with self.assertRaisesRegex(Refused,"designated successor"):
            claim(dict(free,retirement=dict(successor="z")),"m","t")
        with self.assertRaisesRegex(Refused,"existing Director owns"):
            claim(dict(free,owner=dict(machine="m",terminal="x"),directorLaunch=None),"m","t")
        recovery=dict(free,retirement=dict(successor="m",localRepairRecovery=True,launch=dict(id="old")))
        recovery["directorLaunch"]=dict(id="old",terminal="t",machine="m",state="launched")
        with self.assertRaisesRegex(Refused,"confirmed replacement"):
            claim(recovery,"m","t")
        recovery["directorLaunch"]=dict(id="new",terminal="t",machine="m",state="launched")
        recovery["directorBootstrap"]=dict(epoch=2,cycle=4,action="a",pendingIssue=9,dispatchOrigin="x")
        self.assertEqual(claim(recovery,"m","t"),2)
        self.assertEqual(recovery["directorBootstrap"],dict(epoch=2,cycle=5,pendingIssue=9,dispatchOrigin="x"))
        self.assertNotIn("retirement",recovery)
        self.assertEqual(next_bootstrap_cycle(dict(epoch=2,cycle=0)),dict(epoch=2,cycle=1))
        successor=dict(free,retirement=dict(successor="m"),directorLaunch=None)
        self.assertEqual(claim(successor,"m","t"),3)

    def test_occupied_issues_count_unfinished_task_slots_and_running_reviews_but_not_landed_ones(self):
        state=dict(epoch=2,tasks={"1":dict(slotEpoch=2,stage="development"),"2":dict(slotEpoch=2,stage="complete"),
                                  "3":dict(slotEpoch=1,stage="development"),"4":dict(slotEpoch=2,stage="development")},
                   landedTasks={"4":True},actions={},taskPRReviewAttempts={"x":dict(running=True,issue=8),"y":dict(running=False,issue=9)})
        self.assertEqual(occupied_issues(state,{"t0"}),{"t0",1,8})
        class Terminals(set):
            pending_by_receipt={"r":"t5"}
        state["actions"]={"r":dict(status="reserved",transport="send-claimed",epoch=2,issue=12,id="r"),
                          "s":dict(status="settled",terminal="t6",epoch=2,issue=13,id="s"),
                          "p":dict(status="settled",epoch=2,issue=14,repairPr=3,repairPublication="pending",id="p"),
                          "e":dict(status="settled",epoch=2,issue=15,existingPr=6,id="e"),
                          "n":dict(status="reserved",epoch=2,id="n")}
        state["tasks"]["13"]=dict(stage="development")
        state["migrationInventory"]={"15":dict(pr=6,completionCheck=dict(next="merge"))}
        state["tasks"]["14"]=dict(stage="development",scope_evidence="x")
        got=occupied_issues(state,Terminals({"t5","t6"}))
        # the settled turn "e" on existing PR #6 seats nobody; its open lead does. Nor does the settled turn "s" of #13,
        # whose terminal is still open: a seat is work in hand (seats.holders), and a settled turn is none.
        self.assertEqual(got,{1,8,12,14})
        state["actions"]["l"]=dict(status="acknowledged",epoch=2,issue=15,stage="issue-team",id="l")
        state["issueTeams"]={"15":"l"}  # a lead is recorded for its issue; a launching lead is work in hand (seats.holders)
        self.assertIn(15,occupied_issues(state,Terminals({"t5","t6"})))
        with self.subTest("a repaired issue retains its slot until its publication is settled"):
            repair=dict(id="repair",epoch=1,issue=413,repairPr=440,status="settled",
                        terminal="qa-repair",repairPublication="pending")
            actions={str(n):dict(epoch=1,issue=n,status="acknowledged") for n in (412,415)}
            state=dict(epoch=1,actions=dict(actions,repair=repair))
            for terminals in (set(),{"qa-repair"}):
                self.assertEqual(occupied_issues(state,terminals),{412,413,415})
            for final in ("published","superseded"):
                repair["repairPublication"]=final
                self.assertEqual(occupied_issues(state,{"qa-repair"}),{412,415})
        with self.subTest("a waiting architect releases its slot for its split child and a worker shares its slot with its pending launch"):
            state={"epoch":1,"tasks":{"7":{"stage":"await-split-delivery","slotEpoch":1}},
                   "actions":{"lead":{"issue":7,"stage":"issue-team","status":"acknowledged","epoch":1,"terminal":"t4"}}}
            self.assertEqual(occupied_issues(state,{"t4"}),set())
            state["tasks"]["7"]["stage"]="complete"
            self.assertEqual(occupied_issues(state,{"t4"}),set())  # a done Task holds no seat, though its lead is not yet stood down
            state["issueTeams"]={"7":"lead"}
            # Backlog filing holds no team slot, whatever became of the lead that reported the finding.
            state["actions"]["lead"].update(status="settled",disposition="owner-decision")
            state["actions"]["filing"]=dict(issue=7,stage="backlog-filing",status="acknowledged",epoch=1,terminal="t5")
            self.assertEqual(occupied_issues(state,{"t4","t5"}),set())
            # The hourly review of finished work runs beside the teams and holds no slot.
            state["actions"]["hourly"]=dict(issue=9,stage="delivery-review",status="acknowledged",epoch=1,terminal="t6")
            self.assertEqual(occupied_issues(state,{"t4","t5","t6"}),set())
            receipt="a"*64
            state={"epoch":1,"actions":{receipt:{"issue":745,"status":"reserved","transport":"send-claimed","epoch":1}}}
            def observe(argv,**kwargs):
                addresses={"process.project=org/project":["t1","t2"],"process.action="+receipt:["t1"]}[argv[-1]]
                return SimpleNamespace(stdout=json.dumps({"terminals":[{"address":terminal} for terminal in addresses]}))
            terminals=live_terminals("org/project",observe,state=state)
            self.assertEqual(occupied_issues(state,terminals),{745,"t2"})
        with self.assertRaises(Refused):
            available_slots([],[],0)
        self.assertEqual(available_slots(["a","b"],["b","c"],5),2)

    def test_stopped_jobs_keep_only_slots_inherited_by_the_current_epoch(self):
        state=dict(epoch=2,jobs=dict(a=dict(state="complete"),b=dict(state="reserved"),c=dict(state="reserved")),
                   actions=dict(x=dict(stage="security",slot="c",epoch=2,status="launched"),
                                y=dict(stage="coaching",cause="b",epoch=1,status="launched")))
        archive_stopped_jobs(state)
        self.assertEqual((sorted(state["jobs"]),sorted(state["stoppedJobs"])),(["a","c"],["b"]))


if __name__ == "__main__":
    unittest.main()
