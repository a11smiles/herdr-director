from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.planning_filing import (FilingScopeChanged, atomic_item, batch_scope, file_missing_tasks,
                                         verify_current_task, verify_tasks)
from kit.runtime.plans import save_bytes
from test_planning_filing import PlanningFilingTests as Base


def issue(title, outcome=None, criterion=None):
    return dict(title=title, body=f"### Outcome\n{outcome or title}.\n\n### Acceptance criteria\n- [ ] 1. {criterion or title}.")


class PlanningFilingEdgeTests(unittest.TestCase):
    setUp = Base.setUp
    run_batch = Base.run_batch

    def test_a_proposed_issue_has_exactly_one_independent_unchecked_outcome(self):
        self.assertEqual(atomic_item(issue("Return a value")), "Return a value.")
        refusals = [
            ("title and complete native body", None),
            ("title and complete native body", dict(title="x", body=" ")),
            ("one independent outcome", issue("Return a value and a log")),
            ("one independent outcome", issue("Return a value", outcome="Return it and log it")),
            ("one independent outcome", issue("Return a value", criterion="Log then return and record")),
            ("one independent outcome", dict(title="two\nlines", body=issue("x")["body"])),
            ("one independent outcome", dict(title="x" * 257, body=issue("x")["body"])),
            ("one independent outcome", dict(title="x", body="### Acceptance criteria\n- [x] 1. Done.")),
            ("one independent outcome", dict(title="x", body="### Outcome\nReturn.\n\n### Acceptance criteria\n- [ ] 1. A.\n- [ ] 2. B.")),
        ]
        for message, item in refusals:
            with self.subTest(item=str(item)[:70]), self.assertRaisesRegex(Refused, message):
                atomic_item(item)

    def test_refusals_state_the_accepted_shape_and_name_what_is_wrong(self):
        with self.assertRaises(Refused) as caught:
            atomic_item(issue("Safety and Contact pages"))
        said = str(caught.exception)
        for part in ('the title contains the word "and"', "Accepted shape: title", "- [ ] 1. Given the built Pricing page"):
            self.assertIn(part, said)
        first = self.report["newTasks"][0]
        with self.assertRaises(Refused) as caught:
            verify_tasks(self.ctx, dict(self.report, newTasks=[first, dict(self.report["newTasks"][2], covers=first["covers"])]))
        self.assertIn('coverage still unowned is criterion 1 verification, criterion 2 implementation', str(caught.exception))
        self.assertIn('"covers":[{"criterion":5,"role":"implementation"}]', str(caught.exception))

    def test_new_task_proposals_must_fill_each_missing_coverage_slot_exactly_once(self):
        report, ctx = self.report, self.ctx
        self.assertEqual(len(verify_tasks(ctx, report)), 3)
        self.assertEqual(verify_tasks(ctx, dict(report, newTasks=[])), [])
        first = report["newTasks"][0]
        def changed(*tasks, context=None, **extra):
            return (context or ctx), dict(report, newTasks=list(tasks), **extra)
        refusals = [
            ("must be an array", (ctx, dict(report, newTasks="x"))),
            ("registered labels and milestone", (dict(ctx, filing=dict(labels=[], milestone="M")), report)),
            ("explicit missing coverage", changed(dict(first, covers=[]))),
            ("explicit missing coverage", changed(dict(first, extra=1))),
            ("invalid coverage", changed(dict(first, covers=["x"]))),
            ("invalid coverage", changed(dict(first, covers=[dict(criterion="1", role="implementation")]))),
            ("invalid coverage", changed(dict(first, covers=[dict(criterion=1, role="design")]))),
            ("exactly once", changed(dict(first, covers=[dict(criterion=9, role="implementation")]))),
            ("exactly once", changed(first, dict(report["newTasks"][2], covers=first["covers"]))),
            ("reuse the existing Task", (dict(ctx, tasks=[dict(number=7, criteria=["return a value."])]), dict(report, newTasks=[first]))),
        ]
        for message, (context, assessment) in refusals:
            with self.subTest(message=message, assessment=str(assessment["newTasks"])[:60]), self.assertRaisesRegex(Refused, message):
                verify_tasks(context, assessment)

    def test_batch_scope_pins_the_signed_scope_and_measured_iteration_capacity(self):
        original = deepcopy(self.ctx)
        original["tasks"] = [dict(number=7, criteria=["Existing."])]
        original["size"] = dict(iteration="i", otherIteration=[])
        fresh = lambda **change: dict(deepcopy(original), **change)
        self.assertIsNone(batch_scope(original, fresh(), [], 3))
        scope = {"repository": FilingScopeChanged, "feature": FilingScopeChanged}
        for key in scope:
            with self.subTest(key=key), self.assertRaisesRegex(FilingScopeChanged, "owner decisions changed"):
                batch_scope(original, fresh(**{key: "elsewhere"}), [], 3)
        new = [dict(number=7, criteria=["Existing."]), dict(number=8, criteria=["New."])]
        with self.assertRaisesRegex(FilingScopeChanged, "outside the signed batch"):
            batch_scope(original, fresh(tasks=new), [], 3)
        self.assertIsNone(batch_scope(original, fresh(tasks=new), [8], 2))
        sized = lambda **size: fresh(size=dict(original["size"], **size))
        capacity = dict(availableSlots=3, additionalTasks=[1, 2], durationDays=1)
        for label, observed, repair in [
                ("no iteration", sized(iteration=None), None), ("moved iteration", sized(iteration="j"), None),
                ("other iteration", sized(otherIteration=[9]), None), ("placement decision", sized(placementDecision="x"), None),
                ("too many Tasks", fresh(), None), ("cycle", fresh(workload=dict(cycle=["a"])), None),
                ("slots", fresh(capacity=dict(capacity, availableSlots=1)), None),
                ("duration", fresh(capacity=capacity, workload=dict(longestKnownMinutes=1441)), None)]:
            with self.subTest(label), self.assertRaisesRegex(Refused, "family or iteration capacity"):
                batch_scope(original, observed, [], 10 if label == "too many Tasks" else 3, repair)
        self.assertIsNone(batch_scope(original, sized(otherIteration=[9]), [], 3, 9))
        self.assertIsNone(batch_scope(original, fresh(capacity=capacity), [], 1))

    def test_current_iteration_task_is_refused_when_its_review_is_unsettled_or_for_another_parent(self):
        proposed = self.report["newTasks"][1]
        criteria = self.ctx["requirement"]["criteria"]
        action = self.store.state["actions"]["proof"]
        for change in (dict(status="reserved"), dict(disposition="rejected"), dict(issue=9)):
            with self.subTest(change=change):
                self.store.state["actions"]["proof"] = dict(action, **change)
                with self.assertRaisesRegex(Refused, "direct parent criterion"):
                    verify_current_task(self.cfg, self.store.state, "r", 2, proposed, criteria)
        self.store.state["actions"]["proof"] = action
        self.store.state["stages"]["2/requirement-review"] = []
        with self.assertRaisesRegex(Refused, "direct parent criterion"):
            verify_current_task(self.cfg, self.store.state, "r", 2, proposed, criteria)

    def test_filing_stops_when_the_assessment_is_stale_unresolved_or_its_writes_cannot_be_read_back(self):
        def reset(): Base.setUp(self)
        with self.subTest("a later review supersedes the signed assessment"):
            self.store.state["stages"]["2/requirement-review"] = ["proof", "later"]
            with self.assertRaisesRegex(Refused, "current signed Requirement assessment"):
                self.run_batch()
        with self.subTest("an assessment without Task proposals files nothing"):
            reset()
            archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
            quiet = dict(self.report, newTasks=[])
            self.store.state["actions"]["proof"]["assessment"] = save_bytes(archive, canonical(quiet))
            self.assertEqual(self.run_batch(), [])
            self.assertEqual(self.calls, [])
        with self.subTest("a journaled Task that native readback no longer finds"):
            reset()
            self.store.state["plannedTaskBatches"] = {"2": dict(receipt="proof", status="pending", numbers=[10], writing=None)}
            with self.assertRaisesRegex(Refused, "native readback"):
                self.run_batch()
        with self.subTest("journal appends that keep conflicting"):
            reset()
            with patch.object(self.store, "append", side_effect=Conflict()), self.assertRaisesRegex(Conflict, "reconciliation"):
                self.run_batch()
        with self.subTest("an analyst gap that leaves scope outside the proposed Tasks"):
            reset()
            archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
            partial = dict(self.report, gaps=[dict(issue=2, reason="The owner must decide the origin format.")])
            self.store.state["actions"]["proof"]["assessment"] = save_bytes(archive, canonical(partial))
            with self.assertRaisesRegex(Refused, "unresolved scope"):
                self.run_batch()
            self.assertEqual(self.created, {})
        with self.subTest("existing Tasks are reused and a write that cannot be read back is refused"):
            reset()
            for index, proposal in enumerate(self.report["newTasks"][:2]):
                self.created[proposal["body"]] = 10 + index
                self.live["tasks"].append(dict(number=10 + index, criteria=[atomic_item(proposal)]))
            def lost_write(*args, **kwargs):
                if not kwargs.get("check_only"):
                    return 99
            with self.assertRaisesRegex(Refused, "no matching native criterion"):
                file_missing_tasks(self.cfg, self.store, self.binding, 2, "proof", lambda: True,
                                   observe=lambda *_: self.live, find=lambda b, n, body: self.created.get(body),
                                   checkout=lambda b: nullcontext(b), write=lost_write,
                                   ownership=lambda *_: None)
        with self.subTest("a signed batch whose Tasks never become visible natively"):
            reset()
            archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
            single = dict(self.report, newTasks=self.report["newTasks"][:1])
            self.store.state["actions"]["proof"]["assessment"] = save_bytes(archive, canonical(single))
            with self.assertRaisesRegex(Refused, "missing native Task after filing"):
                file_missing_tasks(self.cfg, self.store, self.binding, 2, "proof", lambda: True,
                                   observe=lambda *_: self.live, find=lambda b, n, body: None,
                                   checkout=lambda b: nullcontext(b),
                                   write=lambda *args, **kwargs: None, ownership=lambda *_: None)
