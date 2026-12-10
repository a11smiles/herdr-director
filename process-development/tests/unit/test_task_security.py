import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import BudgetExhausted, Refused, new_state
from kit.runtime.task_security import admit_security,publish_security,verify_security,security_correction
from kit.runtime.plans import save_bytes
from kit.runtime.workflow import begin_task,authorize_stage,finish_stage
from kit.runtime.dispatch import acknowledge
from kit.runtime.security_threads import resolve_verified


class TaskSecurityTests(unittest.TestCase):
    def setUp(self):
        self.head = "a"*40
        self.packet = dict(issue=7,pr=77,head=self.head,base="c"*40,blockAtLevel="R3")
        self.identity = dict(issue=7,pr=77,head=self.head,evidence="b"*64)
        self.finding = dict(path="src/a.py",line=3,body="Missing access check",level="R3")

    def test_only_the_configured_risk_threshold_determines_the_signed_verdict(self):
        report = dict(self.identity,verdict="fail",findings=[self.finding])
        verify_security(self.packet,self.identity,report,"revision-required")
        for replacement in (dict(verdict="pass"),dict(head="c"*40),dict(findings=[dict(self.finding,line=0)]),
                            dict(findings=[dict(self.finding,path="../outside")])):
            with self.subTest(replacement=replacement),self.assertRaises(Refused):
                verify_security(self.packet,self.identity,dict(report,**replacement),"revision-required")
        verify_security(self.packet,self.identity,dict(report,verdict="pass",findings=[dict(self.finding,level="R2")]),"approved")

    def test_coaching_security_uses_the_published_window_without_a_tracker_task(self):
        from kit.runtime.task_security import admit_coaching_security
        state = new_state("fixture")
        state.update(epoch=1,owner=dict(machine="local",terminal="director"))
        slot = "fixture/coaching/window"
        job = dict(job="coaching",state="checking-publication",published=dict(pr=77,head=self.head))
        state.setdefault("jobs",{})[slot] = job
        packet = dict(self.packet,issue=None,slot=slot)
        def admit(evidence):
            return admit_coaching_security(state,None,"security","security/"+evidence,state["epoch"],
                                           packet=packet,evidence=evidence)
        with self.assertRaises(Refused):
            packet["pr"] = 78
            admit("a"*64)
        packet["pr"] = 77
        first = admit("a"*64)
        self.assertEqual(first,admit("a"*64))
        self.assertIsNone(first["issue"])
        self.assertEqual(first["pr"],77)
        with self.assertRaises(Refused):
            admit("b"*64)
        self.assertEqual(list(state["actions"]),[first["id"]])

    def test_current_pass_requires_specific_evidence_for_every_prior_blocking_finding(self):
        prior=[dict(id="original")]
        packet=dict(self.packet,rechecks=prior)
        report=dict(self.identity,verdict="pass",findings=[],rechecks=[dict(id="original",fixed=True,evidence="Verified the row")])
        verify_security(packet,self.identity,report,"approved")
        for changes in (dict(rechecks=[]),dict(rechecks=[dict(id="wrong",fixed=True,evidence="checked")]),
                        dict(rechecks=[dict(id="original",fixed=False,evidence="still failing")])):
            with self.assertRaises(Refused):
                verify_security(packet,self.identity,dict(report,**changes),"approved")

    def test_independent_reply_keeps_a_security_thread_open(self):
        action=dict(self.identity,disposition="approved")
        original=dict(author=dict(login="writer"),pullRequestReview=dict(fullDatabaseId="3"),
                      originalCommit=dict(oid="b"*40),originalLine=3,body="[R3] Missing access check",fullDatabaseId="4")
        node=dict(id="thread",isResolved=False,path=self.finding["path"],pullRequest=dict(number=77,state="OPEN",headRefOid=self.head,
                  repository=dict(nameWithOwner="o/r")),comments=dict(totalCount=2,nodes=[original,dict(author=dict(login="person"),body="Still open")]))
        read=Mock(side_effect=[dict(login="writer"),dict(data=dict(node=node)),dict(data=dict(node=node))])
        fence=Mock()
        resolve_verified(dict(slug="o/r"),action,dict(rechecks=[dict(id="finding",review=3,head="b"*40,finding=self.finding)]),
                         dict(verdict="pass",head=self.head,rechecks=[dict(id="finding",fixed=True,evidence="verified")]),
                         [dict(thread="thread",path=self.finding["path"])],fence,read=read)
        fence.assert_not_called()
        self.assertEqual(read.call_count,3)

    def test_five_security_assessments_across_heads_exhaust_only_the_security_stage(self):
        state = new_state("o/r")
        task = dict(stage="verify-task-completion",completionCheck=dict(next="review-task-security"),publication=dict(pr=77))
        state.update(epoch=1,tasks={"7":task})
        for i in range(6):
            head,evidence = str(i)*40,str(i)*64
            task["publication"]["head"]=head
            def reserve():
                return admit_security(state,7,"security","security/"+evidence,1,packet=dict(self.packet,head=head),evidence=evidence)
            if i==5:
                with self.assertRaises(BudgetExhausted):
                    reserve()
            else:
                action = reserve()
                self.assertEqual(action["ordinal"],i+1)
                action.update(status="settled",disposition="approved")

    def test_measured_security_fix_reuses_the_task_and_only_rechecks_the_corrected_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"evidence"
            plan=save_bytes(root,b"## Criterion 1\n> AC1\nVerify the requirement.\n## Scope\n- `src/a.py`\n")
            state=new_state("o/r")
            state["epoch"]=1
            begin_task(state,7,["AC1"])
            task=state["tasks"]["7"]
            def run(stage):
                action=authorize_stage(state,7,stage,1)
                acknowledge(state,action["id"],1,"t1")
                finish_stage(state,7,action["id"],1,"approved")
                return action
            for stage in ("plan","development","conformance","qa","completion"):
                action=run(stage)
                if stage=="development":
                    action["head"]=self.head
                    task["artifact"]=action["id"]
            evidence=save_bytes(root,json.dumps(self.packet).encode())
            identity=dict(self.identity,evidence=evidence)
            report=dict(identity,verdict="fail",findings=[self.finding,dict(self.finding,level="R0",path="unrelated")])
            assessment=save_bytes(root,json.dumps(report).encode())
            state["actions"]["security"]=dict(identity,assessment=assessment,status="settled",stage="security",disposition="revision-required")
            task.update(stage="verify-task-completion",approvedPlan=plan,publication=dict(pr=77,head=self.head),
                        securityReview=dict(action="security",head=self.head,verdict="fail",review=901))
            task.update(security_correction(state,7,root,root))
            correction=run("development")
            self.assertEqual(correction["ordinal"],2)
            self.assertEqual(json.loads((root/correction["gateEvidence"]).read_bytes())["findings"],[self.finding])
            for stage in ("conformance","qa","completion"):
                self.assertEqual(run(stage)["ordinal"],2)
            self.assertEqual(task["stage"],"publish-task-pr")
            self.assertEqual(len(state["stages"]["7/plan"]),1)

    def test_recovery_after_lost_publication_response_checks_each_inline_finding(self):
        action = dict(self.identity,assessment="c"*64)
        report = dict(self.identity,verdict="fail",findings=[self.finding])
        reviews,comments = [],[]
        def read(args):
            if args[-1]=="user":
                return dict(login="writer")
            if args[-1].endswith("77"):
                return dict(head=dict(sha=self.head))
            return [comments if "/comments?" in args[-1] else reviews]
        def submit(args,**options):
            payload = json.loads(options["input"])
            reviews.append(dict(id=8,body=payload["body"],commit_id=payload["commit_id"],state="COMMENTED",user=dict(login="writer")))
            comments.extend(dict(row,pull_request_review_id=8,original_commit_id=self.head) for row in payload["comments"])
            return SimpleNamespace(returncode=1)
        send = Mock(side_effect=submit)
        def publish():
            return publish_security(dict(slug="o/r"),action,report,"model",Mock(),read=read,run=send)
        self.assertEqual(publish(),8)
        self.assertEqual(publish(),8)
        comments.clear()
        with self.assertRaises(Refused):
            publish()
        send.assert_called_once()
