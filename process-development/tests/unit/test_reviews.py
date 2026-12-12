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
    def test_first_new_rejection_after_a_migrated_rejection_stops_review(self):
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

    def test_rejection_of_one_governed_attempt_binds_scope_adjudication_across_restart(self):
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
        self.assertEqual(len(restarted.state["stages"]["1/plan"]),3)
        from kit.runtime.reviews import accept_scope_review
        with self.assertRaises(Refused):
            accept_scope_review(restarted,{"machine":"m","terminal":"t2"},1,rec["id"])
        accepted=accept_scope_review(restarted,{"machine":"m","terminal":"t1"},1,rec["id"])
        rev=restarted.tip
        self.assertEqual(accept_scope_review(restarted,{"machine":"m","terminal":"t1"},1,rec["id"]),accepted)
        self.assertEqual(restarted.tip,rev)
        self.assertEqual((accepted["stage"],accepted["receipt"]),("plan",rec["id"]))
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
