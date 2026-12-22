import unittest

from kit.runtime.backlog_structure import withdraw
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.workflow import authorize_draft, authorize_stage, begin_task, current, finish_stage, owed_draft_cause

CRITERIA = ["AC-1"]
FILES = ["a.tf"]


class ReregisteredTaskTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("project")
        self.state["epoch"] = 1

    def register(self, criteria=CRITERIA, files=FILES):
        begin_task(self.state, 31, criteria)
        task = self.state["tasks"]["31"]
        # What registration records right after begin_task (scope intake): the resources its body declares.
        task.update(declaredFiles=list(files), resourceAssessment="await-draft", resources=dict(files=list(files), sql=False, heavy=False))
        return task

    def cause(self):
        return owed_draft_cause(self.state, 31)

    def draft(self, epoch=1):
        return authorize_draft(self.state, 31, epoch)

    def review(self, stage="plan"):
        return authorize_stage(self.state, 31, stage, 1)

    def turns(self, stage):
        return list(self.state["stages"].get(f"31/{stage}", []))

    def plan_and_approve(self, plan):
        draft = self.draft()
        draft.update(status="settled", disposition="approved", plan=plan)
        task = self.state["tasks"]["31"]
        task.update(active=None, candidatePlan=plan, resourceAssessment=plan)
        review = self.review()
        review.update(status="settled", disposition="approved", plan=plan)
        task.update(active=None, approvedPlan=plan, stage="development")
        return draft, review

    def planned_then_returned(self, **register):
        self.register(**register)
        self.plan_and_approve("p1")
        withdraw(self.state, "31")

    def test_an_unchanged_task_registered_again_keeps_its_approved_plan_and_goes_on_to_development(self):
        self.planned_then_returned()
        before = (self.turns("refinement"), self.turns("plan"))
        self.register()
        task = current(self.state, 31)
        self.assertEqual((task["stage"], task["approvedPlan"], task["candidatePlan"]), ("development", "p1", "p1"))
        self.assertEqual(task["resourceAssessment"], "p1")
        self.assertIsNone(self.cause())
        self.assertEqual(self.review("development")["stage"], "development")
        self.assertEqual((self.turns("refinement"), self.turns("plan")), before)

    def test_a_task_whose_criteria_changed_is_owed_a_new_draft_and_a_new_plan_review(self):
        self.planned_then_returned()
        self.register(criteria=["AC-1 changed"])
        self.assertEqual(self.cause(), "reregistered/1")
        draft = self.draft()
        self.assertEqual(draft["cause"], "reregistered/1")
        draft.update(status="settled", disposition="approved", plan="p2")
        self.state["tasks"]["31"].update(active=None, candidatePlan="p2", resourceAssessment="p2")
        review = self.review()
        self.assertEqual((review["stage"], review["status"]), ("plan", "reserved"))
        self.assertEqual(len(self.turns("plan")), 2)

    def test_a_task_whose_declared_files_changed_is_owed_a_new_draft(self):
        self.planned_then_returned()
        self.register(files=["b.tf"])
        self.assertEqual(self.draft()["cause"], "reregistered/1")

    def test_a_task_whose_last_plan_review_asked_for_a_revision_is_owed_the_draft_that_corrects_it(self):
        self.register()
        draft = self.draft()
        draft.update(status="settled", disposition="approved", plan="p1")
        task = self.state["tasks"]["31"]
        task.update(active=None, candidatePlan="p1")
        review = self.review()
        review.update(status="settled", disposition="revision-required", plan="p1", finding="f")
        task["active"] = None
        withdraw(self.state, "31")
        self.register()
        self.assertEqual(self.draft()["cause"], "reregistered/1")

    def test_a_task_returned_twice_is_restored_each_time(self):
        self.planned_then_returned()
        self.register()
        self.assertEqual(current(self.state, 31)["stage"], "development")
        withdraw(self.state, "31")
        self.register()
        task = current(self.state, 31)
        self.assertEqual((task["stage"], task["approvedPlan"]), ("development", "p1"))
        self.assertEqual((len(self.turns("refinement")), len(self.turns("plan"))), (1, 1))

    def test_a_task_registered_for_the_first_time_is_owed_the_initial_draft(self):
        self.register()
        self.assertEqual(self.draft()["cause"], "initial")

    def test_a_task_registered_again_in_a_later_epoch_is_owed_a_new_draft_under_its_own_cause(self):
        self.planned_then_returned()
        self.state["epoch"] = 2
        self.register()
        self.assertEqual(self.cause(), "reregistered/1")
        self.assertEqual(self.draft(2)["cause"], "reregistered/1")

    def test_a_reregistered_task_that_takes_a_scope_decision_after_its_new_plan_is_owed_the_successor_draft(self):
        self.planned_then_returned()
        self.register(files=["b.tf"])
        task = current(self.state, 31)
        self.assertEqual(self.cause(), "reregistered/1")
        draft = self.draft()
        draft.update(status="settled", disposition="approved", plan="p2")
        task.update(active=None, candidatePlan="p2", resourceAssessment="p2")
        review = self.review()
        review.update(status="acknowledged", plan="p2")
        finish_stage(self.state, 31, review["id"], 1, "approved")
        task.update(approvedPlan="p2", stage="development")
        # What the broker records for a plan scope decision (broker.py: candidatePlan cleared, approvedPlan deleted).
        task.setdefault("scopeDecisions", {})["d1"] = dict(approved="p2")
        task.update(scopeDecision="d1", stage="plan", candidatePlan=None, active=None)
        del task["approvedPlan"]
        self.assertEqual(self.cause(), "successor/d1")
        self.assertEqual(self.draft()["cause"], "successor/d1")

    def test_a_task_whose_plan_was_returned_to_the_architect_is_owed_a_draft_when_registered_again(self):
        self.register()
        self.plan_and_approve("p1")
        task = self.state["tasks"]["31"]
        # What a release or an operation return leaves (operational.py, stop_rulings.py): the plan kept, the return pending.
        task.update(stage="plan", planReturn=dict(receipt="r1", kind="release"))
        withdraw(self.state, "31")
        self.register()
        task = current(self.state, 31)
        self.assertEqual((task["stage"], task.get("approvedPlan")), ("plan", None))
        self.assertEqual(self.cause(), "reregistered/1")
        self.assertEqual(self.draft()["cause"], "reregistered/1")


if __name__ == "__main__":
    unittest.main()
