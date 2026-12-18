import dataclasses
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from kit.runtime.reviews import Correction, correction_action, retain_finding, apply_review_ruling, ReviewStopped, Refused
from kit.runtime.broker import admitted_stage
from kit.runtime.dispatch import acknowledge, BudgetExhausted
from kit.runtime.workflow import begin_task, finish_stage
from kit.runtime.reviews import record_stop
from test_effects import MemoryStore
from unittest.mock import Mock
from kit.runtime.worker_receipts import action_area
from kit.runtime.adjudication import adjudicate_one
from kit.runtime.directions import record_direction
from kit.runtime.plans import save_plan
from kit.runtime.scope_split import route_split


class CorrectionTests(unittest.TestCase):
    def test_revision_diff_keeps_original_finding_references_and_measures_shared_callers(self):
        from kit.runtime.reviews import revision_evidence
        criteria=["Check admissions.","Check project links."]
        old=("## Criterion 1\n> Check admissions.\nUse shared check.\n## Criterion 2\n> Check project links.\n"
             "Read from the working directory.\n## shared check\nRun without the lock.\n## Scope\n- `file`")
        new=old.replace("without the lock","with the admission lock")
        entries=[dict(kind="criterion-gap",criterion=c,expected="pass",observed="failed") for c in criteria]
        record=dict(receipt="prior",plan="old-digest",reviewedPlan=old,references=["prior/1","prior/2"],
                    finding=dict(kind="plan-findings",findings=entries))
        rows=revision_evidence([record],new,criteria)
        self.assertEqual([(r["reference"],r["changed"]) for r in rows],[("prior/1",True),("prior/2",False)])
        self.assertIn("with the admission lock",rows[0]["difference"][-1])
        self.assertEqual(rows[1]["difference"],[])
        self.assertEqual(record["reviewedPlan"],old)

    def test_signed_resolution_must_cover_each_original_finding_on_the_revised_plan(self):
        from kit.runtime.reviews import verify_plan_resolutions
        action=dict(priorPlanReviews=["one","two"],plan="revised")
        prior={"one":{"kind":"criterion-gap"},"two":{"kind":"plan-findings","findings":[{},{}]}}
        rows=[dict(reference=ref,evidence="Observed "+ref) for ref in ("one/1","two/1","two/2")]
        verify_plan_resolutions(action,dict(plan="revised",resolutions=rows),prior.__getitem__)
        for plan,incomplete in (("prior",rows),("revised",rows[:2]),("revised",[rows[0],rows[0],rows[2]]),
                                ("revised",rows[:2]+[dict(reference="two/2",evidence=" ")])):
            with self.subTest(plan=plan,rows=incomplete),self.assertRaises(Refused):
                verify_plan_resolutions(action,dict(plan=plan,resolutions=incomplete),prior.__getitem__)
    def test_plan_verdict_retains_all_findings_only_when_each_is_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"outbox").mkdir()
            gap=dict(kind="criterion-gap",criterion="AC1",expected="two",observed="one")
            extra=dict(kind="extra-step",step="Change color.",expected="scope",observed="extra")
            def submit(entries,stage):
                data=json.dumps(dict(kind="plan-findings",findings=entries)).encode()
                digest=hashlib.sha256(data).hexdigest()
                (root/"outbox"/(digest+".finding")).write_bytes(data)
                retain_finding(root,digest,["AC1"],"Change color.",stage=stage)
                return (root/("finding-"+digest)).read_bytes()
            for entries,stage in (([gap,extra],"qa"),([gap,gap],"plan"),([],"plan"),
                                  ([gap,dict(extra,step="Another step.")],"plan")):
                with self.subTest(entries=entries,stage=stage),self.assertRaises(Refused):
                    submit(entries,stage)
                self.assertFalse(list(root.glob("finding-*")))
            self.assertEqual(json.loads(submit([gap,extra],"plan"))["findings"],[gap,extra])
    def test_review_stops_after_a_migrated_rejection_and_scope_adjudication_binds_across_restart(self):
        with self.subTest('first new rejection after a migrated rejection stops review'):
            from kit.runtime.migration import history_baseline
            store = MemoryStore()
            begin_task(store.state,1,["AC1"])
            task = store.state["tasks"]["1"]
            task.update(historyBaseline=history_baseline({"plan":dict(receipts=["initial"],complete=True,
                                                                     stopped=False,lastRejected=True)}),
                        candidatePlan="a"*64)
            action = admitted_stage(store.state,1,"plan","after-migration",1,require_plan=True)
            self.assertEqual(action["ordinal"],2)
            acknowledge(store.state,action["id"],1,"t1")
            action["finding"] = "f"*64
            finish_stage(store.state,1,action["id"],1,"revision-required")
            record_stop(store.state,task,action)
            task["candidatePlan"] = "b"*64
            with self.assertRaises(ReviewStopped):
                admitted_stage(store.state,1,"plan","new-candidate",1,require_plan=True)
        with self.subTest('rejection of one governed attempt binds scope adjudication across rest'):
            self.setUp()
            store = MemoryStore()
            store.state["owner"] = {"machine":"m","terminal":"t1"}
            begin_task(store.state,1,["AC1"])
            def task():
                return store.state["tasks"]["1"]
            def dispatch(ordinal):
                return admitted_stage(store.state,1,"plan",str(ordinal),1,require_plan=True)
            for n in range(1,4):
                task()["candidatePlan"] = f"{n:064x}"
                if n >= 3:
                    with self.assertRaises(ReviewStopped):
                        dispatch(n)
                    stop = task()["reviewStop"]
                    action = f"review/plan/{stop['receipt']}/{task()['candidatePlan']}"
                    packet = dict(project="r",issue=1,action=action)
                    ruling = dict(route="implement",choice="review-corrected-candidate",criterion="AC1",action=action)
                    with self.assertRaises(Refused):
                        apply_review_ruling(store,"m",1,dict(packet,action="other"),ruling)
                    apply_review_ruling(store,"m",1,packet,ruling)
                    # the Governor's permit is marked as the process's own; an owner's permit carries no mark
                    self.assertEqual(task().pop("forwardPermit"),stop["receipt"])
                rec = dispatch(n)
                acknowledge(store.state,rec["id"],1,"t1")
                rec["finding"] = "f"*64
                finish_stage(store.state,1,rec["id"],1,"revision-required")
                if rec["disposition"] == "revision-required":
                    record_stop(store.state,task(),rec)
                if n >= 3:
                    apply_review_ruling(store,"m",1,packet,ruling)
                    self.assertNotIn("reviewPermit",task())
            self.assertEqual(task()["stage"],"adjudicate-review-scope")
            restarted=MemoryStore()
            restarted.tip,restarted.state=store.read()
            for attempt in ("v8","renamed-branch","new-worker"):
                with self.assertRaises(Refused):
                    admitted_stage(restarted.state,1,"plan",attempt,1,require_plan=True)
        with self.subTest('rejections of the forward default cycle in the stage until its turn limit'):
            store = MemoryStore()
            begin_task(store.state,1,["AC1"])
            task = store.state["tasks"]["1"]
            dispositions = []
            for n in range(1,6):
                task["candidatePlan"] = f"{n:064x}"
                if n >= 3:
                    with self.assertRaises(ReviewStopped):
                        admitted_stage(store.state,1,"plan",str(n),1,require_plan=True)
                    stop = task["reviewStop"]
                    task.update(reviewRoute="review-corrected-candidate",adjudicatedCandidate=task["candidatePlan"],
                                reviewPermit=dict(candidate=task["candidatePlan"],receipt=stop["receipt"]),
                                forwardPermit=stop["receipt"])
                action = admitted_stage(store.state,1,"plan",str(n),1,require_plan=True)
                self.assertEqual(bool(action.get("reviewAuthorization",{}).get("forward")),n >= 3)
                self.assertNotIn("forwardPermit",task)
                acknowledge(store.state,action["id"],1,"t1")
                action["finding"] = "f"*64
                finish_stage(store.state,1,action["id"],1,"revision-required")
                record_stop(store.state,task,action)
                dispositions.append(action["disposition"])
                if n in (2,3,4):
                    self.assertEqual((task["stage"],task["reviewStop"]["receipt"]),("plan",action["id"]))
                    self.assertFalse({"scopeReview","reviewPermit","reviewRoute"} & set(task))
            self.assertEqual(dispositions,["revision-required"]*4+["exhausted"])
            self.assertEqual(task["stage"],"owner-decision")
            self.assertNotIn("scopeReview",task)
            task["candidatePlan"] = "6"*64
            with self.assertRaises((BudgetExhausted,ReviewStopped)):
                admitted_stage(store.state,1,"plan","6",1,require_plan=True)
            self.assertEqual(len(restarted.state["stages"]["1/plan"]),3)
            from kit.runtime.reviews import accept_scope_review
            with self.assertRaises(Refused):
                accept_scope_review(restarted,{"machine":"m","terminal":"t2"},1,rec["id"])
            accepted=accept_scope_review(restarted,{"machine":"m","terminal":"t1"},1,rec["id"])
            rev=restarted.tip
            self.assertEqual(accept_scope_review(restarted,{"machine":"m","terminal":"t1"},1,rec["id"]),accepted)
            self.assertEqual(restarted.tip,rev)
            self.assertEqual((accepted["stage"],accepted["receipt"]),("plan",rec["id"]))
        with self.subTest('corrected plan is governed once and receives one permit'):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                store = MemoryStore()
                store.state["owner"] = {"machine":"m","terminal":"t1"}
                begin_task(store.state,1,["AC1"])
                cfg = dict(machine="m",project="r",witness=str(root/"head"),checkoutRoot=tmp,
                           taskSources={"1":{"implementationRisk":"low"}}, governorEvidence=str(root/"governor"))
                for n in range(3):
                    task = store.state["tasks"]["1"]
                    text = f"## Criterion 1\nAC1\nImplement revision {n}.\n## Scope\n- `a`\n"
                    task["candidatePlan"],_ = save_plan(root/"head.plans",text,task["criteria"])
                    if n == 2:
                        break
                    action = admitted_stage(store.state,1,"plan",str(n),1,require_plan=True)
                    acknowledge(store.state,action["id"],1,"t1")
                    data = json.dumps(dict(kind="criterion-gap",criterion="AC1",expected="yes",observed=f"failure {n}")).encode()
                    action["finding"] = hashlib.sha256(data).hexdigest()
                    area = action_area(cfg,action["id"])
                    area.mkdir()
                    (area/("finding-"+action["finding"])).write_bytes(data)
                    finish_stage(store.state,1,action["id"],1,"revision-required")
                    record_stop(store.state,task,action)
                def evaluate(case):
                    self.assertIn("Implement revision 2.",case["evidence"])
                    sequence=json.loads(case["evidence"])["sequence"]
                    self.assertEqual([r["finding"]["observed"] for r in sequence],["failure 0","failure 1"])
                    for index,entry in enumerate(sequence):
                        self.assertIn(f"Implement revision {index}.",entry["reviewedPlan"])
                        self.assertIn(entry["receipt"],store.state["actions"])
                    return {"ruling":dict(case,actor="codex-governor",model="gpt-6.2-astra",
                        choice="review-corrected-candidate",criterion="AC1",nextActor="reviewer",
                        closure="The reviewer verifies AC1.", indeterminate=False), "signature":"fixture"}
                model = Mock(side_effect=evaluate)
                authority = Mock()
                exhausted = MemoryStore()
                exhausted.tip, exhausted.state = store.read()
                exhausted.state["tasks"]["1"]["historyBaseline"] = {"remaining":{"governor":0}}
                adjudicate_one(cfg,exhausted,authority,model)
                tip = exhausted.tip
                adjudicate_one(cfg,exhausted,authority,model)
                model.assert_not_called()
                self.assertEqual(exhausted.tip,tip)
                # A referral to the owner never waits on a person: the corrected plan is permitted and no Alert is queued.
                referred=exhausted.state["tasks"]["1"]
                self.assertEqual(referred["reviewRouteReason"],"The Governor referred this review to the owner "
                                 "(governor-stage-exhausted). The corrected candidate is reviewed within the stage's turn budget.")
                self.assertEqual((referred["reviewRoute"],referred["adjudicatedCandidate"],referred["reviewPermit"]),
                                 ("review-corrected-candidate",referred["candidatePlan"],
                                  dict(candidate=referred["candidatePlan"],receipt=referred["reviewStop"]["receipt"])))
                self.assertFalse(exhausted.state.get("questions"))
                adjudicate_one(cfg,store,authority,model)
                adjudicate_one(cfg,store,authority,model)
                model.assert_called_once()
                task = store.state["tasks"]["1"]
                self.assertEqual(task["reviewPermit"]["candidate"],task["candidatePlan"])
                operation=f"review/plan/{task['reviewStop']['receipt']}/{task['candidatePlan']}"
                entry=dict(source="owner decision",instruction="Verify the named criterion with the updated fixture.",
                           scope=dict(issue=1,action=operation),supersedes=None)
                record_direction(cfg,store,entry)
                self.assertNotIn("reviewPermit",store.state["tasks"]["1"])
                self.assertEqual(len(store.state["stages"]["1/plan"]),2)
                adjudicate_one(cfg,store,authority,model)
                self.assertIn(entry["instruction"],model.call_args.args[0]["evidence"])
                self.assertEqual(model.call_count,2)
                adjudicate_one(cfg,store,authority,model)
                self.assertEqual(model.call_count,2)
                task=store.state["tasks"]["1"]
                reviewed = admitted_stage(store.state,1,"plan","corrected",1,require_plan=True)
                self.assertEqual(reviewed["ordinal"],3)
                self.assertNotIn("reviewPermit",task)
        with self.subTest('inherited findings need a changed premise and follow their leaf'):
            with self.subTest('named premise must change before an inherited finding can receive one '):
                from kit.runtime.reviews import stopped_review_case,verify_plan_resolutions
                with tempfile.TemporaryDirectory() as tmp:
                    root=Path(tmp)
                    store=MemoryStore()
                    state=store.state
                    state["owner"]=dict(machine="m",terminal="t1")
                    criteria=["Run the suite.","Observe the lock."]
                    begin_task(state,1945,criteria)
                    def plan(parts):
                        text="".join(f"## Criterion {i}\n{criterion}\n{work}\n" for i,(criterion,work) in enumerate(parts,1))
                        return save_plan(root/"head.plans",text+"## Scope\n- `probe`\n",[c for c,_ in parts])[0]
                    old=plan(list(zip(criteria,["Stop the suite.","Guess the result."])))
                    verdict=dict(kind="plan-findings",findings=[
                                dict(kind="criterion-gap",criterion=c,expected="measured",observed=o)
                                for c,o in zip(criteria,["unrelated runner result","lock never observed"])])
                    data=json.dumps(verdict).encode()
                    (root/"finding").write_bytes(data)
                    receipt="a"*64
                    digest=hashlib.sha256(data).hexdigest()
                    state["actions"][receipt]=dict(id=receipt,issue=1945,stage="plan",plan=old,finding=digest,disposition="revision-required")
                    state["stages"]["1945/plan"]=[receipt]
                    state["splitReviewStops"]={"42":dict(sourceIssue=1945,receipt=receipt,stage="plan",finding=digest,
                                                         references=[receipt+"/2"])}
                    begin_task(state,42,criteria[1:])
                    task=state["tasks"]["42"]
                    cfg=dict(project="r",witness=str(root/"head"))
                    def packet(work):
                        task["candidatePlan"]=plan([(criteria[1],work)])
                        return stopped_review_case(cfg,state,42,lambda _:root/"finding",None)
                    same=packet("Guess the result.")
                    self.assertEqual(same["options"],["return-for-correction"])
                    self.assertNotIn("unrelated runner result",same["evidence"])
                    with self.assertRaises(Refused):
                        admitted_stage(state,42,"plan","new terminal",1)
                    changed=packet("Read the checkpoint while the probe holds the lock.")
                    facts=json.loads(changed["evidence"])
                    self.assertEqual(facts["sequence"][0]["references"],[receipt+"/2"])
                    self.assertEqual([r["reference"] for r in facts["sourceHistory"]],[receipt+"/2"])
                    self.assertEqual(facts["priorWork"],{criteria[1]:"Guess the result."})
                    ruling=dict(route="implement",choice="review-corrected-candidate",action=changed["action"],criterion=criteria[1])
                    apply_review_ruling(store,"m",1,changed,ruling)
                    action=admitted_stage(store.state,42,"plan","governed candidate",1)
                    self.assertEqual(action["inheritedPlanReferences"],[receipt+"/2"])
                    approved=dict(plan=action["plan"],resolutions=[dict(reference=receipt+"/2",evidence="Observed the held lock.")])
                    verify_plan_resolutions(action,approved,lambda _:verdict)
                    with self.assertRaises(Refused):
                        verify_plan_resolutions(action,dict(approved,resolutions=[]),lambda _:verdict)
            with self.subTest('earlier unresolved finding follows its leaf when last rejection names '):
                store=MemoryStore()
                owner=dict(machine="host",terminal="t1")
                store.state.update(owner=owner,tasks={})
                criteria=["Run the admitted stream.","Select the project source.","Write the inventory."]
                first,last="a"*64,"b"*64
                for receipt,criterion in ((first,criteria[0]),(last,criteria[1])):
                    store.state["actions"][receipt]=dict(issue=2794,finding=receipt,stage="plan",criterion=criterion)
                store.state["stages"]["2794/plan"]=[first,last]
                store.state["tasks"]["2794"]=dict(stage="adjudicate-review-scope",criteria=criteria,scope_evidence="proof",active=None,
                                                 scopeReview=dict(receipt=last,stage="plan",acceptedBy=owner))
                for child,criterion in enumerate(criteria,81):
                    begin_task(store.state,child,[criterion])
                    store.state["tasks"][str(child)].update(scope_evidence="registered",candidatePlan="c"*64,
                                                            historyBaseline=dict(remaining={"plan":5},lastRejected=[]))
                def finding(cfg,action):
                    return dict(kind="criterion-gap",criterion=action["criterion"],expected="verified",observed="missing")
                route_split(dict(machine="host"),store,dict(slug="r",root="fixture"),owner,1,last,[81,82,83],
                            size=lambda *_:dict(iteration="MVP1",requirement=7,tasks=[2794,81,82,83],otherIteration=[]),
                            dependencies=lambda b,n:dict(repository=b["slug"],issue=n,relationships=[]),
                            verify=lambda *_:None,ready=lambda *_:True,read_finding=finding)
                _,state=store.read()
                for child,receipt in ((81,first),(82,last)):
                    self.assertEqual(state["tasks"][str(child)]["reviewStop"]["references"],[receipt+"/1"])
                    with self.assertRaises(ReviewStopped):
                        admitted_stage(state,child,"plan","renamed-worker",1,require_plan=True)
                self.assertEqual(admitted_stage(state,83,"plan","independent",1,require_plan=True)["stage"],"plan")


    def test_private_review_evidence_must_match_criterion_or_exact_extra_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            box = root/"outbox"
            box.mkdir()
            def retain(kind, *,plan="Remove the unused dependency.", observed="b", **subject):
                data = json.dumps(dict(kind=kind, expected="a", observed=observed, **subject)).encode()
                digest = hashlib.sha256(data).hexdigest()
                (box/(digest+".finding")).write_bytes(data)
                retain_finding(root,digest,["AC1"],plan)
                return json.loads((root/("finding-"+digest)).read_bytes())
            self.assertEqual(retain("criterion-gap",criterion="AC1")["criterion"],"AC1")
            self.assertEqual(retain("extra-step",step="Remove the unused dependency.")["kind"],"extra-step")
            with self.assertRaises(Refused):
                retain("criterion-gap",criterion="Unrelated improvement")
            with self.assertRaises(Refused):
                retain("extra-step",step="Invent another step")
            with self.assertRaises(Refused):
                retain("criterion-gap",criterion="AC1",observed="a")
            quote="## Criterion 1\n> AC1\nFix the failure. Add a new dashboard.\n## Scope\n- `test.py`"
            self.assertEqual(retain("extra-step",step="Add a new dashboard.",plan=quote)["kind"],"extra-step")
            self.assertEqual(retain("extra-step",step="test.py",plan=quote)["kind"],"extra-step")
            for invalid in ("AC1","Criterion 1","a new dash","a new dashboard"):
                with self.subTest(step=invalid),self.assertRaises(Refused):
                    retain("extra-step",step=invalid,plan=quote)
    def setUp(self):
        self.c = Correction("AC1", "a" * 40, "f" * 64, "accepted", "refused")
        self.kw = {
            "active_head": self.c.head,
            "allowed_criteria": {"AC1"},
            "authorized_ids": {self.c.identity()},
            "resolved_ids": set(),
        }

    def test_one_named_correction_and_no_reopen(self):
        self.assertEqual(correction_action(self.c, **self.kw), self.c.identity())
        self.kw["resolved_ids"].add(self.c.identity())
        with self.assertRaises(Refused):
            correction_action(self.c, **self.kw)

    def test_invalid_evidence_or_criterion(self):
        for change in (
            {"head": "b" * 40},
            {"criterion": "opportunity"},
            {"evidence": "data"},
            {"observed": "accepted"},
        ):
            with self.assertRaises(Refused):
                correction_action(dataclasses.replace(self.c, **change), **self.kw)
