import subprocess
import unittest
from unittest.mock import Mock,patch

from kit.runtime import task_recovery as tr
from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.task_recovery import assignment,launch_pending,recover_task
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class RecoveryPassTests(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore()
        state=self.store.state
        self.owner=dict(machine="host",terminal="director")
        state.update(project="r",owner=self.owner,directorBootstrap=dict(epoch=1))
        begin_task(state,41,["Verify the written criterion."])
        state["tasks"]["41"].update(stage="development",scope_evidence="accepted")
        self.channel=Mock(store=self.store,cfg=dict(machine="host"))
        self.channel.enabled.return_value=True
        self.channel.broker.capacity.return_value=(3,set())
        row=assignment(state,"41",state["tasks"]["41"])
        self.row=dict(row,due=10)
        state["taskRecovery"]={"41":dict(self.row)}

    def launch(self,**changes):
        return launch_pending(self.channel,"area",self.owner,1,"41",dict(self.row,**changes))

    def test_launch_pending_reports_whether_the_action_is_settled_for_this_pass(self):
        self.channel.dispatch.return_value={"terminal":"w"}
        with patch.object(tr,"require_capacity"):
            self.assertTrue(self.launch())
            packet=self.channel.dispatch.call_args.args[1]
            self.assertEqual(packet["issue"],41)
            self.assertEqual(self.channel.dispatch.call_args.args[0],"area")
            self.channel.dispatch.return_value=None
            self.assertFalse(self.launch())
            self.channel.recover_development.return_value={"w":1}
            self.assertTrue(self.launch(next="recover-development"))
            self.channel.recover_development.assert_called_once_with("area",41,unittest.mock.ANY,"director")
        for change,label in ((dict(source="moved"),"moved assignment"),):
            with self.subTest(label):
                self.channel.dispatch.reset_mock()
                self.assertTrue(self.launch(**change))
                self.channel.dispatch.assert_not_called()
        with patch.object(tr,"under_review",return_value=True):
            self.assertTrue(self.launch())
        self.channel.dispatch.assert_not_called()
        self.store.state["tasks"]={}
        self.assertTrue(self.launch())

    def test_a_lead_that_ended_with_its_ready_is_replaced_for_a_task_that_holds_its_seat_and_owes_a_team_step(self):
        # Task #345 was returned to development by its review comments; its last lead ended with its Ready, and the
        # assignment answers with that settled lead, so no lead is launched.
        state=self.store.state
        ended=dict(id="ended",issue=41,stage="issue-team",epoch=1,status="settled",disposition="approved",readyReceipt="ready")
        state.update(epoch=1,actions={"ended":ended},issueTeams={"41":"ended"})
        self.channel.dispatch.return_value=ended
        with patch.object(tr,"require_capacity"):
            self.assertTrue(self.launch())
            stored=self.store.state["actions"]
            self.assertEqual(stored["ended"]["disposition"],"interrupted")
            # a lead with turns of its Task still out is left alone
            stored["ended"]["disposition"]="approved"
            stored["turn"]=dict(id="turn",issue=41,stage="qa",epoch=1,status="launched")
            self.assertTrue(self.launch())
            self.assertEqual(stored["ended"]["disposition"],"approved")

    def test_a_journal_that_changed_under_the_launch_is_read_again_in_the_same_pass_and_is_no_refusal(self):
        from kit.runtime import director
        self.addCleanup(director.HEADS_REFUSED.clear)
        self.channel.dispatch.side_effect=[Conflict("project changed during machine admission"),Conflict("busy"),{"terminal":"w"}]
        with patch.object(tr,"require_capacity"):
            self.assertTrue(self.launch())
            self.assertEqual(self.channel.dispatch.call_count,3)
            # a journal that keeps changing ends the pass for this Task without hiding it from the queue
            self.channel.dispatch.side_effect=Conflict("busy")
            self.assertFalse(self.launch())
        self.assertEqual(director.HEADS_REFUSED,{})

    def test_a_queued_task_at_a_verify_step_is_launched_and_one_that_cannot_be_does_not_stand_ahead_of_the_rest(self):
        # Live 12:56Z: #432 heads the queue at verify-task-completion owing a security review; its recovery row is not
        # "dispatch" and its old lead ended with its Ready, so nothing launched it and the queue behind it starved.
        from kit.runtime import director
        director.HEADS_REFUSED.clear()
        self.addCleanup(director.HEADS_REFUSED.clear)
        state=self.store.state
        state["tasks"]["41"].update(slotWait=5,iterationStart="2026-11-30")
        ended=dict(id="ended",issue=41,stage="issue-team",epoch=1,status="settled",disposition="approved",readyReceipt="ready")
        state.update(epoch=1,actions={"ended":ended},issueTeams={"41":"ended"})
        row=dict(self.row,next="verify-development",due=1000)
        with patch.object(tr,"launch_pending",return_value=True) as launched:
            self.assertTrue(recover_task(self.channel,"area",self.owner,1,"41",row,5,1800,False))
            launched.assert_called_once()
        self.assertTrue(tr.owes_lead(state,41))
        self.assertEqual(director.HEADS_REFUSED,{})
        # the assignment answers with the ended lead and a turn of the Task is out: nothing is launched or replaced
        state["actions"]["turn"]=dict(id="turn",issue=41,stage="security",epoch=1,status="launched")
        self.channel.dispatch.return_value=ended
        with patch.object(tr,"require_capacity"):
            self.assertTrue(self.launch(next="verify-development"))
        self.assertEqual(list(director.HEADS_REFUSED),[("r",41)])
        # the next launchable entry gets the seat on the same pass, and the refused head keeps its place for its next try
        state["tasks"]["42"]=dict(stage="development",slotEpoch=None,slotWait=9,iterationStart="2026-11-30",scope_evidence="e")
        self.assertEqual(director.seats_left_for_others(state,{1,2},3),["#42 waits in the slot queue and is given the free seat first"])
        # with no turn out the replaced lead is "interrupted", and the team service launches the fresh one
        del state["actions"]["turn"]
        with patch.object(tr,"require_capacity"):
            self.assertTrue(self.launch(next="verify-development"))
        lead=self.store.state["actions"]["ended"]
        self.assertEqual(lead["disposition"],"interrupted")
        from kit.runtime.issue_team import reconcile_lead_exit
        self.channel.assign_team.reset_mock()
        self.assertTrue(reconcile_lead_exit(self.channel,state,lead))
        self.channel.assign_team.assert_called_once_with(41,state)

    def test_launch_pending_waits_for_capacity_and_holds_or_retries_on_refusals(self):
        for error,next_step,expected in ((CapacityFull(),"dispatch",True),(CapacityFull(),"recover-development",False),
                                         (Refused("x"),"dispatch",False),(Conflict(),"dispatch",False),
                                         (OSError("x"),"dispatch",False),(ValueError("x"),"dispatch",False),
                                         (subprocess.SubprocessError("x"),"dispatch",False)):
            with self.subTest(error=type(error).__name__,next=next_step),patch.object(tr,"require_capacity",side_effect=error):
                self.assertIs(self.launch(next=next_step),expected)
        with patch.object(tr,"require_capacity",side_effect=LaunchHeld("budget exhausted")):
            self.assertFalse(self.launch())
        self.assertEqual(self.store.state["taskRecovery"]["41"]["admissionHold"],"budget exhausted")
        tip=self.store.tip
        with patch.object(tr,"require_capacity",side_effect=LaunchHeld("budget exhausted")):
            self.assertFalse(self.launch())
        self.assertEqual(self.store.tip,tip)

    def test_recover_task_stops_the_pass_or_skips_tasks_that_cannot_act_now(self):
        args=(self.channel,"area",self.owner,1,"41")
        with patch.object(tr,"launch_pending",return_value=True) as launch:
            self.assertTrue(recover_task(*args,self.row,5,1800,False))
            launch.assert_called_once()
            self.assertTrue(recover_task(*args,self.row,5,1800,True))
            self.assertEqual(launch.call_count,1)
        with patch.object(tr,"launch_pending",return_value=False),patch.object(tr,"send_reminder") as remind:
            self.assertTrue(recover_task(*args,dict(self.row,next="observe-owner-release"),50,1800,False))
            self.assertTrue(recover_task(*args,self.row,5,1800,True))
            self.assertTrue(recover_task(*args,dict(self.row,source="moved"),50,1800,True))
            with patch.object(tr,"qa_deferred",return_value=True):
                self.assertTrue(recover_task(*args,self.row,50,1800,True))
            with patch.object(tr,"under_review",return_value=True):
                self.assertTrue(recover_task(*args,self.row,50,1800,True))
            remind.assert_not_called()
            self.assertTrue(recover_task(*args,self.row,50,1800,True,"sender"))
            remind.assert_called_once_with(self.channel,"41",self.row,self.owner,1,50,"sender")
            with patch.object(tr,"escalate_fallback") as fallback:
                due=dict(self.row,escalation=dict(state="sent",at=20))
                self.assertTrue(recover_task(*args,due,50,1800,True))
                fallback.assert_called_once()
                self.assertEqual(remind.call_count,1)
        for mutate in (lambda s:s.update(epoch=2),lambda s:s.update(owner=dict(self.owner,terminal="x")),
                       lambda s:s.update(retirement=1)):
            state=dict(self.store.state)
            mutate(self.store.state)
            self.assertFalse(recover_task(*args,self.row,50,1800,True))
            self.store.state=state


class StaleAdmissionHoldTests(unittest.TestCase):
    setUp=RecoveryPassTests.setUp
    launch=RecoveryPassTests.launch

    def test_a_lead_reserved_and_refused_admission_past_its_bound_gives_the_seat_back(self):
        state=self.store.state
        state["epoch"]=1
        state["actions"]["L"]=dict(id="L",issue=41,stage="issue-team",epoch=1,status="reserved",transport="not-sent",ordinal=1)
        state["issueTeams"]={"41":"L"}
        with patch.object(tr,"require_capacity",side_effect=LaunchHeld("project start gate")),patch.object(tr.time,"time",return_value=1000):
            self.assertFalse(self.launch())
        self.assertEqual(self.store.state["actions"]["L"]["status"],"reserved")          # not yet: the hold is new
        with patch.object(tr,"require_capacity",side_effect=LaunchHeld("project start gate")),patch.object(tr.time,"time",return_value=1000+tr.HOLD_BOUND+1):
            self.assertFalse(self.launch())
        state=self.store.state
        self.assertEqual((state["actions"]["L"]["status"],state["actions"]["L"]["disposition"]),("settled","not-delivered"))
        self.assertIn("slotWait",state["tasks"]["41"])
