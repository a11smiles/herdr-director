"""Task readiness holds, delivery transfers and the Requirement assessment recovery branches."""
from contextlib import nullcontext
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import analyst
from kit.runtime.admission import LaunchHeld
from kit.runtime.authority import canonical
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class TaskReviewHoldTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m"))
        self.cfg = dict(machine="m")
        self.binding = dict(slug="o/r", root=".", project=dict(tracker=dict(requirementCoverage=True)))

    def require(self, ready=None, review=None, observe=None, keep=False):
        ready = ready or Mock(return_value=dict(ready=True, size=dict(requirement=2), gaps=[]))
        if not keep:
            analyst.MEASURED.clear()
        return analyst.require_task_review(self.cfg, self.store, self.binding, 7, lambda: True, None, ready=ready, review=review,
                                           observe=observe or Mock(return_value=dict(tasks=[])))

    def held(self, message, **kwargs):
        with self.assertRaisesRegex(LaunchHeld, message):
            self.require(**kwargs)

    def test_task_readiness_holds_name_the_next_action_and_cited_gaps(self):
        self.assertEqual(self.require(ready=Mock(return_value=dict(ready=True, size=None))),
                         dict(issue=7, ready=True, next="bug-task-ready"))
        self.held("restore-readiness-evidence \\(#7 cannot verify current readiness evidence: OSError at analyst\\.py:\\d+ in task_review\\)",
                  ready=Mock(side_effect=OSError("gone")))
        self.held("correct-task-readiness \\(#7 no criteria \\(first / second\\)\\)",
                  ready=Mock(return_value=dict(ready=False, gaps=[dict(issue=7, reason="no criteria", outcomes=["first", "second"])])))
        self.held("restore-readiness-evidence .*Refused|cannot verify current readiness evidence: needs repair",
                  review=Mock(side_effect=Refused("needs repair")))
        with self.assertRaises(CapacityFull):
            self.require(review=Mock(side_effect=CapacityFull("full")))
        self.held("under Requirement #2 requires resolve-requirement-review",
                  review=Mock(return_value=dict(requirement=2, ready=False, next="resolve-requirement-review")))
        self.store.state["aggregateDeliveries"] = {"7": dict(targets=[8, 9])}
        self.held("use-split-delivery-tasks", ready=self.fail)
        del self.store.state["aggregateDeliveries"]
        self.store.state["scopeReconciliations"] = {"k": dict(task=7, status="pending")}
        self.held("reconcile-task-scope")
        self.store.state["requirementSplits"] = {"2": dict(status="running", tasks=[7], receipt="r")}
        self.held("reconcile-sibling-hierarchy")

    def test_a_task_with_an_open_pull_request_is_never_held_by_its_requirement_review(self):
        self.store.state["tasks"] = {"7": dict(publication=dict(pr=456, head="h", merged=False))}
        result = analyst.require_task_review(self.cfg, self.store, self.binding, 7, lambda: True, None,
                                             ready=Mock(return_value=dict(ready=True, size=dict(requirement=2), gaps=[])),
                                             review=self.fail)
        self.assertEqual(result, dict(issue=7, ready=True, next="existing-pr-ready"))
        self.store.state["tasks"]["7"]["publication"]["merged"] = True
        self.held("under Requirement #2 requires resolve-requirement-review",
                  review=Mock(return_value=dict(requirement=2, ready=False, next="resolve-requirement-review")))

    def test_a_task_a_team_has_taken_up_is_never_held_by_its_requirements_review_or_correction(self):
        digest = hashlib.sha256(canonical(["Do it."])).hexdigest()
        verdict = dict(requirement=2, ready=False, next="correct-requirement", receipt="r1", taskCriteria={"7": digest},
                       findings=[], delivers={"7": [1]},
                       gaps=[dict(issue=7, criterion=1, reason="#342 has a native dependency on #7 with no source", conflict="dependency-conflict", affected=[7, 342])])
        # registered and nothing more: its criteria can still be corrected, so the review holds it
        self.store.state["tasks"] = {"7": dict(stage="plan", criteria=["Do it."])}
        self.held("requires", review=Mock(return_value=dict(verdict, gaps=[dict(issue=7, criterion=1, reason="Criterion 1 is vague.")])))
        # past its plan: nothing can correct it, so nothing holds it, and its registered scope is still checked
        self.store.state["tasks"] = {"7": dict(stage="qa", approvedPlan="p", criteria=["Do it."])}
        for next_ in analyst.REQUIREMENT_HOLDS:
            self.assertTrue(self.require(review=Mock(return_value=dict(verdict, next=next_)))["ready"], next_)
        self.store.state["tasks"]["7"]["criteria"] = ["Changed."]
        self.held("record-scope-decision", review=Mock(return_value=dict(verdict)))

    def test_a_taken_up_task_waiting_on_a_product_question_stays_held(self):
        digest = hashlib.sha256(canonical(["Do it."])).hexdigest()
        self.store.state["tasks"] = {"7": dict(stage="qa", approvedPlan="p", criteria=["Do it."])}
        # the review's own Question hold, and a contradiction that only the owner can rule on, are never released
        self.held("requires await-product-question", review=Mock(return_value=dict(
            requirement=2, ready=False, next="await-product-question", taskCriteria={"7": digest},
            gaps=[dict(issue=7, reason="open Question")])))
        contradiction = dict(issue=7, criterion=1, reason="Criterion 1 contradicts the prototype.", conflict="contradiction", affected=[7])
        self.held("requires correct-requirement", review=Mock(return_value=dict(
            requirement=2, ready=False, next="correct-requirement", receipt="r", taskCriteria={"7": digest}, findings=[],
            delivers={"7": [1]}, gaps=[contradiction])), )

    def test_ready_assessment_must_cover_the_task_and_match_its_registered_scope(self):
        digest = hashlib.sha256(canonical(["Do it."])).hexdigest()
        review = Mock(return_value=dict(ready=True, taskCriteria={"7": digest}))
        self.assertTrue(self.require(review=review)["ready"])
        review.return_value = dict(ready=True, taskCriteria={})
        self.assertTrue(self.require(review=review)["ready"])
        self.store.state["tasks"] = {"7": dict(criteria=["Changed."])}
        review.return_value = dict(ready=True, taskCriteria={"7": digest})
        self.held("record-scope-decision \\(#7 current written criteria differ", review=review)
        self.store.state["tasks"] = {"7": dict(criteria=["Do it."])}
        self.assertTrue(self.require(review=review)["ready"])
        def transfers(*_):
            self.store.state["aggregateDeliveries"] = {"7": dict(targets=[1])}
            return dict(ready=True, taskCriteria={"7": digest})
        self.held("use-split-delivery-tasks", review=transfers)

    def test_a_started_task_is_measured_again_when_its_requirements_review_is_out_and_lists_none(self):
        # live shapes #794/#826 under #134 and #769 under #131: a review sent for a state written since returns no coverage
        digest = hashlib.sha256(canonical(["Do it."])).hexdigest()
        self.store.state["tasks"] = {"7": dict(stage="development", approvedPlan="p", criteria=["Do it."])}
        out = Mock(return_value=dict(requirement=2, ready=False, next="await-requirement-review", receipt="r1"))
        fresh = Mock(return_value=dict(tasks=[dict(number=7, criteria=["Do it."])]))
        self.assertTrue(self.require(review=out, observe=fresh)["ready"])
        fresh.assert_called_once_with(self.binding, 2)
        # the fresh measurement still reads the Task's written criteria against its registered scope
        self.store.state["tasks"]["7"]["criteria"] = ["Changed."]
        self.held("record-scope-decision", review=out, observe=fresh)

    def test_a_task_the_fresh_measurement_does_not_list_proceeds_by_its_native_parent_and_is_measured_once(self):
        self.store.state["tasks"] = {"7": dict(stage="development", approvedPlan="p", criteria=["Do it."])}
        out = Mock(return_value=dict(requirement=2, ready=False, next="await-requirement-review", receipt="r1"))
        nothing = Mock(return_value=dict(tasks=[]))
        with patch("sys.stderr") as err:
            result = self.require(review=out, observe=nothing)
            self.require(review=out, observe=nothing, keep=True)
        self.assertTrue(result["ready"])
        nothing.assert_called_once()
        self.assertIn("process defect in the coverage measurer", "".join(call.args[0] for call in err.write.call_args_list))

    def test_a_measurement_the_process_cannot_make_is_a_named_wait_not_a_refusal(self):
        self.store.state["tasks"] = {"7": dict(stage="development", approvedPlan="p", criteria=["Do it."])}
        out = Mock(return_value=dict(requirement=2, ready=False, next="await-requirement-review", receipt="r1"))
        self.held("restore-readiness-evidence .*inventory changed", review=out,
                  observe=Mock(side_effect=Refused("Requirement #2 Task inventory changed during measurement")))

    def test_a_task_held_on_a_question_has_one_question_for_each_conflict_its_hold_cites(self):
        conflict = dict(issue=2, criterion=2, reason="Criterion 2 requires timed sets, but the prototype has none.", conflict="contradiction", affected=[2])
        again = dict(conflict, criterion=6)
        plain = dict(issue=2, criterion=5, reason="No Task criterion owns criterion 5.")
        verdict = dict(requirement=2, ready=False, next="correct-requirement", receipt="r1", gaps=[conflict, again, plain], findings=[],
                       delivers={"7": [2, 5, 6]}, taskCriteria={"7": "x"})
        asked = []

        def raised(cfg, store, binding, enabled, requirement, issue, found):
            asked.append((requirement, issue, found["gaps"]))
            return [(gap, 456) for gap in found["gaps"]]
        held = r"requires await-product-question .*timed sets, but the prototype has none\. \(Question #456\), #2 .*timed sets.*\(Question #456\)"
        ready = Mock(return_value=dict(ready=True, size=dict(requirement=2), gaps=[]))
        with self.assertRaisesRegex(LaunchHeld, held):
            analyst.require_task_review(self.cfg, self.store, self.binding, 7, lambda: True, None, ready=ready,
                                        review=Mock(return_value=dict(verdict)), correct=Mock(return_value="await-product-question"),
                                        conflict=raised)
        self.assertEqual(asked, [(2, 7, [conflict])])
        # the analyst corrects, and the Task waits for that; the undecided contradiction is still asked in this first pass
        with self.assertRaisesRegex(LaunchHeld, "requires await-requirement-review"):
            analyst.require_task_review(self.cfg, self.store, self.binding, 7, lambda: True, None, ready=ready,
                                        review=Mock(return_value=dict(verdict)), correct=Mock(return_value="await-requirement-review"),
                                        conflict=raised)
        self.assertEqual(len(asked), 2)
        self.assertEqual(asked[0], asked[1])


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m"))
        self.store.state["stages"]["5/requirement-review"] = ["assessment"]
        self.binding = dict(slug="o/r")

    def record(self, transfers, review="assessment"):
        analyst.record_transfers(dict(machine="m"), self.store, self.binding, lambda: True, 5, dict(id=review), transfers)

    def test_each_transfer_is_recorded_once_and_conflicting_or_unsafe_transfers_are_refused(self):
        with self.assertRaisesRegex(Refused, "changed before delivery transfer"):
            self.record({1: [2, 3]}, review="superseded")
        self.store.state["tasks"] = {"1": dict(active=True)}
        with self.assertRaisesRegex(Refused, "still has an active assignment"):
            self.record({1: [2, 3]})
        self.store.state["tasks"] = {}
        with self.assertRaisesRegex(Refused, "independently dispatchable delivery owners"):
            self.record({1: [2], 2: [3]})
        self.record({1: [2, 3]})
        self.assertEqual(self.store.state["aggregateDeliveries"]["1"], dict(targets=[2, 3], requirement=5, assessment="assessment"))
        with self.assertRaisesRegex(Refused, "already transferred delivery to different Tasks"):
            self.record({1: [4]})
        tip = self.store.tip
        self.record({1: [2, 3]})
        self.assertEqual(self.store.tip, tip)
        append = self.store.append
        calls = []
        def busy(base, state):
            calls.append(base)
            if len(calls) == 1:
                raise Conflict()
            return append(base, state)
        with patch.object(self.store, "append", side_effect=busy):
            self.record({9: [10, 11]})
        self.assertEqual(len(calls), 2)
        with patch.object(self.store, "append", side_effect=Conflict()), \
                self.assertRaisesRegex(Conflict, "changed during delivery transfer"):
            self.record({20: [21, 22]})


class AssessRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid",
                        "commit", "--allow-empty", "-qm", "fixture"], check=True)
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="t1"))
        self.cfg = dict(witness=str(self.root / "head"), project="r", machine="m",
                        targets={"requirement-review": dict(harness="codex", role="business-analyst", model="fixture-model")})
        self.binding = dict(slug="r", root=str(self.root))
        self.context = dict(repository="r", requirement=dict(number=2, criteria=["Return the result."]), feature=dict(number=1),
                            tasks=[dict(number=3, state="open", criteria=["Implement."], dependencies=[])], questions=[],
                            size=dict(ready=True, proposedCount=1, otherIteration=[]))
        self.archive = self.root / "head.requirement-evidence"

    def observe(self, *_):
        return dict(deepcopy(self.context), digest=hashlib.sha256(canonical(self.context)).hexdigest())

    def assess(self, **kwargs):
        return analyst.assess(self.cfg, self.store, self.binding, 2, lambda: True, lambda: (3, []), observe=self.observe,
                              checkout=lambda _: nullcontext(dict(root=str(self.root))), send=Mock(), **kwargs)

    def seed(self, **row):
        packet = save_bytes(self.archive, canonical(dict(context=self.observe(), head="h")))
        action = dict(dict(id="a1", status="settled", epoch=1, ordinal=1, cause="c", evidence=packet,
                           contextDigest=self.observe()["digest"]), **row)
        self.store.state["actions"]["a1"] = action
        self.store.state["stages"]["2/requirement-review"] = ["a1"]
        return action

    def test_an_undelivered_review_of_changed_scope_is_superseded_and_asked_to_refresh(self):
        self.seed(status="reserved", transport="not-sent", contextDigest="stale")
        self.context["tasks"][0]["criteria"] = ["Implement it otherwise."]      # written since that review was reserved
        result = self.assess()
        self.assertEqual((result["next"], result["receipt"]), ("refresh-requirement-review", "a1"))
        saved = self.store.state["actions"]["a1"]
        self.assertEqual((saved["status"], saved["disposition"]), ("settled", "superseded-before-delivery"))
        self.seed(status="reserved", transport="not-sent", contextDigest="stale")
        self.context["tasks"][0]["criteria"] = ["Implement it a third way."]
        self.store.state["epoch"] = 1
        original = self.store.read
        reads = []
        def departed():
            reads.append(1)
            result = original()
            if len(reads) == 1:
                self.store.state["owner"] = dict(machine="m", terminal="other")
            return result
        with patch.object(self.store, "read", side_effect=departed):
            self.assertEqual(self.assess()["next"], "await-requirement-review")

    def test_changed_source_evidence_requests_a_fresh_review_and_a_spent_budget_holds_nothing(self):
        report = dict(outcomes=[], criteria=[dict(existing=dict(implementation=[dict(path="a", blob="b", quote="q")], verification=[]))])
        action = self.seed(assessment=save_bytes(self.archive, canonical(report)), disposition="approved")
        from kit.runtime.requirement_review import SourceChanged
        with patch.object(analyst, "evaluate", side_effect=SourceChanged()), \
                patch.object(analyst, "deliver", return_value=dict(id="a2")) as deliver:
            result = self.assess()
        self.assertEqual((result["next"], result["receipt"]), ("await-requirement-review", "a2"))
        admit = deliver.call_args.kwargs["admit"]
        live = deepcopy(self.store.state)
        live["owner"] = dict(machine="other")
        with self.assertRaisesRegex(Refused, "lost its owning Director"):
            admit(live)
        live = deepcopy(self.store.state)
        live["stages"]["2/requirement-review"] = ["a1", "elsewhere"]
        live["actions"]["elsewhere"] = dict(cause="different")
        with self.assertRaisesRegex(Refused, "changed before dispatch"):
            admit(live)
        action.pop("assessment")
        self.context["tasks"][0]["criteria"] = ["Changed."]
        with patch.object(analyst, "deliver", side_effect=BudgetExhausted("spent")):
            self.assertEqual(self.assess()["next"], "ready")  # an exhausted review holds no Task
            del self.store.state["actions"]["a1"], self.store.state["stages"]["2/requirement-review"]
            with self.assertRaises(BudgetExhausted):
                self.assess()
