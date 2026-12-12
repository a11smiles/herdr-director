from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from kit.runtime import feature_filing
from kit.runtime.debt_filing import criterion_of
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.feature_filing import FeatureScopeChanged, feature_ownership, file_feature_scope, native_placement
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_feature_filing import FeatureFilingTests as Base


class FeatureFilingEdgeTests(unittest.TestCase):
    setUp = Base.setUp
    reserve = Base.reserve

    def batch(self, write=None, child=None, observe=None, ownership=None, **extra):
        def default_write(source, receipt, spec, kind, parent, row, *, planning, check_only=False, recover=False):
            if check_only:
                return None
            self.calls.append((kind, parent, recover))
            if kind == "Requirement":
                proposal = dict(feature=parent, title=row["title"], body=row["body"], tasks=len(row["tasks"]),
                                labels=spec["labels"], milestone=spec["milestone"], iteration="future")
                return self.reserve(proposal)["number"]
            number = len(self.tasks) + 21
            self.tasks[row["body"]] = number
            return number
        return file_feature_scope(self.cfg, self.store, self.binding, "signed", lambda: True,
                                  observe=observe or (lambda *_: self.fresh), checkout=lambda *_: nullcontext(self.binding),
                                  write=write or default_write, child=child or (lambda b, n, body: self.tasks.get(body)),
                                  ownership=ownership or (lambda *_: None), **extra)

    def test_native_placement_runs_the_registered_writer_and_refuses_when_it_cannot_reproduce(self):
        spec = dict(title="T", body="Body", milestone="M", feature=1, tasks=2, labels=["a", "b"])
        for code, expected in [(0, "future"), (1, None)]:
            run = Mock(return_value=Mock(returncode=code, stdout='{"iteration":"future"}'))
            with self.subTest(code=code), patch.object(feature_filing, "review_checkout") as checkout, \
                    patch.object(feature_filing, "registered_program", return_value="/writer"), \
                    patch.object(feature_filing.subprocess, "run", run):
                checkout.return_value = nullcontext(dict(root="/checkout"))
                if expected:
                    self.assertEqual(native_placement(self.binding, spec), expected)
                    args = run.call_args.args[0]
                    self.assertEqual(args[:2], ["/writer", "--check-requirement-placement"])
                    self.assertEqual([args[i + 1] for i, v in enumerate(args) if v == "--label"], ["a", "b"])
                    self.assertEqual(run.call_args.kwargs["cwd"], Path("/checkout"))
                else:
                    with self.assertRaisesRegex(Refused, "reproduce Requirement placement"):
                        native_placement(self.binding, spec)

    def test_feature_ownership_refuses_scope_changes_and_maps_only_signed_new_requirements(self):
        proposal = dict(body=self.row["body"])
        packet = dict(self.packet, requirements=[dict(number=3, criteria=["Old."])])
        fresh = lambda **change: dict(deepcopy(packet), **change)
        self.assertEqual(feature_ownership(packet, [proposal], fresh()), {})
        owned = fresh(requirements=packet["requirements"] + [dict(number=9, criteria=["Record  the owner."])])
        self.assertEqual(feature_ownership(packet, [proposal], owned), {"Record the owner.": 9})
        cases = {
            "Feature changed": fresh(statements=[]),
            "existing native": fresh(requirements=[dict(number=3, criteria=["Edited."])]),
            "new native ownership": fresh(requirements=packet["requirements"] + [dict(number=9, criteria=["One.", "Two."])]),
            "differs from the signed Feature proposal": fresh(requirements=packet["requirements"] + [
                dict(number=9, criteria=["Record the owner."]), dict(number=10, criteria=["Record the owner."])]),
        }
        for message, observed in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(FeatureScopeChanged, message):
                feature_ownership(packet, [proposal], observed)

    def test_batch_refuses_stale_assessments_reconciles_the_journal_and_resumes_partial_writes(self):
        for label in ("a later assessment replaced the signed one", "an unapproved action", "an unsettled action"):
            self.setUp()
            action = self.store.state["actions"]["signed"]
            if label.startswith("a later"):
                self.store.state["stages"]["1/requirement-review"] = ["signed", "later"]
            else:
                action.update(disposition="rejected") if "unapproved" in label else action.update(status="reserved")
            with self.subTest(label), self.assertRaisesRegex(Refused, "current settled Feature assessment"):
                self.batch()
        with self.subTest("an assessment without new Requirements files nothing"):
            self.setUp()
            archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
            report = dict(feature=1, digest=self.packet["digest"], newRequirements=[],
                          mappings=[dict(number=1, text="Record the owner.", owners=[], missing="Undecided.")])
            self.store.state["actions"]["signed"]["assessment"] = save_bytes(archive, canonical(report))
            self.assertEqual(self.batch(), [])
            self.assertEqual(self.calls, [])
        with self.subTest("a journal that never settles refuses with a reconciliation conflict"):
            self.setUp()
            with patch.object(self.store, "append", side_effect=Conflict()), self.assertRaisesRegex(Conflict, "reconciliation"):
                self.batch()
        with self.subTest("a concurrent completion of the same receipt is adopted instead of overwritten"):
            self.setUp()
            real = self.store.append
            def racing(base, state):
                racing.calls += 1
                if racing.calls == 1:
                    other = deepcopy(self.store.state)
                    other["featureFilings"] = {"1": dict(receipt="signed", status="complete", position=None, numbers=[])}
                    real(base, other)
                    raise Conflict()
                return real(base, state)
            racing.calls = 0
            with patch.object(self.store, "append", racing):
                self.assertEqual(self.batch(), [])
                self.assertEqual(self.store.state["featureFilings"]["1"]["status"], "complete")
        with self.subTest("a Requirement create whose native receipt never appears under the Feature"):
            self.setUp()
            def lost(source, receipt, spec, kind, parent, row, *, planning, check_only=False, recover=False):
                return None if check_only else 99
            with self.assertRaisesRegex(Refused, "missing native Requirement receipt"):
                self.batch(write=lost)
        with self.subTest("a Task write whose native receipt does not match"):
            self.setUp()
            skewed = type("Skewed", (dict,), {"get": lambda d, key, default=None: 999 if dict.__contains__(d, key) else None})()
            self.tasks = skewed
            with self.assertRaisesRegex(Refused, "missing native Task receipt"):
                self.batch()
        with self.subTest("an interrupted Task write is recovered while an existing child is reused"):
            self.setUp()
            self.interrupt = False
            def flaky(source, receipt, spec, kind, parent, row, *, planning, check_only=False, recover=False):
                if check_only:
                    return None
                self.calls.append((kind, parent, recover))
                if kind == "Requirement":
                    proposal = dict(feature=parent, title=row["title"], body=row["body"], tasks=len(row["tasks"]),
                                    labels=spec["labels"], milestone=spec["milestone"], iteration="future")
                    return self.reserve(proposal)["number"]
                self.tasks[row["body"]] = 41
                if not self.interrupt:
                    self.interrupt = True
                    raise OSError("lost reply")
                return 41
            with self.assertRaises(OSError):
                self.batch(write=flaky)
            self.assertEqual(self.batch(write=flaky), [dict(requirement=20, tasks=[41, 41], reused=False)])
            self.assertEqual([c for c in self.calls if c[0] == "Task"], [("Task", 20, False), ("Task", 20, True), ("Task", 20, False)])
        with self.subTest("existing native children are reused and a completed receipt is replayed unchanged"):
            self.setUp()
            for index, task in enumerate(self.row["tasks"]):
                self.tasks[task["body"].replace("#{{requirement}}", "#20")] = 50 + index
            expected = [dict(requirement=20, tasks=[50, 51], reused=False)]
            self.assertEqual(self.batch(), expected)
            self.assertEqual(self.batch(), expected)
            self.assertEqual([c for c in self.calls if c[0] == "Task"], [])

    def test_planned_requirement_refuses_unexpected_fields_and_proposals_not_in_the_signed_feature(self):
        proposal = dict(feature=1, title=self.row["title"], body=self.row["body"], tasks=2, labels=["tooling"],
                        milestone="M", iteration="future")
        with self.assertRaisesRegex(Refused, "unexpected native Requirement fields"):
            self.reserve(dict(proposal, extra="x"))
        with self.assertRaisesRegex(Refused, "outside the signed Feature proposal"):
            self.reserve(dict(proposal, title="Another outcome"))
        self.assertEqual(self.native, [])
