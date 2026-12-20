import json
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch
from pathlib import Path
from kit.runtime.bootstrap import first_action
from kit.runtime.director_channel import DirectorChannel
from kit.runtime.directions import record_direction
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class BootstrapTests(unittest.TestCase):
    def test_argv_status_and_unsafe_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            launcher=root/"bin/process"
            launcher.parent.mkdir()
            shutil.copy2(Path(__file__).resolve().parents[2]/"packaging/process-bootstrap",launcher)
            target=root/"releases/rev/bin/process"
            target.parent.mkdir(parents=True)
            target.write_text('#!/bin/sh\nprintf "%s" "$1"\nexit 7\n')
            target.chmod(0o755)
            active=root/"current"
            active.symlink_to("releases/rev")
            result=subprocess.run([launcher,'two words; $x'],text=True,capture_output=True)
            self.assertEqual((result.stdout,result.returncode),('two words; $x',7))
            active.unlink()
            active.symlink_to(root)
            rejected=subprocess.run([launcher],text=True,capture_output=True)
            self.assertNotEqual(rejected.returncode,0)
            self.assertIn("outside",rejected.stderr)


class DirectorBootstrapTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root=Path(scratch.name)
        self.store=MemoryStore()
        self.owner=dict(machine="m",terminal="t1")
        self.store.state.update(owner=self.owner,directorLaunch=dict(self.owner,id="d"*64,state="launched"))
        self.cfg=dict(machine="m",project="r",automaticSources=True,witness=str(self.root/"head"),worktree=str(self.root))
        self.broker=Mock()
        self.broker.capacity.return_value=(3,["t1"])
        self.enabled=Mock(return_value=True)
        self.channel=DirectorChannel(self.cfg,self.store,self.broker,Mock(),enabled=self.enabled)
        self.addCleanup(self.channel.close)
        self.channel.select=Mock(return_value=dict(next="no-eligible-task"))
        self.channel.dispatch=Mock(return_value=dict(id="a"*64,stage="refinement"))

    def start(self,**kwargs):
        return first_action(self.channel,self.root,self.owner,1,**kwargs)

    def test_start_launches_all_new_issue_architects_before_waiting_for_one_to_return(self):
        from threading import Barrier
        ready = Barrier(3, timeout=2)
        def select(*args, origin, start_group=False):
            self.assertTrue(start_group)
            for issue in (11, 12, 13):
                begin_task(self.store.state, issue, ["Deliver the written result"])
                self.store.state["tasks"][str(issue)].update(scope_evidence="verified", slotEpoch=1,
                    startGroup=origin, registrationOrigin=origin if issue==11 else str(issue))
            return dict(next="dispatch",issue=11)
        def dispatch(area,packet,state):
            ready.wait()
            return dict(id=str(packet["issue"]),stage="refinement")
        self.channel.select.side_effect=select
        self.channel.dispatch.side_effect=dispatch
        self.assertEqual(self.start()["action"]["issue"],11)
        self.assertCountEqual([call.args[1]["issue"] for call in self.channel.dispatch.call_args_list],[11,12,13])

    def test_a_candidate_the_machine_will_not_start_is_passed_over_in_the_same_pass_and_never_blocks_the_next(self):
        """The live sequence: the pick turns out not startable (readiness, open blocking Questions) and selection used to
        end on it pass after pass while the seats stood empty. Neutral numbers: #11 is held, #12 can start."""
        from kit.runtime.admission import LaunchHeld
        picks=iter((11,12))
        def select(*args,origin,start_group=False):
            issue=next(picks)
            begin_task(self.store.state,issue,["Deliver the written result"])
            self.store.state["tasks"][str(issue)].update(scope_evidence="verified",slotEpoch=1,startGroup=origin,registrationOrigin=origin)
            return dict(next="dispatch",issue=issue)
        def dispatch(area,packet,state):
            if packet["issue"]==11:
                raise LaunchHeld("Task #11 requires correct-task-readiness (Condition 5 failed: open blocking Questions: #21.)")
            return dict(id="b"*64,stage="refinement")
        self.channel.select.side_effect=select
        self.channel.dispatch.side_effect=dispatch
        answer=self.start()["action"]
        self.assertEqual((answer["next"],answer["issue"]),("dispatched",12))
        wait=self.store.state["tasks"]["11"]["seatWait"]
        self.assertEqual(wait["cause"],"refused")
        self.assertIn("open blocking Questions",wait["reason"])

    def test_when_every_candidate_is_held_the_pass_ends_on_the_last_one_after_trying_the_rest(self):
        from kit.runtime.admission import LaunchHeld
        numbers=iter((13,14))
        def select(*args,origin,start_group=False):
            issue=next(numbers,None)
            if issue is None:
                return dict(next="no-eligible-task")
            begin_task(self.store.state,issue,["Deliver the written result"])
            self.store.state["tasks"][str(issue)].update(scope_evidence="verified",slotEpoch=1,startGroup=origin,registrationOrigin=origin)
            return dict(next="dispatch",issue=issue)
        self.channel.select.side_effect=select
        self.channel.dispatch.side_effect=LaunchHeld("the machine is busy")
        answer=self.start()["action"]
        self.assertEqual((answer["next"],answer["issue"]),("await-project-admission",14))
        self.assertEqual(self.channel.select.call_count,3)

    def test_restart_refreshes_old_repair_queue_before_selecting_even_without_a_timer(self):
        self.store.state["repairQueue"]=dict(epoch=1,directorLaunch="prior-launch",slot="old",routes=[])
        def refresh(director,binding):
            director.store.state["repairQueue"]["directorLaunch"]=director.store.state["directorLaunch"]["id"]
        def select(*args,**kwargs):
            self.assertEqual(self.store.state["repairQueue"]["directorLaunch"],self.store.state["directorLaunch"]["id"])
            return dict(next="no-eligible-task")
        self.channel.select.side_effect=select
        with patch("kit.runtime.config.project_binding",return_value={"slug":"r"}),patch(
                "kit.runtime.review_repair.refresh_after_start",side_effect=refresh):
            self.start()

    def test_live_worker_leaves_remaining_project_slots_available_for_intake(self):
        self.store.state["actions"]["work"]=dict(id="work",issue=11,status="acknowledged",
                                                terminal="t2",stage="qa")
        self.broker.capacity.return_value=(3,{"t2"})
        self.channel.select.return_value=dict(next="dispatch",issue=12)
        self.assertEqual(self.start(clock=lambda:1)["action"]["issue"],12)
        self.assertIn(11,self.channel.select.call_args.args[1])
        self.channel.dispatch.assert_called_once()

    def test_task_owned_by_stage_recovery_leaves_free_slot_for_next_architect(self):
        from kit.runtime.task_recovery import assignment
        state=self.store.state
        begin_task(state,11,["Implement the first result"])
        first=state["tasks"]["11"]
        first.update(scope_evidence="scope",stage="development")
        state["taskRecovery"]={"11":assignment(state,"11",first)}
        self.channel.select.return_value=dict(next="dispatch",issue=12)
        self.assertEqual(self.start()["action"]["issue"],12)
        self.assertIn(11,self.channel.select.call_args.args[1])

    def test_pending_backlog_filing_does_not_claim_the_delivery_slot_of_its_source_issue(self):
        self.store.state["actions"]["filing"]=dict(id="filing",issue=11,status="reserved",
            transport="send-claimed",stage="backlog-filing")
        self.channel.select.return_value=dict(next="existing-pr-qa",issue=11,receipt="qa",
            terminal="t2",status="launched")
        cycle=self.start(clock=lambda:1)
        self.assertNotIn(11,self.channel.select.call_args.args[1])
        self.assertEqual(cycle["action"]["terminal"],"t2")
        self.assertEqual(cycle["wakeAt"],1)

    def test_registered_project_without_tracker_waits_for_work_after_start(self):
        subprocess.run(["git","init","-q",self.root],check=True)
        (self.root/".process").mkdir()
        (self.root/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="fixture/sample",defaultBranch="main"))))
        self.cfg["project"]="fixture/sample"
        del self.channel.select
        result=self.start(clock=lambda:1)
        self.assertEqual(result["action"],dict(next="no-eligible-task",reason="project has no registered tracker"))
        self.assertEqual(result["wakeAt"],60)
        self.channel.dispatch.assert_not_called()

    def test_start_after_hold_dispatches_before_old_wake_time_and_reuses_receipt(self):
        self.enabled.return_value=False
        self.assertEqual(self.start(clock=lambda:1)["action"]["next"],"observe-project-hold")
        self.enabled.return_value=True
        self.channel.select.return_value=dict(next="dispatch",issue=13)
        resumed=self.start(clock=lambda:2)
        self.assertEqual(resumed["action"]["next"],"dispatched")
        self.assertEqual(self.start(clock=lambda:3),resumed)
        self.channel.dispatch.assert_called_once()

    def test_scheduler_recovers_previously_terminal_selection_and_selects_again_after_dispatch(self):
        self.store.state["directorBootstrap"]=dict(epoch=1,cycle=1,action=dict(next="resume-existing-pr",issue=10))
        self.channel.select.side_effect=[dict(next="dispatch",issue=11),dict(next="no-eligible-task")]
        with patch("kit.runtime.director_channel.find_director",return_value="t1"),patch("kit.runtime.bootstrap.time.time") as clock:
            for now in (120,180):
                clock.return_value=now
                self.channel.scheduled_bootstrap(now)
                self.channel.boot_future.result(timeout=3)
        self.assertEqual(self.channel.select.call_count,2)
        self.assertEqual(self.channel.dispatch.call_count,1)
        self.assertEqual(self.store.state["directorBootstrap"]["wakeAt"],240)

    def test_dispatch_fills_remaining_project_slots_before_the_next_minute_then_sleeps_at_capacity(self):
        self.store.state["directorBootstrap"]=dict(epoch=1,cycle=1,action=dict(next="no-eligible-task"),wakeAt=120)
        live=set()
        self.broker.capacity.side_effect=lambda: (3,set(live))
        self.channel.select.side_effect=[dict(next="dispatch",issue=n) for n in (11,12,13)]
        def dispatch(area,packet,current):
            issue=packet["issue"]
            terminal=f"t{issue}"
            live.add(terminal)
            action=dict(id=f"worker-{issue}",issue=issue,epoch=1,stage="refinement",
                        status="acknowledged",terminal=terminal)
            self.store.state["actions"][action["id"]]=action
            return action
        self.channel.dispatch.side_effect=dispatch
        with patch("kit.runtime.director_channel.find_director",return_value="t1"), patch(
                "kit.runtime.bootstrap.find_launch",return_value="t11"), patch("kit.runtime.bootstrap.time.time") as clock:
            for now in (120,121,122,123):
                clock.return_value=now
                self.channel.scheduled_bootstrap(now)
                if self.channel.boot_future:
                    self.channel.boot_future.result(timeout=3)
            self.assertEqual(live,{"t11","t12","t13"})
            self.assertGreater(self.store.state["directorBootstrap"]["wakeAt"],123)
            self.channel.scheduled_bootstrap(124)
            self.assertEqual(self.channel.select.call_count,3)

    def test_settled_qa_never_sends_an_issue_handoff_to_the_director(self):
        from kit.runtime.bootstrap import continue_queue
        self.store.state["actions"]["a"]=dict(id="a",existingPr=22,issue=11,stage="qa",status="settled",
                                               epoch=1,disposition="approved",inputHead="a"*40)
        self.broker.capacity.return_value=(3,["t1","t2","t3"])
        binding={"project":{"tracker":{"completion":{"finished":["Ready"]}}}}
        with patch("kit.runtime.config.project_binding",return_value=binding),patch("kit.runtime.task_completion.task_status",return_value="Not Ready"),patch("kit.runtime.herdr.find_director",return_value="t1"),patch("kit.runtime.bootstrap.subprocess.run") as send:
            send.return_value.returncode=0
            for _ in range(2):
                continue_queue(self.channel,self.root,self.owner,1)
        send.assert_not_called()
        self.channel.dispatch.assert_not_called()

    def test_empty_queue_restores_one_due_check_in_a_fresh_broker_and_repeated_start_reuses_it(self):
        decision=record_direction(self.cfg,self.store,dict(instruction="Use the project's signed plan.",source="owner",
                                                          scope="project",supersedes=None))
        first=self.start(clock=lambda:89)
        self.assertEqual((first["action"],first["wakeAt"],first["directions"]),(dict(next="no-eligible-task"),120,[decision["id"]]))
        tip=self.store.tip
        self.assertEqual(self.start(clock=lambda:91),first)
        self.assertEqual(self.store.tip,tip)
        self.channel.select.assert_called_once()
        self.channel=DirectorChannel(self.cfg,self.store,self.broker,Mock(),enabled=self.enabled)
        self.addCleanup(self.channel.close)
        self.channel.select=Mock(return_value=dict(next="dispatch",issue=3))
        self.channel.dispatch=Mock(return_value=dict(id="a"*64,stage="refinement"))
        with patch("kit.runtime.director_channel.find_director",return_value="t1"),patch("kit.runtime.bootstrap.time.time",return_value=120):
            self.channel.scheduled_bootstrap(119)
            self.assertIsNone(self.channel.boot_future)
            self.channel.scheduled_bootstrap(120)
            self.channel.boot_future.result(timeout=3)
            self.channel.scheduled_bootstrap(121)
        self.assertEqual(self.store.state["directorBootstrap"]["action"]["receipt"],"a"*64)
        self.channel.select.assert_called_once()
        self.channel.dispatch.assert_called_once()

    def test_existing_session_full_capacity_and_owner_hold_each_prevent_a_new_assignment(self):
        self.enabled.return_value=False
        self.assertEqual(self.start(clock=lambda:1)["action"]["next"],"observe-project-hold")
        self.broker.capacity.assert_not_called()
        self.enabled.return_value=True
        self.broker.capacity.return_value=(3,["t1","t2","t3"])
        self.assertEqual(self.start(wake=True,clock=lambda:60)["action"]["next"],"observe-capacity")
        self.store.state["actions"]["work"]=dict(status="acknowledged",id="work",issue=10,terminal="t2",stage="development")
        with patch("kit.runtime.bootstrap.find_launch",return_value="t2") as find:
            observed=self.start(wake=True,clock=lambda:120)["action"]
        find.assert_called_once_with("work","t1",str(self.root))
        self.assertEqual(observed,dict(next="reconcile-existing-action",observed=True,receipt="work",stage="development"))
        self.channel.select.assert_not_called()
        self.channel.dispatch.assert_not_called()
        self.assertEqual(self.store.state["directorBootstrap"]["wakeAt"],180)
        with patch("kit.runtime.director_channel.find_director",return_value="t1"):
            self.channel.scheduled_bootstrap(180)
            self.assertIsNone(self.channel.boot_future,"An occupied issue must not race a no-op scheduler journal write")
        self.store.state["actions"]["work"]["status"]="settled"
        self.broker.capacity.return_value=(3,["t1"])
        self.channel.select.return_value=dict(next="dispatch",issue=12)
        recovered=self.start(wake=True,clock=lambda:180)
        self.assertEqual(recovered["action"]["issue"],12)
        self.assertEqual(self.start(clock=lambda:181),recovered)
        self.channel.dispatch.assert_called_once()

    def test_a_free_slot_runs_selection_even_when_work_is_out_and_tasks_queue_for_it(self):
        # one team at work under a cap of three, and two existing PRs queued for a seat: the pass seats the next one
        self.broker.capacity.return_value=(3,["t1","t2"])
        self.store.state["actions"]["work"]=dict(status="acknowledged",id="work",issue=10,terminal="t2",stage="development",epoch=1)
        self.store.state["migrationInventory"]={str(n):dict(next="resume-existing-pr",pr=n+1,head="a"*40,slotWait=n) for n in (421,413)}
        self.channel.select.return_value=dict(next="no-eligible-task")
        with patch("kit.runtime.bootstrap.find_launch",return_value="t2"):
            action=self.start(wake=True,clock=lambda:120)["action"]
        self.assertEqual(action["next"],"no-eligible-task")
        self.channel.select.assert_called_once()

    def test_interruption_after_intake_recovers_the_registered_task_without_selecting_a_second_one(self):
        def interrupted(streams,claimed,active,epoch,*,origin,start_group):
            self.assertTrue(start_group)
            begin_task(self.store.state,8,["Original scope."])
            self.store.state["tasks"]["8"].update(registrationOrigin=origin,scope_evidence="original")
            raise ConnectionError("interrupted after registration")
        self.channel.select.side_effect=interrupted
        with self.assertRaises(ConnectionError):
            self.start()
        recovered=self.start()
        self.assertEqual(recovered["action"]["issue"],8)
        self.assertEqual(self.start(),recovered)
        self.channel.select.assert_called_once()
        self.channel.dispatch.assert_called_once()

    def test_start_records_the_original_architect_when_recovery_already_advanced_its_task(self):
        from kit.runtime.dispatch import record_launch
        from kit.runtime.issue_team import admit_team
        from kit.runtime.migration import history_baseline
        def registered(streams,claimed,active,epoch,*,origin,start_group):
            self.assertTrue(start_group)
            state = self.store.state
            begin_task(state,8,["Deliver the file"])
            state["tasks"]["8"].update(registrationOrigin=origin,scope_evidence="scope",
                                       historyBaseline=history_baseline({"newTask":True}))
            action = admit_team(self.channel,state,8,epoch)
            record_launch(state,action["id"],epoch,"t7")
            raise ConnectionError("lost selection reply")
        self.channel.select.side_effect=registered
        with self.assertRaises(ConnectionError):
            self.start()
        receipt=self.store.state["issueTeams"]["8"]
        self.assertEqual(self.start()["action"],dict(issue=8,next="dispatched",stage="issue-team",receipt=receipt))
        self.channel.dispatch.assert_not_called()
