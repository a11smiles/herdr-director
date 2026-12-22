"""A stale QA record is the QA analyst's to measure and the architect's to publish, never a developer's: a record-only
turn would make a new head and void every review. It goes to QA once per head; when QA or the completion stage is
spent, or QA leaves a row blocked, the answer stands and the Task completes with the record as QA wrote it."""
from copy import deepcopy
from unittest.mock import Mock, patch
import tempfile
import unittest

import test_adjudication_routes as base
from kit.runtime import adjudication as adj
from kit.runtime.task_publication import TaskPublication, provenance_handoff, stalled_record

HEAD = "a" * 40


class NeverDevelopmentTests(base.GateFixture):
    def test_a_qa_record_decision_goes_to_the_completion_check_never_to_development_or_the_governor(self):
        for exhausted,reason in (([],"unchanged qa-record finding"),(["qa"],"stage limit"),(["completion"],"stage limit")):
            with self.subTest(exhausted):
                self.store.state["tasks"]["1"].pop("gateForward",None)
                self.gate(gate="qa-record",exhausted=exhausted,reason=reason)
                _,state = self.store.read()
                with patch.object(adj,"decide_case") as decide, patch("builtins.print"):
                    adj.adjudicate_gate(self.cfg,self.store,state,1,Mock(),Mock(),repair=Mock(),clock=lambda:1000)
                task = self.store.state["tasks"]["1"]
                self.assertFalse(decide.called)
                self.assertEqual((task["stage"],task.get("gateCorrection"),task.get("qaRecordRaised"),task.get("gateFindings",[]),
                                  task["gateForward"]["step"]),("verify-task-completion",None,HEAD,[],"answered"))


class HandoffTests(unittest.TestCase):
    def setup(self,qa):
        task = dict(stage="verify-task-completion",active=None,publication=dict(pr=77,head=HEAD),qaReceipt="q",
                    historyBaseline=dict(remaining=dict(qa=qa,completion=3)))
        return dict(actions={},stages={},tasks={"7":task},epoch=1),task

    def test_the_record_goes_to_qa_once_with_the_head_marked_raised(self):
        state,task = self.setup(3)
        result = dict(next="refresh-qa-record",pr=77,head=HEAD,rows=["lint"],digest="d"*64)
        changes = provenance_handoff(state,task,7,result,gate="qa-record")
        # The head is marked raised when QA's answer is accepted (assess_qa), never by the raise: an answer that settles nothing
        # and names nothing spends no memory.
        self.assertEqual((changes["stage"],changes["rechecks"]["qa"]),("qa","d"*64))
        self.assertNotIn("qaRecordRaised",changes)

    def test_a_spent_qa_stage_does_not_adjudicate_the_record_it_completes_with_it_as_written(self):
        state,task = self.setup(0)
        result = dict(next="refresh-qa-record",pr=77,head=HEAD,rows=["lint"],digest="d"*64)
        changes = provenance_handoff(state,task,7,result,gate="qa-record")
        self.assertEqual((changes["stage"],changes["qaRecordRaised"]),("verify-task-completion",HEAD))
        self.assertNotIn("gateDecision",changes)


class CallerTests(unittest.TestCase):
    def run_pass(self,complete,verdict=None,stage="complete",extra=None):
        with tempfile.TemporaryDirectory() as tmp:
            lead = dict(reviewVerdict=verdict) if verdict else {}
            state = dict(project="o/r",epoch=1,owner=dict(machine="m"),actions=dict(lead=lead),stages={},issueTeams={"7":"lead"},
                         tasks={"7":dict(stage=stage,active=None,publication=dict(pr=77,head=HEAD),prReceipt="old",qaReceipt="q",
                                         historyBaseline=dict(remaining=dict(qa=3,completion=3)),**(extra or {}))})
            store = Mock()
            store.read.side_effect = lambda:("tip",deepcopy(state))
            store.append.side_effect = lambda tip,live:state.update(live)
            job = TaskPublication(dict(machine="m",witness=tmp+"/head",worktree=tmp),store,lambda:True)
            try:
                with patch("kit.runtime.task_publication.project_binding",return_value=dict(slug="o/r")):
                    job.advance(complete=complete)
            finally:
                job.close()
            return state["tasks"]["7"]

    def test_only_the_not_ready_verdict_path_asks_for_the_record_and_the_raise_is_recorded(self):
        answer = dict(next="refresh-qa-record",pr=77,head=HEAD,rows=["lint"],digest="d"*64)
        complete = Mock(return_value=answer)
        verdict = dict(action="rv",status="Not Ready",pr=77,head=HEAD)
        task = self.run_pass(complete,verdict)
        self.assertEqual(complete.call_args.kwargs.get("qa_record"),True)
        self.assertEqual((task["stage"],task.get("qaRecordRaised")),("qa",None))
        complete = Mock(return_value=dict(next="complete",pr=77,head=HEAD,status="Complete"))
        self.run_pass(complete,None,stage="verify-task-completion")
        self.assertFalse(complete.call_args.kwargs.get("qa_record"))

    def test_a_task_the_review_already_returned_to_complete_gets_the_record_once_after_install(self):
        answer = dict(next="refresh-qa-record",pr=77,head=HEAD,rows=["lint"],digest="d"*64)
        verdict = dict(action="rv",status="Not Ready",pr=77,head=HEAD)
        complete = Mock(return_value=answer)
        task = self.run_pass(complete,verdict,extra=dict(gateRechecked="rv"))
        self.assertEqual(complete.call_args.kwargs.get("qa_record"),True)
        self.assertEqual((task["stage"],task.get("qaRecordRaised")),("qa",None))
        complete = Mock(return_value=dict(next="complete",pr=77,head=HEAD,status="Complete"))
        task = self.run_pass(complete,verdict,extra=dict(gateRechecked="rv"))
        self.assertEqual(task["qaRecordRaised"],HEAD)

    def test_a_ready_task_a_task_with_no_verdict_and_a_head_already_raised_are_never_pulled_back(self):
        complete = Mock(return_value=dict(next="complete",pr=77,head=HEAD,status="Complete"))
        for name,verdict,extra in (("ready",dict(action="rv",status="Ready",pr=77,head=HEAD),dict(gateRechecked="rv")),
                                   ("no verdict",None,{}),
                                   ("raised",dict(action="rv",status="Not Ready",pr=77,head=HEAD),dict(gateRechecked="rv",qaRecordRaised=HEAD))):
            with self.subTest(name):
                self.run_pass(complete,verdict,extra=extra)
                self.assertFalse(complete.called)


class StalledRecordTests(unittest.TestCase):
    def test_the_verdict_read_is_the_recorded_one_for_the_current_head(self):
        verdict = dict(action="rv",status="Not Ready",pr=77,head=HEAD)
        task = dict(publication=dict(pr=77,head=HEAD),gateRechecked="rv")
        state = dict(actions=dict(lead=dict(reviewVerdict=verdict)),issueTeams={"7":"lead"},stages={})
        self.assertTrue(stalled_record(state,"7",task))
        # A review of this head that approved it, recorded after the lead's Not Ready, ends the stall.
        state["stages"]["7/delivery-review"] = ["later"]
        state["actions"]["later"] = dict(disposition="approved",head=HEAD)
        self.assertFalse(stalled_record(state,"7",task))
        state["actions"]["later"] = dict(disposition="approved",head="b"*40)
        self.assertTrue(stalled_record(state,"7",task))
