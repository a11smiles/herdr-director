import subprocess
import unittest
from unittest.mock import Mock,patch

from kit.runtime.task_recovery import (assignment,director_area,escalate_fallback,qa_deferred,send_reminder,
                                       track_assignments,under_review)
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class RecoveryStepTests(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore()
        state=self.store.state
        self.owner=dict(machine="host",terminal="director")
        state.update(project="r",owner=self.owner,directorBootstrap=dict(epoch=1),
                     directorLaunch=dict(self.owner,id="a"*64,state="launched"))
        begin_task(state,41,["Verify the written criterion."])
        state["tasks"]["41"].update(stage="development",scope_evidence="accepted")
        self.channel=Mock(store=self.store,cfg=dict(project="r",machine="host",worktree="/project",witness="/journal/head"))
        self.channel.enabled.return_value=True

    def row(self,**extra):
        state=self.store.state
        return dict(assignment(state,"41",state["tasks"]["41"]),due=10,**extra)

    def test_review_assignment_blocks_only_its_own_issue_while_current(self):
        state=dict(reviewAssignments={"r1":dict(issue=41),"r2":dict(issue=42)})
        with patch("kit.runtime.task_recovery.current_assignment",side_effect=lambda live,receipt:receipt=="r1"):
            self.assertTrue(under_review(state,41))
            self.assertFalse(under_review(state,42))
            self.assertFalse(under_review(state,43))
        self.assertFalse(under_review({},41))

    def test_director_area_requires_the_launched_director_to_still_hold_its_terminal(self):
        state=self.store.state
        with patch("kit.runtime.director_channel.mailbox",return_value="area") as mailbox:
            self.assertEqual(director_area(self.channel,state,lambda *_:"director"),"area")
            mailbox.assert_called_once_with(self.channel.cfg,"a"*64)
            self.assertIsNone(director_area(self.channel,state,lambda *_:"replacement"))
            for change in (dict(state="launching"),dict(terminal="other")):
                with self.subTest(change=change):
                    live=dict(state,directorLaunch=dict(state["directorLaunch"],**change))
                    self.assertIsNone(director_area(self.channel,live,lambda *_:"director"))

    def test_assignments_are_tracked_refreshed_and_pruned_when_finished(self):
        state=self.store.state
        begin_task(state,42,["Another criterion."])
        state["tasks"]["42"].update(stage="complete",scope_evidence="accepted")
        state["taskRecovery"]={"43":dict(source="gone")}
        pending,changed=track_assignments(state,100,50)
        self.assertEqual(list(pending),["41"])
        self.assertTrue(changed)
        self.assertEqual((pending["41"]["due"],pending["41"]["escalationOwner"]),(150,"director"))
        self.assertNotIn("43",state["taskRecovery"])
        again,changed=track_assignments(state,500,50)
        self.assertFalse(changed)
        self.assertEqual(again["41"]["due"],150)
        state["tasks"]["41"]["stage"]="qa"
        moved,changed=track_assignments(state,500,50)
        self.assertEqual((changed,moved["41"]["due"]),(True,550))
        state["landedTasks"]={"41":{}}
        self.assertEqual(track_assignments(state,500,50)[0],{})

    def test_verified_test_defers_recovery_until_its_next_check(self):
        live=dict(actions={"w":dict(qaProgress=dict(state="verified-test",checkAt=20))})
        for task,now,expected in ((dict(active="w"),20,True),(dict(active="w"),21,False),(dict(),0,False)):
            with self.subTest(now=now):
                self.assertIs(qa_deferred(live,task,now),expected)
        live["actions"]["w"]["qaProgress"]=dict(state="running")
        self.assertFalse(qa_deferred(live,dict(active="w"),0))
        live["actions"]["w"]={}
        self.assertFalse(qa_deferred(live,dict(active="w"),0))

    def test_unanswered_reminder_queues_one_owner_question_and_records_its_key(self):
        row=self.row(escalation=dict(state="sent",at=100))
        self.store.state["taskRecovery"]={"41":row}
        task=self.store.state["tasks"]["41"]
        args=(self.channel,self.store.state,"41",row,task,self.owner,1)
        with patch("kit.runtime.alerts.queue_question",return_value="q1") as queue:
            escalate_fallback(*args,1899,1800)
            escalate_fallback(*args,1900,1800)
            self.assertEqual(self.store.state["taskRecovery"]["41"]["fallback"],"q1")
            queue.assert_called_once()
            packet=queue.call_args.args[3]
            self.assertEqual((packet["issue"],packet["action"]),(41,"task-recovery/"+row["source"]))
            self.assertIn("Task #41 (development, dispatch",packet["evidence"])
            self.assertTrue(queue.call_args.kwargs["eligible"](self.store.state))
            self.assertFalse(queue.call_args.kwargs["eligible"](dict(self.store.state,epoch=7)))
            for blocked in (dict(row,fallback="q0"),):
                escalate_fallback(self.channel,self.store.state,"41",blocked,task,self.owner,1,5000,1800)
            live=dict(self.store.state,reviewAssignments={"r":dict(issue=41,fallback="q9")})
            escalate_fallback(self.channel,live,"41",row,task,self.owner,1,5000,1800)
            self.assertEqual(queue.call_count,1)
            queue.return_value=None
            self.store.state["taskRecovery"]["41"].pop("fallback")
            escalate_fallback(*args,5000,1800)
            self.assertNotIn("fallback",self.store.state["taskRecovery"]["41"])

    def test_reminder_is_claimed_then_records_each_delivery_outcome(self):
        outcomes=[(Mock(returncode=0),"sent"),(Mock(returncode=1),"send-failed"),
                  (OSError("no hc"),"delivery-unconfirmed"),(subprocess.TimeoutExpired("hc",15),"delivery-unconfirmed")]
        for delivered,expected in outcomes:
            with self.subTest(expected=expected):
                row=self.row()
                self.store.state["taskRecovery"]={"41":dict(row)}
                seen=[]
                def send(command,**kwargs):
                    seen.append((command,self.store.state["taskRecovery"]["41"]["escalation"]["state"]))
                    if isinstance(delivered,BaseException):
                        raise delivered
                    return delivered
                send_reminder(self.channel,"41",row,self.owner,1,77,send)
                self.assertEqual(seen,[(["hc","send","director","start"],"claimed")])
                self.assertEqual(self.store.state["taskRecovery"]["41"]["escalation"],dict(state=expected,at=77))
        row=self.row()
        sent=Mock()
        for record in (dict(row,escalation=dict(state="sent",at=1)),dict(row,source="other"),None):
            with self.subTest(record=record):
                self.store.state["taskRecovery"]={} if record is None else {"41":record}
                send_reminder(self.channel,"41",row,self.owner,1,77,sent)
        sent.assert_not_called()
        send_reminder(self.channel,"41",row,dict(self.owner,terminal="replacement"),1,77,sent)
        send_reminder(self.channel,"41",row,self.owner,2,77,sent)
        sent.assert_not_called()
