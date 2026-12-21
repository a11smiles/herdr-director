import contextlib
import hashlib
import io
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

from kit.runtime.authority import canonical
from kit.runtime.journal import Conflict
from kit.runtime.dispatch import Refused
from kit.runtime.migration_completion import advance_migrations, complete_existing
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

HEAD = "a" * 40


class MigrationAdvanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.witness = Path(directory.name) / "head"
        self.binding = dict(slug="r", branch="main", project=dict(tracker=dict(
            openStatuses=["In Progress"], completion=dict(status="Complete", finished=["Complete"]))))
        self.task = dict(issue=7, base="b" * 40, criteria=[dict(number=1, ticked=True, text="one")], criterionProblems=[],
                         qaRecords={"1": dict(evidence=HEAD + " verified")})
        self.pr = dict(head=HEAD, pr=8, state="OPEN", base="main", pendingChecks=[], unresolved=[],
                       reviewedHead=True, mergeable="MERGEABLE")
        self.pull = dict(self.pr, planGate=dict(approved=True, scope=True, conforms=True),
                         delivery=dict(self.pr, base="b" * 40, criteria=1, criterionProblems=[], missingQa=[],
                                       qaWithoutExactHead=[], qaSnapshot=hashlib.sha256(canonical(self.task)).hexdigest()))
        self.packet = dict(task=self.task, pull=self.pr, metadata=dict(current=True, valid=True,
                           evidence=dict(risk=dict(intermediate=dict(verdict="passed")))), qaGate=dict(required=True, passed=True),
                           exemptions=dict(required=False), trunk=dict(required=False), provenance=dict(exit=0))
        self.status = "In Progress"
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="director")
        self.archive = Path(self.witness).with_suffix(".scope-evidence")
        self.digest = save_bytes(self.archive, canonical(dict(inventory=dict(issue=7, pulls=[self.pull]))))
        self.store.state["migrationInventory"] = {"7": dict(pr=8, head=HEAD, verifyCompletion=True, evidence=self.digest)}

    def real_complete(self, inspect=None):
        def complete(binding, issue, pull, archive, fence):
            return complete_existing(binding, issue, pull, archive, fence, measure=lambda *_: self.packet,
                                     inspect=inspect or (lambda *_, **kw: self.pr), evidence=lambda *_: self.task,
                                     status=lambda *_: self.status, write=lambda *a: setattr(self, "status", "Complete"),
                                     checkout=nullcontext)
        return complete

    def advance(self, complete, enabled=lambda: True):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            advance_migrations(dict(machine="m", witness=str(self.witness)), self.store, self.binding,
                               self.store.read()[1] | dict(owner=self.store.state["owner"]), enabled, complete=complete)
        return errors.getvalue()

    def entry(self):
        return self.store.state["migrationInventory"]["7"]

    def test_a_pull_request_whose_checks_are_running_is_never_handed_to_a_lead_as_a_refused_verification(self):
        self.pr["pendingChecks"] = ["verify"]
        for _ in range(5):
            said = self.advance(self.real_complete())
            self.assertEqual(said, "")
        self.assertNotIn("verificationRefusal", self.entry())

    def test_a_measurement_of_another_revision_is_dropped_and_measured_again_before_it_is_counted(self):
        self.task["criteria"][0]["text"] = "one, as the product owner now words it"
        said = self.advance(self.real_complete())
        self.assertIn("the old measurement is dropped", said)
        self.assertNotIn("verifyCompletion", self.entry())
        self.assertNotIn("verificationRefusal", self.entry())

    def test_unusable_entries_are_skipped_and_failed_gates_are_recorded_for_the_next_decision(self):
        never = Mock(side_effect=AssertionError("must not verify"))
        for change in (dict(verifyCompletion=False), dict(completionSource=self.digest)):
            self.entry().update(change)
            self.assertEqual(self.advance(never), "")
        self.entry().update(verifyCompletion=True)
        self.entry().pop("completionSource")
        self.store.state["tasks"] = {"7": {}}
        self.assertEqual(self.advance(never), "")
        self.store.state["tasks"] = {}
        self.store.state["landedTasks"] = {"7": {}}
        self.assertEqual(self.advance(never), "")
        self.store.state["landedTasks"] = {}
        self.packet["metadata"]["evidence"]["risk"]["intermediate"]["verdict"] = "failed"
        self.packet["ownerReviewDependencies"] = [1]
        self.advance(self.real_complete())
        self.assertEqual(self.entry()["completionCheck"]["failed"], ["security", "dependencies"])
        self.assertEqual(self.entry()["completionSource"], self.digest)

    def archive_pull(self, **delivery):
        self.pull["delivery"].update(delivery)
        self.digest = save_bytes(self.archive, canonical(dict(inventory=dict(issue=7, pulls=[self.pull]))))
        self.entry()["evidence"] = self.digest

    def test_verification_problems_leave_the_entry_pending_for_retry(self):
        moved = lambda *_, **kw: dict(self.pr, head="c" * 40)
        cases = (
            ("lost owner", lambda: False, {}, None),
            ("ineligible", lambda: True, dict(missingQa=[1]), None),
            ("changed before completion", lambda: True, {}, moved),
            ("status no longer eligible", lambda: True, {}, "closed"),
            ("other pull request", lambda: True, {}, "other-pr"),
        )
        for label, enabled, delivery, mode in cases:
            with self.subTest(label):
                self.status = "Closed" if mode == "closed" else "In Progress"
                self.entry()["pr"] = 99 if mode == "other-pr" else 8
                self.archive_pull(**dict(dict(missingQa=[]), **delivery))
                complete = self.real_complete(inspect=mode if callable(mode) else None)
                self.assertIn("Existing Task #7 verification pending: Refused", self.advance(complete, enabled))
                self.assertNotIn("completionCheck", self.entry())

    def test_journal_conflicts_are_retried_and_a_lost_owner_stops_recording(self):
        outcome = dict(next="complete", pr=8, head=HEAD, status="Complete", evidence="e")
        real_append, attempts = self.store.append, []
        def contended(tip, state):
            attempts.append(tip)
            if len(attempts) < 3:
                raise Conflict()
            return real_append(tip, state)
        self.store.append = contended
        self.advance(lambda *a: outcome)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.entry()["completionCheck"], outcome)
        del self.entry()["completionCheck"], self.entry()["completionSource"]
        enabled = iter([True, False])
        self.advance(lambda *a: outcome, lambda: next(enabled, False))
        self.assertNotIn("completionCheck", self.entry())


if __name__ == "__main__":
    unittest.main()
