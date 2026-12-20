from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused
from kit.runtime.question_sweep import EVIDENCE_BRIEF,advance_sweep,claim_comment, publish_answer, question_evidence, verify_answer
from kit.runtime.worker_receipts import action_area,issue_grant,receive
from test_effects import MemoryStore


class QuestionPublicationTests(unittest.TestCase):
    def setUp(self):
        self.binding = {"slug": "r", "project": {"tracker": {"questions": {"type": "Question"}},
                                               "productOwnerLogin": "owner"}}
        self.store = MemoryStore()
        self.action = dict(id="act", epoch=1, assessment="digest", status="settled", settledAt=0, issue=2)
        self.store.state.update(owner=dict(machine="m"), actions={"act": self.action.copy()})
        self.packet = dict(issue=2, parent=1, answer=dict(id=9, body="Choose option A."))
        self.report = dict(issue=2, answer=9, route="resolve", text="Use option A.", evidence="option A")
        self.notes = {}
        self.posts = []
        self.status = "Answered"
        self.interrupt = True

    def read(self, args):
        if args == ["api", "user"]:
            return {"login": "writer"}
        if "--slurp" in args:
            return [self.notes.get(args[-1].split("?")[0], [])]
        self.assertEqual(args[:3], ["api", "--method", "POST"])
        endpoint = args[3]
        self.posts.append(endpoint)
        self.notes.setdefault(endpoint, []).append(dict(user=dict(login="writer"), body=args[-1][5:], id=len(self.posts)))
        if self.interrupt:
            self.interrupt = False
            raise TimeoutError("response lost")

    def publish(self):
        return publish_answer(self.binding, self.packet, self.report, self.action, lambda: None,
                              lambda i,b: claim_comment({"machine":"m"}, self.store, self.binding,
                                                        lambda:True, self.action, i, b),
                              read=self.read, write_status=lambda _,i,s: setattr(self,"status",s),
                              queue=lambda _,s,**kw: {"items":[{"issue":2}] if self.status==s else []})

    def test_recovers_lost_parent_comment_response_without_double_posting(self):
        with self.assertRaises(TimeoutError):
            self.publish()
        self.assertEqual(self.status, "Answered")
        self.assertEqual(self.publish(), "Resolved")
        self.assertEqual(self.publish(), "Resolved")
        self.assertEqual(self.posts, ["repos/r/issues/1/comments","repos/r/issues/2/comments"])
        self.assertIn("#issuecomment-9", self.notes[self.posts[0]][0]["body"])
        self.assertIn("Closed 1970-01-01.", self.notes[self.posts[1]][0]["body"])

    def test_uncertain_followup_waits_for_visibility_and_never_resends(self):
        self.report.update(route="follow-up",text="Which option should be the default?")
        with self.assertRaises(TimeoutError):
            self.publish()
        held = self.notes.pop(self.posts[0])
        with self.assertRaisesRegex(Refused, "readback"):
            self.publish()
        self.assertEqual((self.status,len(self.posts)), ("Answered",1))
        self.notes[self.posts[0]] = held
        self.assertEqual(self.publish(), "Asked")
        self.assertEqual(len(self.posts),1)

    def test_only_latest_owner_comment_can_support_assessment(self):
        def comment(i, body, login):
            return dict(id=i,body=body,user=dict(login=login),updated_at=f"2026-12-03T00:00:0{i}Z",
                        issue_url="https://api.github.com/repos/r/issues/2")
        pages=[[comment(1,"Old answer","owner"),comment(2,"Suggestion","agent")],
               [comment(3,"Use B","OWNER"),comment(4,"<!-- process-question-review:abc -->\nNote","owner")]]
        read=Mock(side_effect=[dict(number=2,state="open",type=dict(name="Question"),title="Which?",body="A or B"),
                               dict(number=1,repository_url="https://api.github.com/repos/r"),pages])
        packet=question_evidence(self.binding,2,read=read)
        self.assertEqual(packet["answer"]["id"],3)
        with self.assertRaises(Refused):
            verify_answer(packet,self.action,self.report,"approved")
        self.report.update(answer=3,evidence="Use B",text="B")
        verify_answer(packet,self.action,self.report,"approved")

    def test_the_brief_states_the_evidence_rule_and_its_examples_hold_against_the_validator(self):
        for words in ("evidence field","answer.body","character for character","passes","fail"):
            self.assertIn(words, EVIDENCE_BRIEF)
        packet=dict(issue=2,parent=1,answer=dict(id=9,body="Use the second option, and keep the old name."))
        def settle(evidence):
            verify_answer(packet,self.action,dict(self.report,evidence=evidence),"approved")
        passing=["Use the second option"]
        failing=["Owner said: Use the second option","Use second option","Use the second option ... the old name",
                 "The owner chose the second option"]
        for evidence in passing:
            self.assertIn(evidence, EVIDENCE_BRIEF)
            settle(evidence)
        for evidence in failing:
            self.assertIn(evidence, EVIDENCE_BRIEF)
            with self.assertRaisesRegex(Refused,"verbatim excerpt"):
                settle(evidence)

    def test_scheduled_assignment_settles_through_worker_entry_then_reuses_the_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cfg=dict(project="r",machine="m",witness=str(root/"head"),checkoutRoot=str(root/"workers"),
                     workerImage="fixture",targets={"question-sweep":dict(harness="codex",role="business-analyst",model="test-model")})
            self.store.state.update(actions={},jobs={"first":dict(issues=[2],decisions={},state="reserved")})
            def launch(config,store,enabled,source,head,spec,command,files,action,*,writable):
                self.assertFalse(writable)
                self.assertIn("test-model",command)
                self.assertIn(EVIDENCE_BRIEF,command[-1])
                area=action_area(cfg,action["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,action,["docker","run","fixture"])
                self.assertEqual(json.loads(files["packet.json"]),self.packet)
                return "question-worker"
            def tick(slot):
                advance_sweep(cfg,self.store,self.binding,slot,lambda:True,None,observe=lambda *_:self.packet,
                              queue=lambda *_:dict(items=[dict(issue=2)]),publish=publisher)
            publisher=Mock(return_value="Resolved")
            with patch("kit.runtime.question_sweep.review_checkout",return_value=nullcontext(dict(root=tmp))), \
                    patch("kit.runtime.question_sweep.git",return_value="a"*40), \
                    patch("kit.runtime.reviewer_launch.send_reviewer",side_effect=launch) as spawned:
                tick("first")
                tick("first")
                action,=self.store.state["actions"].values()
                area=action_area(cfg,action["id"])
                cmd=area/"grant/process-worker"
                env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                         HC_TERMINAL_ID="question-worker")
                report=root/"assessment.json"
                report.write_text(json.dumps(self.report))
                subprocess.run([cmd,"ack"],env=env,check=True)
                subprocess.run([cmd,"settle","approved",report],env=env,check=True)
                self.assertEqual(receive(cfg,self.store,action["id"])["disposition"],"approved")
                tick("first")
                self.assertEqual(self.store.state["jobs"]["first"]["decisions"],{"2":"Resolved"})
                self.store.state["jobs"]["second"]=dict(issues=[2],decisions={},state="reserved")
                tick("second")
                self.assertEqual(self.store.state["jobs"]["second"]["decisions"],{"2":"already-published"})
                self.assertEqual((spawned.call_count,publisher.call_count),(1,1))

    def test_an_analyst_that_stopped_without_a_result_is_given_the_assessment_once_more(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cfg=dict(project="r",machine="m",witness=str(root/"head"),checkoutRoot=str(root/"workers"),
                     workerImage="fixture",targets={"question-sweep":dict(harness="codex",role="business-analyst",model="test-model")})
            self.store.state.update(actions={},jobs={"first":dict(issues=[2],decisions={},state="reserved")})
            launched=[]
            def launch(config,store,enabled,source,head,spec,command,files,action,*,writable):
                launched.append(action["id"])
                return "question-worker-%d"%len(launched)
            def tick():
                advance_sweep(cfg,self.store,self.binding,"first",lambda:True,None,observe=lambda *_:self.packet,
                              queue=lambda *_:dict(items=[dict(issue=2)]),publish=Mock(return_value="Resolved"))
            def silent():
                row=self.store.state["actions"][launched[-1]]
                row.update(status="settled",disposition="interrupted",voided=True,idleClosed=dict(silentAnalyst=True))
            with patch("kit.runtime.question_sweep.review_checkout",return_value=nullcontext(dict(root=tmp))), \
                    patch("kit.runtime.question_sweep.git",return_value="a"*40), \
                    patch("kit.runtime.reviewer_launch.send_reviewer",side_effect=launch):
                tick()
                silent()
                tick()                                  # the same Question and answer are assessed again, by a new turn
                self.assertEqual(len(set(launched)),2)
                silent()
                with self.assertRaisesRegex(Refused,"ended twice without returning"):
                    tick()                              # never a third, never a silent drop of the answer
                self.assertEqual(len(launched),2)
                self.assertEqual(self.store.state["jobs"]["first"]["decisions"],{})
