import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.journal import WAIT_TRIES

from kit.runtime.authority import canonical
from kit.runtime.context import recovery_brief
from kit.runtime.jobs import collect_delivery_queue
from kit.runtime.plans import save_bytes, read_plan
from kit.runtime.delivery_review import review_cause
from kit.runtime.dispatch import BudgetExhausted
from kit.runtime.pull_review import ReviewChecksPending,ReviewEvidenceChanged,ReviewTargetChanged,review_inputs
from kit.runtime.journal import Conflict
from kit.runtime.scheduled_review import ScheduledReview,Refused,record_preparation
from test_effects import MemoryStore


class ScheduledReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        subprocess.run(["git","init","-q",root],check=True)
        (root/".process").mkdir()
        (root/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"))))
        self.db = MemoryStore()
        self.db.state.update(project="o/r",owner=dict(machine="host",terminal="t1"))
        self.enabled = True
        self.job = ScheduledReview(dict(machine="host",worktree=str(root),witness=str(root/"witness")),
                                   self.db,lambda:self.enabled)
        self.addCleanup(self.job.close)
        self.archive = root/"witness.review-evidence"
        history = dict(issue=19,pr=31,head="a"*40,last="b"*40,findings=["fixture finding"])
        self.row = dict(issue=19,pr=31,head=history["head"],last=history["last"],mode="re-review",
                        historyEvidence=save_bytes(self.archive,canonical(history)))
        self.slot = "o/r/completed-work-review/time"
        collect_delivery_queue(self.db,"host",1,"completed-work-review",self.slot,
                               lambda:dict(scanned=2,items=[self.row,dict(issue=21,pr=None,reason="no-open-pr")]))

    def test_resume_reuses_private_historical_and_current_evidence_without_a_new_turn(self):
        measure = Mock(return_value={"criteria":["fixture criterion"]})
        self.enabled = False
        self.job.advance(measure)
        measure.assert_not_called()
        self.enabled = True
        for _ in range(3):
            self.job.advance(measure)
        measure.assert_called_once()
        record = self.db.state["jobs"][self.slot]
        saved = record["preparations"]["19"]
        packet = json.loads(read_plan(self.archive,saved["evidence"]))
        self.assertEqual(packet["reviewHistory"]["findings"],["fixture finding"])
        self.assertNotIn("fixture finding",json.dumps(self.db.state))
        self.assertEqual((self.db.state["actions"],record["state"]),({},"reserved"))
        self.assertEqual(record["preparations"]["21"]["next"],"inspect-pr-link")
        self.db.state["owner"] = dict(machine="elsewhere")
        self.assertIsNone(self.job.advance(measure))

    def test_a_prepared_step_this_kit_does_not_know_is_prepared_again_and_stops_no_other_candidate(self):
        measure = Mock(return_value={"criteria":["fixture criterion"]})
        self.job.advance(measure)
        record = self.db.state["jobs"][self.slot]
        record["preparations"]["19"] = dict(next="a-step-of-another-release",pr=31,head="a"*40)
        self.job.advance(measure)                      # raised Refused on base and served nobody after it
        self.assertNotIn("19",self.db.state["jobs"][self.slot]["preparations"])
        self.job.advance(measure)
        self.assertEqual(self.db.state["jobs"][self.slot]["preparations"]["19"]["next"],"review-evidence")

    def test_missing_link_finishes_slot_and_resumes_from_fresh_closing_link(self):
        def collect(suffix,rows,left=0):
            slot = self.slot+suffix
            collect_delivery_queue(self.db,"host",1,"completed-work-review",slot,
                                   lambda:dict(scanned=len(rows),items=rows,left=left))
            return slot
        def missing():
            return recovery_brief(self.db.state)["missing_review_links"]
        self.db.state["jobs"][self.slot]["state"] = "complete"
        row = dict(issue=21,pr=None,reason="no-open-pr")
        slot = collect("1",[row])
        measure = Mock(return_value={"criteria":["fixture criterion"]})
        self.job.advance(measure)
        measure.assert_not_called()
        self.assertEqual(self.db.state["jobs"][slot]["state"],"complete")
        collect("2",[],left=1)
        self.assertEqual(missing(),[dict(issue=21,reason="no-open-pr",next="inspect-pr-link")])
        history = dict(issue=21,pr=32,head=self.row["head"],last=self.row["last"])
        fixed = dict(self.row,**history,historyEvidence=save_bytes(self.archive,canonical(history)))
        current = collect("4",[fixed])
        collect("3",[row])
        self.assertEqual(missing(),[])
        for _ in range(2):
            self.job.advance(measure)
        self.assertEqual(self.db.state["jobs"][current]["preparations"]["21"]["next"],"review-evidence")
        measure.assert_called_once()

    def test_pending_ci_records_the_check_and_preserves_all_review_turns(self):
        pending = ReviewChecksPending(["CodeQL / analyze"])
        measure = Mock(side_effect=[pending,pending,{"pull":{"checkRollup":"SUCCESS"}}])
        self.job.launch = Mock(return_value=True)
        self.job.advance(measure)
        saved = self.db.state["jobs"][self.slot]["preparations"]["19"]
        self.assertEqual(saved["next"],"await-ci")
        self.assertEqual(json.loads(read_plan(self.archive,saved["checks"])),pending.names)
        self.job.retry.clear()
        self.job.advance(measure)
        self.job.launch.assert_not_called()
        self.job.retry.clear()
        self.job.advance(measure)
        self.job.advance(measure)
        self.job.launch.assert_called_once()

    def test_record_preparation_checks_ownership_inventory_and_retries_a_busy_journal(self):
        inventory = self.db.state["jobs"][self.slot]["inventory"]
        receipt = dict(next="review-evidence",pr=31,head=self.row["head"],evidence="e"*64)
        record = lambda *a,**k:record_preparation(self.db,"host",1,self.slot,inventory,19,*a,**k)
        for label,args,change in (("other epoch",(receipt,),lambda:self.db.state.update(epoch=2)),
                                  ("other owner",(receipt,),lambda:self.db.state.update(owner=dict(machine="x"))),
                                  ("other inventory",(receipt,),lambda:self.db.state["jobs"][self.slot].update(inventory="new"))):
            with self.subTest(label):
                saved = copy.deepcopy(self.db.state)
                change()
                with self.assertRaises(Refused):
                    record(*args)
                self.db.state = saved
        real = self.db.append
        calls = []
        def flaky(base,state):
            calls.append(base)
            if len(calls)==1:
                raise Conflict()
            return real(base,state)
        self.db.append = flaky
        record(receipt)
        self.assertEqual(len(calls),2)
        self.assertEqual(self.db.state["jobs"][self.slot]["preparations"]["19"],receipt)
        self.db.append = Mock(side_effect=Conflict())
        with patch("kit.runtime.journal.time.sleep"), self.assertRaisesRegex(Conflict,"could not be recorded: the journal was busy"):
            record(None,previous=receipt)
        self.assertEqual(self.db.append.call_count,WAIT_TRIES)
        self.db.append = real
        record(dict(next="other"),previous="not the saved value")
        self.assertEqual(self.db.state["jobs"][self.slot]["preparations"]["19"],receipt)
        record(dict(next="review-limit",pr=31,head=self.row["head"],evidence="e"*64,last="l"),previous=receipt)
        self.assertEqual(self.db.state["deliveryReviewStops"]["19"]["next"],"reconcile-final-review")

    def test_prepare_rebuilds_missing_history_and_refuses_mismatched_evidence(self):
        measure = Mock(return_value={"pull":{}})
        binding = dict(slug="o/r")
        row = dict(self.row,historyEvidence="0"*64)
        fresh = dict(self.row)
        inventory = Mock(return_value=dict(items=[fresh]))
        self.assertEqual(self.job.prepare(binding,row,measure,inventory)["next"],"review-evidence")
        inventory.assert_called_once()
        bad = save_bytes(self.archive,canonical(dict(issue=19,pr=31,head="c"*40,last="b"*40)))
        with self.assertRaisesRegex(Refused,"another task or head"):
            self.job.prepare(binding,dict(self.row,historyEvidence=bad),measure,inventory)

    # prepare_row, launch_review, publish_verdict and continue_prepared are driven directly with the journal's rows.
    def ctx(self,issue=19,slot=None):
        slot = slot or self.slot
        _,state = self.db.read()
        job = state["jobs"][slot]
        row = next(r for r in job["candidates"] if r["issue"]==issue)
        return state,slot,job,row,job.get("preparations",{}).get(str(issue)),(slot,issue)

    def prepare_row(self,observe,issue=19,inventory=None,slot=None):
        return self.job.prepare_row(*self.ctx(issue,slot),observe,inventory or Mock())

    def prepared(self,slot=None):
        return self.db.state["jobs"][slot or self.slot]["preparations"].get("19")

    def prepared_review(self):
        self.assertTrue(self.prepare_row(Mock(return_value={"pull":{"checkRollup":"SUCCESS"}})))
        return review_cause(self.prepared())

    def test_prepare_row_refusals_and_failed_reads_leave_other_candidates_eligible(self):
        base = copy.deepcopy(self.db.state)
        measure = Mock(side_effect=Refused("evidence unavailable"))
        with self.assertRaisesRegex(Refused,"unavailable"):
            self.prepare_row(measure)
        self.assertGreater(self.job.retry[(self.slot,19)],0)
        self.assertNotIn("preparations",self.db.state["jobs"][self.slot])
        self.assertTrue(self.prepare_row(measure,issue=21))
        self.assertEqual(set(self.db.state["jobs"][self.slot]["preparations"]),{"21"})
        measure.assert_called_once()
        def transfer(*args):
            self.db.state.update(owner=dict(machine="next"),epoch=2)
            return {}
        for label,observe,change,pattern in (("handoff during measurement",transfer,lambda:None,"invalid owner epoch"),
                                             ("foreign project",Mock(),lambda:self.db.state.update(project="other/project"),"another project")):
            with self.subTest(label):
                self.db.state = copy.deepcopy(base)
                change()
                with self.assertRaisesRegex(Refused,pattern):
                    self.prepare_row(observe)
                self.assertNotIn("preparations",self.db.state["jobs"][self.slot])
        self.db.state = copy.deepcopy(base)
        self.job.retry[(self.slot,21)] = 1
        self.enabled = False
        self.assertTrue(self.prepare_row(Mock(),issue=21))
        self.assertNotIn("preparations",self.db.state["jobs"][self.slot])
        self.assertNotIn((self.slot,21),self.job.retry)

    def test_prepare_row_supersedes_moved_heads_and_reports_missing_links(self):
        measure = Mock(side_effect=ReviewTargetChanged("PR head changed"))
        self.assertTrue(self.prepare_row(measure))
        self.assertEqual(self.prepared(),dict(next="superseded",pr=31,head=self.row["head"]))
        measure.assert_called_once()
        self.assertEqual(self.db.state["actions"],{})
        self.db.state["jobs"][self.slot].pop("preparations")
        del self.db.state["jobs"][self.slot]["candidates"][0]["historyEvidence"]
        measure = Mock()
        self.assertTrue(self.prepare_row(measure,inventory=lambda *args:dict(items=[dict(issue=19,pr=31,head="c"*40)])))
        measure.assert_not_called()
        self.assertEqual(self.prepared()["next"],"superseded")
        self.assertTrue(self.prepare_row(measure,issue=21))
        self.assertEqual(self.db.state["jobs"][self.slot]["preparations"]["21"],dict(next="inspect-pr-link",reason="no-open-pr"))

    def test_prepare_row_records_pending_checks_once_and_proceeds_when_they_pass(self):
        pending = ReviewChecksPending(["CodeQL / analyze"])
        measure = Mock(side_effect=[pending,pending,{"pull":{"checkRollup":"SUCCESS"}}])
        real = self.db.append
        self.db.append = Mock(wraps=real)
        self.assertFalse(self.prepare_row(measure))
        saved = self.prepared()
        self.assertEqual((saved["next"],saved["count"]),("await-ci",1))
        self.assertEqual(json.loads(read_plan(self.archive,saved["checks"])),pending.names)
        self.assertGreater(self.job.retry[(self.slot,19)],0)
        self.assertFalse(self.prepare_row(measure))
        self.assertEqual(self.db.append.call_count,1)
        self.assertTrue(self.prepare_row(measure))
        self.assertEqual(self.prepared()["next"],"review-evidence")
        self.assertNotIn((self.slot,19),self.job.retry)

    def test_launch_review_records_the_matching_outcome_of_each_launch_result(self):
        self.prepared_review()
        base = copy.deepcopy(self.db.state)
        ids = ["0","1"]
        cases = (
            ("target moved",ReviewTargetChanged("moved"),None,lambda:self.assertEqual(self.prepared()["next"],"superseded")),
            ("evidence changed",ReviewEvidenceChanged("changed"),None,lambda:self.assertIsNone(self.prepared())),
            ("budget exhausted",BudgetExhausted("limit"),None,lambda:(self.assertEqual(self.prepared()["next"],"review-limit"),
                                                                       self.assertEqual(self.prepared()["last"],"1"))),
            ("unreadable",OSError("down"),OSError,None),
            ("a stored packet without a field",KeyError("pull"),KeyError,None),
            ("declined",False,None,None),
        )
        for label,outcome,raises,check in cases:
            with self.subTest(label):
                self.db.state = copy.deepcopy(base)
                self.db.state["stages"]["19/delivery-review"] = ids
                self.db.state["actions"].update({i:dict(id=i,status="settled",cause="previous/"+i) for i in ids})
                self.job.retry.clear()
                self.job.launch = Mock(side_effect=outcome) if isinstance(outcome,Exception) else Mock(return_value=outcome)
                state,slot,job,row,prepared,key = self.ctx()
                args = (state,slot,job,row,prepared,key,review_cause(prepared),ids)
                if raises:
                    with self.assertRaises(raises):
                        self.job.launch_review(*args)
                    self.assertIn(key,self.job.retry)
                else:
                    self.assertEqual(self.job.launch_review(*args),label!="declined")
                if check:
                    check()
                self.job.launch.assert_called_once_with(self.slot,row,prepared,review_cause(prepared))

    def test_launch_review_reuses_the_recorded_incident_for_a_later_hourly_slot(self):
        self.prepared_review()
        ids = [str(i) for i in range(5)]
        self.db.state["stages"]["19/delivery-review"] = ids
        self.db.state["actions"].update({i:dict(id=i,status="settled",cause="previous/"+i) for i in ids})
        self.job.launch = Mock(side_effect=BudgetExhausted("stage limit reached"))
        state,slot,job,row,prepared,key = self.ctx()
        self.assertTrue(self.job.launch_review(state,slot,job,row,prepared,key,review_cause(prepared),ids))
        first = self.db.state["deliveryReviewStops"].copy()
        self.assertEqual(first["19"]["last"],"4")
        second = self.slot+"-later"
        collect_delivery_queue(self.db,"host",1,"completed-work-review",second,lambda:dict(scanned=1,items=[self.row]))
        self.assertTrue(self.prepare_row(Mock(return_value={"pull":{"checkRollup":"SUCCESS"}}),slot=second))
        state,slot,job,row,prepared,key = self.ctx(slot=second)
        self.assertTrue(self.job.launch_review(state,slot,job,row,prepared,key,review_cause(prepared),ids))
        self.job.launch.assert_called_once()
        self.assertEqual(self.db.state["deliveryReviewStops"],first)
        self.assertEqual(self.db.state["jobs"][second]["preparations"]["19"]["next"],"review-limit")
        self.assertEqual(len(self.db.state["actions"]),5)

    def test_publish_verdict_records_the_matching_outcome_of_each_publish_result(self):
        self.prepared_review()
        base = copy.deepcopy(self.db.state)
        cases = (
            ("checks pending",ReviewChecksPending(["ci"]),None,True,lambda:self.assertEqual(self.prepared()["next"],"await-ci"),60),
            ("evidence changed",ReviewEvidenceChanged("changed"),None,True,lambda:self.assertIsNone(self.prepared()),None),
            ("target moved",ReviewTargetChanged("moved"),None,True,lambda:self.assertEqual(self.prepared()["next"],"superseded"),None),
            ("unreadable",RuntimeError("down"),RuntimeError,None,None,300),
            ("declined",False,None,False,None,300),
            ("published",True,None,True,None,None),
        )
        for label,outcome,raises,expected,check,delay in cases:
            with self.subTest(label):
                self.db.state = copy.deepcopy(base)
                self.job.retry.clear()
                self.job.publish = Mock(side_effect=outcome) if isinstance(outcome,Exception) else Mock(return_value=outcome)
                state,slot,job,row,prepared,key = self.ctx()
                admitted = dict(id="act",status="settled")
                if raises:
                    with self.assertRaises(raises):
                        self.job.publish_verdict(state,slot,job,row,prepared,key,admitted)
                else:
                    self.assertEqual(self.job.publish_verdict(state,slot,job,row,prepared,key,admitted),expected)
                if check:
                    check()
                self.job.publish.assert_called_once_with(self.slot,row,"act")
                self.assertEqual(key in self.job.retry,delay is not None)

    def test_continue_prepared_gives_a_changed_check_set_a_fresh_review_after_settlement(self):
        measure = Mock(return_value={"pull":{"checkRollup":"FAILURE","updatedAt":"first"}})
        self.assertTrue(self.prepare_row(measure))
        first = review_cause(self.prepared())
        self.db.state["stages"]["19/delivery-review"] = ["old"]
        self.db.state["actions"]["old"] = dict(cause=first,status="settled",id="old")
        self.job.launch = Mock(return_value=True)
        self.job.publish = Mock(side_effect=ReviewEvidenceChanged("checks changed"))
        state,slot,job,row,prepared,key = self.ctx()
        self.assertTrue(self.job.continue_prepared(state,slot,job,row,prepared,key))
        self.job.launch.assert_not_called()
        self.assertNotIn("19",self.db.state["jobs"][self.slot]["preparations"])
        measure.return_value = {"pull":{"checkRollup":"SUCCESS","updatedAt":"second"}}
        self.assertTrue(self.prepare_row(measure))
        second = review_cause(self.prepared())
        self.assertNotEqual(first,second)
        state,slot,job,row,prepared,key = self.ctx()
        self.assertTrue(self.job.continue_prepared(state,slot,job,row,prepared,key))
        self.job.launch.assert_called_once_with(self.slot,self.row,self.prepared(),second)
        self.assertEqual(review_inputs(measure.return_value),review_inputs({"pull":{"checkRollup":"SUCCESS","updatedAt":"third"}}))

    def test_continue_prepared_publishes_only_a_settled_review_without_a_verdict(self):
        cause = self.prepared_review()
        ids = ["act"]
        base = copy.deepcopy(self.db.state)
        for label,launch,status,verdict,next_step,published in (
                ("no launcher",False,"settled",False,None,False),
                ("not review evidence",True,"settled",False,"await-ci",False),
                ("review still running",True,"running",False,None,False),
                ("verdict already published",True,"settled",True,None,False),
                ("settled without a verdict",True,"settled",False,None,True)):
            with self.subTest(label):
                self.db.state = copy.deepcopy(base)
                self.db.state["stages"]["19/delivery-review"] = ids
                self.db.state["actions"]["act"] = dict(id="act",cause=cause,status=status)
                if verdict:
                    self.db.state["jobs"][self.slot]["verdicts"] = {"19":"posted"}
                if next_step:
                    self.db.state["jobs"][self.slot]["preparations"]["19"]["next"] = next_step
                self.job.launch = Mock(return_value=True) if launch else None
                self.job.publish = Mock(return_value=True)
                state,slot,job,row,prepared,key = self.ctx()
                self.assertEqual(self.job.continue_prepared(state,slot,job,row,prepared,key),published)
                self.assertEqual(self.job.publish.called,published)
                if launch:
                    self.job.launch.assert_not_called()
