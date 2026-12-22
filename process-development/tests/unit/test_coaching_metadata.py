import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import os
import subprocess
from contextlib import nullcontext
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused


class CoachingMetadataTests(unittest.TestCase):
    def test_final_coaching_turn_routes_one_evidenced_owner_handoff_without_another_worker(self):
        from kit.runtime.adjudication import adjudicate_one
        from kit.runtime.plans import read_plan,save_bytes
        from test_effects import MemoryStore
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            store = MemoryStore()
            state = store.state
            state.update(owner=dict(machine="local",terminal="director"))
            slot = "coaching-window"
            digest = save_bytes(directory/"head.coaching-evidence",b'{"findings":["Unresolved QA evidence"]}')
            state.setdefault("jobs",{})[slot] = dict(job="coaching",state="adjudicate-coaching",stopEvidence=digest)
            state["stages"][slot+"/qa"] = ["spent"]*5
            cfg = dict(project=state["project"],machine="local",witness=str(directory/"head"))
            evaluate = Mock()
            for _ in range(2):
                adjudicate_one(cfg,store,None,evaluate)
            evaluate.assert_not_called()
            current = store.read()[1]
            job = current["jobs"][slot]
            self.assertEqual(job["state"],"owner-decision")
            self.assertEqual(list(current["questions"]),[job["question"]])
            details = json.loads(read_plan(directory/"head.alerts",current["questions"][job["question"]]["details"]))
            self.assertEqual(json.loads(details["evidence"])["receipt"],digest)
            self.assertEqual(len(current["stages"][slot+"/qa"]),5)

    def test_blocking_security_feedback_reuses_the_published_scope_and_stage_budgets(self):
        from kit.runtime.authority import canonical
        from kit.runtime.coaching_metadata import correction_from_security
        from kit.runtime.plans import read_plan,save_bytes
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)/"review"
            archive = Path(tmp)/"coaching"
            head = "d"*40
            slot = "window"
            path = ".coaching/changelog.md"
            packet = dict(issue=None,pr=12,head=head,slot=slot,blockAtLevel="R2")
            action = dict(issue=None,pr=12,head=head,stage="security",slot=slot,status="settled",
                          disposition="revision-required",evidence=save_bytes(storage,canonical(packet)))
            finding = dict(level="R2",path=path,line=4,body="Remove the private identifier.")
            report = dict(issue=None,pr=12,head=head,evidence=action["evidence"],verdict="fail",
                          findings=[finding,dict(finding,level="R1",path="unrelated.md")])
            action["assessment"] = save_bytes(storage,canonical(report))
            review = dict(action="signed",head=head,verdict="fail",review=9)
            job = dict(published=dict(pr=12,head=head),publishedFiles=[path])
            state = dict(jobs={slot:job},actions=dict(signed=action),stages={})
            changes = correction_from_security(state,slot,review,storage,archive)
            self.assertEqual(changes["state"],"correction-required")
            self.assertEqual(changes["securityRechecks"][0]["finding"],finding)
            self.assertEqual(json.loads(read_plan(archive,changes["correctionEvidence"]))["findings"],[finding])
            for stage in (slot,slot+"/qa",slot+"/security",slot+"/metadata"):
                state["stages"] = {stage:["used"]*5}
                self.assertEqual(correction_from_security(state,slot,review,storage,archive)["state"],"adjudicate-coaching")
            state["stages"].clear()
            job["publishedFiles"] = ["other.md"]
            self.assertEqual(correction_from_security(state,slot,review,storage,archive)["state"],"adjudicate-coaching")
            job["published"]["head"] = "e"*40
            with self.assertRaises(Refused):
                correction_from_security(state,slot,review,storage,archive)

    def test_registered_architect_submits_the_pr_assessment_through_the_worker_command(self):
        from kit.runtime.coaching_metadata import launch_metadata
        from kit.runtime.worker_receipts import action_area,issue_grant,receive
        from test_effects import MemoryStore
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = dict(project="r/p",worktree=tmp,machine="m",workerImage="fixture",witness=str(root/"head"),
                       checkoutRoot=str(root/"workers"),targets={"completion":dict(role="application-architect",harness="codex",model="chosen")})
            store = MemoryStore()
            store.state.update(project="r/p",owner=dict(machine="m",terminal="director"))
            director = SimpleNamespace(cfg=cfg,store=store,broker=SimpleNamespace(capacity=lambda:(3,[])))
            head,slot = "a"*40,"window"
            store.state.setdefault("jobs",{})[slot] = dict(state="checking-publication",published=dict(pr=12,head=head))
            pull = dict(pr=12,head=head,body='<!-- pr-metadata:\n{"agents":[],"assessments":{"risk":{},"confidence":{}}}\n-->')
            evidence = dict(risk=dict(floor="R1"),confidence=dict(ceiling="C1"),lane=dict(value="Standard"))
            binding = dict(root=tmp,slug="r/p",branch="main")
            def send(cfg,store,enabled,source,head,spec,command,files,action,*,writable):
                self.assertEqual(spec,cfg["targets"]["completion"])
                self.assertFalse(writable)
                self.assertEqual(files["changes.patch"],b"reviewed diff")
                area = action_area(cfg,action["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,action,["docker","run","fixture"])
                return "metadata-architect"
            with patch("kit.runtime.reviewer_launch.review_checkout",side_effect=lambda _:nullcontext(binding)), \
                 patch("kit.runtime.reviewer_launch.git",return_value=head), \
                 patch("kit.runtime.reviewer_launch.send_reviewer",side_effect=send) as start:
                for _ in range(2):
                    action = launch_metadata(director,binding,slot,store.read()[1],pull,dict(evidence=evidence),
                                             root/"head.coaching-evidence","reviewed diff",lambda:None,lambda:True)
                start.assert_called_once()
            area = action_area(cfg,action["id"])
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                       HC_TERMINAL_ID="metadata-architect")
            report = root/"report.json"
            report.write_text(json.dumps(dict(pr=12,head=head,risk="R1",confidence="C1",rationale="Coaching wording.",limitations=[])))
            for args in (["ack"],["settle","approved",report]):
                subprocess.run([area/"grant/process-worker",*args],env=env,check=True)
            self.assertEqual(receive(cfg,store,action["id"])["disposition"],"approved")

    def test_reviewed_pr_requires_same_head_security_metadata_and_resolved_threads(self):
        from kit.runtime.authority import canonical
        from kit.runtime.coaching_metadata import assessed_body,check_publication
        from kit.runtime.plans import save_bytes
        from test_effects import MemoryStore
        store = MemoryStore()
        state = store.state
        owner = state["owner"] = dict(machine="local",terminal="director")
        slot = "window"
        head = "a"*40
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(machine=owner["machine"],project=state["project"],worktree=tmp,witness=str(Path(tmp)/"head"))
            archive = Path(tmp)/"head.coaching-evidence"
            director = SimpleNamespace(cfg=cfg,store=store,broker=SimpleNamespace(capacity=None))
            job = dict(job="coaching",state="checking-publication",lane="High",published=dict(pr=12,head=head))
            state.setdefault("jobs",{})[slot] = job
            meta = dict(agents=[],assessments=dict(risk=dict(level="unknown",assessor=None,domains=["ci-cd"]),
                                                   confidence=dict(level="unknown",assessor=None,basis=[],limitations=[])))
            body = "Lane: High\n\n<!-- pr-metadata:\n"+json.dumps(meta)+"\n-->\n"
            pull = dict(pr=12,head=head,base="main",baseOid="b"*40,state="OPEN",body=body,unresolved=[dict(thread="T1")])
            risk = dict(floor="R2",intermediate=dict(verdict="pending"))
            evidence = dict(risk=risk,confidence=dict(ceiling="C2"),lane=dict(value="High"))
            measurement = dict(current=True,valid=False,validationReport="missing assessor",evidence=evidence)
            binding = dict(root=tmp,slug=state["project"],branch="main")
            review = dict(action="security",head=head,base=pull["baseOid"],verdict="pass",review=52)
            job["securityReview"] = dict(review, head="e"*40)   # a review of another head counts for nothing
            with patch("kit.runtime.config.project_binding",return_value=binding), \
                 patch("kit.runtime.pull_review.review_checkout",side_effect=lambda _:nullcontext(binding)), \
                 patch("kit.runtime.pull_review.inspect_pull",side_effect=lambda *a,**k:dict(pull)), \
                 patch("kit.runtime.pull_review._read_metadata",return_value=measurement), \
                 patch("kit.runtime.reviewer_launch.run_task_security",return_value=dict(securityReview=review)) as secure, \
                 patch("kit.runtime.task_publication.update_description",side_effect=lambda _,n,b:pull.update(body=b)) as edit:
                check_publication(director,slot,lambda:True)
                self.assertEqual(store.state["jobs"][slot]["securityReview"],review)
                self.assertEqual(secure.call_args.kwargs["coaching_slot"],slot)
                with self.assertRaises(Refused):
                    check_publication(director,slot,lambda:True)
                risk["intermediate"]["verdict"] = "passed"
                actor = dict(id="architect-docs",role="architect",model="docs",harness="Codex")
                packet = dict(slot=slot,pr=12,head=head,body=body,actor=actor,evidence=evidence)
                report = dict(pr=12,head=head,confidence="C1",risk="R2",rationale="Process rule.",limitations=[])
                action = dict(stage="coaching-metadata",cause=slot,pr=12,inputHead=head,status="settled",disposition="approved",
                              assessment=save_bytes(archive,canonical(report)),evidence=save_bytes(archive,canonical(packet)))
                store.state["jobs"][slot]["metadataAction"] = "architect"
                store.state["actions"]["architect"] = action
                check_publication(director,slot,lambda:True)
                self.assertEqual(pull["body"],assessed_body(json.loads(canonical(packet)),report))
                measurement["valid"] = True
                check_publication(director,slot,lambda:True)
                self.assertEqual(store.state["jobs"][slot]["state"],"checking-publication")
                pull["unresolved"] = []
                approved = pull["body"]
                pull["body"] = approved.replace("Process rule.","Different assessment.")
                check_publication(director,slot,lambda:True)
                self.assertFalse(store.state["jobs"][slot]["pendingChecks"]["signedAssessment"])
                pull["body"] = approved
                check_publication(director,slot,lambda:True)
                self.assertEqual(store.state["jobs"][slot]["metadataHead"],head)
                self.assertEqual(store.state["jobs"][slot]["state"],"assessed")
                edit.assert_called_once()
                secure.assert_called_once()

    def test_a_settled_architect_turn_without_an_assessment_is_cleared_so_a_fresh_turn_is_assigned(self):
        from kit.runtime.coaching_metadata import check_publication
        from test_effects import MemoryStore
        store = MemoryStore()
        state = store.state
        owner = state["owner"] = dict(machine="local",terminal="director")
        slot, head = "window", "a"*40
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(machine=owner["machine"],project=state["project"],worktree=tmp,witness=str(Path(tmp)/"head"))
            director = SimpleNamespace(cfg=cfg,store=store,broker=SimpleNamespace(capacity=None))
            from kit.runtime.authority import canonical
            from kit.runtime.plans import save_bytes
            packet = dict(slot=slot,pr=12,head=head,body="Lane: Standard\n")
            job = dict(job="coaching",state="checking-publication",lane="Standard",published=dict(pr=12,head=head),
                       metadataAction="architect")
            state.setdefault("jobs",{})[slot] = job
            state["actions"]["architect"] = dict(stage="coaching-metadata",cause=slot,pr=12,inputHead=head,status="settled",
                                                 disposition="interrupted",
                                                 evidence=save_bytes(Path(tmp)/"head.coaching-evidence",canonical(packet)))
            body = "Lane: Standard\n"
            pull = dict(pr=12,head=head,base="main",baseOid="b"*40,state="OPEN",body=body,unresolved=[])
            evidence = dict(risk=dict(floor="R1",intermediate=dict(verdict="not required")),confidence=dict(ceiling="C2"),
                            lane=dict(value="Standard"))
            measurement = dict(current=True,valid=False,validationReport="",evidence=evidence)
            binding = dict(root=tmp,slug=state["project"],branch="main")
            with patch("kit.runtime.config.project_binding",return_value=binding), \
                 patch("kit.runtime.pull_review.review_checkout",side_effect=lambda _:nullcontext(binding)), \
                 patch("kit.runtime.pull_review.inspect_pull",side_effect=lambda *a,**k:dict(pull)), \
                 patch("kit.runtime.pull_review._read_metadata",return_value=measurement):
                check_publication(director,slot,lambda:True)
            self.assertIsNone(store.state["jobs"][slot]["metadataAction"])

    def test_only_registered_assessor_fields_are_writable_within_measured_bounds(self):
        from kit.runtime.coaching_metadata import assessed_body
        actor = dict(id="architect-codex-model",role="architect",harness="Codex",model="model")
        meta = dict(agents=[],assessments=dict(risk=dict(level="unknown",assessor=None,domains=["ci-cd"]),
                                              confidence=dict(level="unknown",assessor=None,basis=["Verified notes"],limitations=[])))
        original = "Lane: High\n\n<!-- pr-metadata:\n"+json.dumps(meta)+"\n-->\n"
        packet = dict(head="a"*40,pr=12,actor=actor,body=original,
                      evidence=dict(confidence=dict(ceiling="C2"),risk=dict(floor="R2"),lane=dict(value="High")))
        assessment = dict(pr=12,head="a"*40,risk="R2",rationale="Only the reviewed process instructions change.",
                          confidence="C1",limitations=["No hosted application behavior was exercised."])
        body = assessed_body(packet,assessment)
        from kit.runtime.metadata_correction import split_block
        start,raw,end = split_block(body)
        revised = json.loads(raw)
        self.assertEqual((start,end),("Lane: High\n\n","\n"))
        self.assertEqual(revised["agents"],[actor])
        self.assertEqual(revised["assessments"]["risk"]["domains"],["ci-cd"])
        self.assertEqual(revised["assessments"]["confidence"]["basis"],["Verified notes"])
        for wrong in (dict(pr=13),dict(head="b"*40),dict(confidence="C3"),dict(risk="R1"),dict(domains=["custom"])):
            with self.subTest(wrong=wrong),self.assertRaises(Refused):
                assessed_body(packet,dict(assessment,**wrong))
