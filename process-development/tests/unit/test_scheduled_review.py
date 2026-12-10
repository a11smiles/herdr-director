import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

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

    def test_failed_read_leaves_other_candidates_eligible(self):
        measure = Mock(side_effect=Refused("evidence unavailable"))
        with self.assertRaisesRegex(Refused,"unavailable"):
            self.job.advance(measure)
        self.job.advance(measure)
        self.assertEqual(set(self.db.state["jobs"][self.slot]["preparations"]),{"21"})
        measure.assert_called_once()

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

    def test_two_hourly_slots_record_one_incident_without_retrying_the_exhausted_stage(self):
        measure = Mock(return_value={"pull":{"checkRollup":"SUCCESS"}})
        ids = [str(i) for i in range(5)]
        self.db.state["stages"]["19/delivery-review"] = ids
        self.db.state["actions"].update({i:dict(id=i,status="settled",cause="previous/"+i) for i in ids})
        self.job.launch = Mock(side_effect=BudgetExhausted("stage limit reached"))
        self.job.advance(measure)
        self.job.advance(measure)
        first = self.db.state["deliveryReviewStops"].copy()
        second = self.slot+"-later"
        collect_delivery_queue(self.db,"host",1,"completed-work-review",second,lambda:dict(scanned=1,items=[self.row]))
        for _ in range(6):
            self.job.advance(measure)
        self.job.launch.assert_called_once()
        self.assertEqual(self.db.state["deliveryReviewStops"],first)
        self.assertEqual(first["19"]["last"],"4")
        self.assertEqual(self.db.state["jobs"][second]["state"],"complete")
        self.assertEqual(len(self.db.state["actions"]),5)

    def test_changed_checks_on_same_head_get_a_fresh_review_after_settlement(self):
        packet = {"pull":{"checkRollup":"FAILURE","updatedAt":"first"}}
        measure = Mock(return_value=packet)
        self.job.advance(measure)
        def prepared():
            return self.db.state["jobs"][self.slot]["preparations"]["19"]
        first = review_cause(prepared())
        self.db.state["stages"]["19/delivery-review"] = ["old"]
        self.db.state["actions"]["old"] = dict(cause=first,status="settled",id="old")
        self.job.launch = Mock(return_value=True)
        self.job.publish = Mock(side_effect=ReviewEvidenceChanged("checks changed"))
        self.job.advance(measure)
        self.assertNotIn("19",self.db.state["jobs"][self.slot]["preparations"])
        measure.return_value = {"pull":{"checkRollup":"SUCCESS","updatedAt":"second"}}
        self.job.advance(measure)
        self.job.advance(measure)
        second = review_cause(prepared())
        self.assertNotEqual(first,second)
        self.job.launch.assert_called_once_with(self.slot,self.row,prepared(),second)
        self.assertEqual(review_inputs(measure.return_value),review_inputs({"pull":{"checkRollup":"SUCCESS","updatedAt":"third"}}))

    def test_archived_candidate_is_superseded_when_its_live_pr_head_moves(self):
        measure = Mock(side_effect=ReviewTargetChanged("PR head changed"))
        self.job.advance(measure)
        self.job.advance(measure)
        record = self.db.state["jobs"][self.slot]["preparations"]["19"]
        self.assertEqual(record,dict(next="superseded",pr=31,head=self.row["head"]))
        measure.assert_called_once()
        self.assertEqual(self.db.state["actions"],{})

    def test_legacy_slot_rechecks_queue_before_measuring_a_superseded_head(self):
        row = self.db.state["jobs"][self.slot]["candidates"][0]
        del row["historyEvidence"]
        measure = Mock()
        self.job.advance(measure,inventory=lambda *args:dict(items=[dict(issue=19,pr=31,head="c"*40)]))
        measure.assert_not_called()
        self.assertEqual(self.db.state["jobs"][self.slot]["preparations"]["19"]["next"],"superseded")

    def test_handoff_during_measurement_cannot_publish_in_old_epoch(self):
        def transfer(*args):
            self.db.state.update(owner=dict(machine="next"),epoch=2)
            return {}
        with self.assertRaises(Refused):
            self.job.advance(transfer)
        self.assertNotIn("preparations",self.db.state["jobs"][self.slot])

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
        with self.assertRaisesRegex(Conflict,"journal busy"):
            record(None,previous=receipt)
        self.assertEqual(self.db.append.call_count,8)
        self.db.append = real
        record(dict(next="other"),previous="not the saved value")
        self.assertEqual(self.db.state["jobs"][self.slot]["preparations"]["19"],receipt)
        record(dict(next="review-limit",pr=31,head=self.row["head"],evidence="e"*64,last="l"),previous=receipt)
        self.assertEqual(self.db.state["deliveryReviewStops"]["19"]["next"],"reconcile-final-review")

    def test_prepare_rebuilds_missing_history_and_refuses_mismatched_or_foreign_projects(self):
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
        self.db.state["project"] = "other/project"
        with self.assertRaisesRegex(Refused,"another project"):
            self.job.advance(measure)
        self.db.state["project"] = "o/r"
        self.enabled = False
        self.assertIsNone(self.job.advance(measure))
        self.enabled = True
        self.db.state["owner"] = dict(machine="elsewhere")
        self.assertIsNone(self.job.advance(measure))

    def test_launch_and_publish_failures_record_the_matching_preparation_outcome(self):
        measure = Mock(return_value={"pull":{"checkRollup":"SUCCESS"}})
        self.job.advance(measure)
        self.job.advance(measure)
        prepared_state = copy.deepcopy(self.db.state)
        def prepared():
            return self.db.state["jobs"][self.slot]["preparations"].get("19")
        def admit(status="settled"):
            cause = review_cause(prepared())
            self.db.state["stages"]["19/delivery-review"] = ["act"]
            self.db.state["actions"]["act"] = dict(id="act",cause=cause,status=status)
        def launch_with(error):
            self.job.launch = Mock(side_effect=error)
        def publish_with(error):
            admit()
            self.job.publish = Mock(side_effect=error,return_value=False)
        cases = (
            ("launch target moved",lambda:launch_with(ReviewTargetChanged("moved")),None,lambda:self.assertEqual(prepared()["next"],"superseded")),
            ("launch evidence changed",lambda:launch_with(ReviewEvidenceChanged("changed")),None,lambda:self.assertIsNone(prepared())),
            ("launch unreadable",lambda:launch_with(OSError("down")),OSError,None),
            ("publish checks pending",lambda:publish_with(ReviewChecksPending(["ci"])),None,lambda:self.assertEqual(prepared()["next"],"await-ci")),
            ("publish evidence changed",lambda:publish_with(ReviewEvidenceChanged("changed")),None,lambda:self.assertIsNone(prepared())),
            ("publish target moved",lambda:publish_with(ReviewTargetChanged("moved")),None,lambda:self.assertEqual(prepared()["next"],"superseded")),
            ("publish unreadable",lambda:publish_with(RuntimeError("down")),RuntimeError,None),
            ("publish declined",lambda:publish_with(None),None,None),
        )
        for label,arrange,raises,check in cases:
            with self.subTest(label):
                self.db.state = copy.deepcopy(prepared_state)
                self.job.retry.clear()
                arrange()
                if raises:
                    with self.assertRaises(raises):
                        self.job.advance(measure)
                    self.assertIn((self.slot,19),self.job.retry)
                else:
                    self.job.advance(measure)
                if check:
                    check()
        self.db.state = copy.deepcopy(prepared_state)
        self.job.retry.clear()
        self.db.state["deliveryReviewStops"] = {"19":dict(evidence=prepared()["evidence"],last="z")}
        self.job.launch = Mock()
        self.assertTrue(self.job.advance(measure))
        self.job.launch.assert_not_called()
        self.assertEqual(prepared()["next"],"review-evidence")
