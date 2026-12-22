"""Measurement of a plan or conformance candidate before an isolated native review is admitted."""
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import native_review_worker as worker
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore


class NativeRefused(Exception):
    pass


class Diff:
    def text(self):
        return "diff body"


class MeasureFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "checkout"
        self.root.mkdir()
        self.git = ["git", "-C", str(self.root), "-c", "user.name=Fixture", "-c", "user.email=f@localhost",
                    "-c", "core.hooksPath=/dev/null"]
        subprocess.run([*self.git, "init", "-q"], check=True)
        subprocess.run([*self.git, "commit", "--allow-empty", "-qm", "Baseline"], check=True)
        self.head = subprocess.check_output([*self.git, "rev-parse", "HEAD"], text=True).strip()
        self.cfg = dict(worktree=str(self.root), project="o/p")
        self.record = {"versions": [{"text": "the plan"}], "approved": None}
        self.calls = []
        self.native = self.native_table()

    def native_table(self):
        def note(name, result=None):
            def call(*args, **kwargs):
                self.calls.append(name)
                return result(*args) if callable(result) else result
            return call
        return dict(
            Refused=NativeRefused, parse_criteria=lambda issue, body: [(1, "first"), (2, "second")],
            issue_slug=lambda *_: "slug", record_path=lambda root, *_: str(Path(root) / "record.json"),
            load_valid_record=lambda *_: self.record, check_plan=note("check_plan"),
            review_count=lambda record, operation: 2,
            latest_review=lambda record: ("latest", None, "last"),
            refuse_unless_rejected=note("unless_rejected"), refuse_unchanged=note("unchanged"),
            refuse_decided=note("decided"), build_prompt=lambda issue, criteria, plan, contents="": "PROMPT " + plan + contents,
            exhausted=lambda record: False, conformance_stopped=lambda record, version: False,
            require_branch=note("branch"), require_current_approval=note("approval"),
            require_findings=note("findings"), task_diff=lambda *_: Diff(),
            record_relative=lambda *_: "record.json", require_scope=note("scope"),
            CONFORM_PROMPT="V%(version)s|%(plan)s|%(criteria)s|%(diff)s",
            check_recorded_disposition=lambda *_: None)

    def subject(self, operation="submit", candidate="the plan", version=1, **changes):
        digest = hashlib.sha256(candidate.encode()).hexdigest()
        return dict(dict(issue=7, operation=operation, version=version, candidate=digest, head=self.head), **changes)

    def measure(self, subject, plan="the plan", state=None, **tracker):
        data = dict(number=7, title="Task", body="body")
        data.update(tracker)
        request = dict(subject=subject, root=str(self.root), plan=plan)
        return worker._measure(self.cfg, state if state is not None else self.state(), request,
                               lambda args: data, self.native)

    def state(self, **tasks):
        return dict(tasks={"7": tasks} if tasks else {}, stages={}, actions={})


class PlanMeasurementTests(MeasureFixture):
    def test_plan_candidates_are_measured_or_refused_before_a_reviewer_is_admitted(self):
        packet, used, phase = self.measure(self.subject())
        self.assertEqual((packet["prompt"], used, phase), ("PROMPT the plan", 2, "ordinary"))
        self.assertEqual(self.calls, ["check_plan", "decided"])
        self.calls.clear()
        self.measure(self.subject("revise", version=1))
        self.assertEqual(self.calls, ["check_plan", "unless_rejected", "unchanged"])
        self.record["approved"] = {"version": 1}
        with self.assertRaisesRegex(Refused, "recorded successor procedure"):
            self.measure(self.subject())
        self.record["approved"] = None
        refusals = (
            ("native review issue readback", dict(number=8), {}),
            ("written plan", {}, dict(plan="  ")),
            ("candidate changed", {}, dict(subject=self.subject(candidate="other"))),
            ("registered checkout and commit", {}, dict(subject=self.subject(head="1" * 40))),
        )
        for message, tracker, change in refusals:
            with self.subTest(message=message), self.assertRaisesRegex(Refused, message):
                self.measure(change.get("subject", self.subject()), plan=change.get("plan", "the plan"), **tracker)
        outside = Path(tempfile.mkdtemp()).resolve() / "record.json"
        self.addCleanup(outside.parent.rmdir)
        with patch.dict(self.native, dict(record_path=lambda *_: str(outside))), \
                self.assertRaisesRegex(Refused, "escaped the registered checkout"):
            self.measure(self.subject())
        other = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(other)]))
        subprocess.run(["git", "-C", str(other), "init", "-q"], check=True)
        self.cfg["worktree"] = str(other)
        with self.assertRaisesRegex(Refused, "registered checkout and commit"):
            self.measure(self.subject())


class ConformanceMeasurementTests(MeasureFixture):
    def setUp(self):
        super().setUp()
        self.digest = "d" * 64
        self.approved = {"version": 1, "sha256": self.digest}
        self.record = {"versions": [{"text": "the plan"}], "approved": self.approved}

    def conform(self, state=None, **changes):
        subject = self.subject("conform", candidate="diff body", **changes)
        return self.measure(subject, state=state if state is not None else self.state(approvedPlan=self.digest))

    def test_conformance_requires_the_authenticated_approved_plan_and_scoped_diff(self):
        packet, used, phase = self.conform()
        self.assertEqual(packet["prompt"], "V1|the plan|1. first\n2. second|diff body")
        self.assertEqual((used, phase), (2, "ordinary"))
        self.assertEqual(self.calls, ["check_plan", "branch", "approval", "findings", "scope"])
        for state in (self.state(approvedPlan="e" * 64), self.state(),
                      self.state(criteria=["other"], approvedPlan=self.digest)):
            with self.subTest(state=state), self.assertRaisesRegex(Refused, "authenticated plan approval"):
                self.conform(state=state)
        self.record["approved"] = {}
        with self.assertRaisesRegex(Refused, "current approved plan"):
            self.conform()
        self.record["approved"] = self.approved
        self.follow_recorded_history_and_rulings()

    def follow_recorded_history_and_rulings(self):
        history = dict(latest=dict(result="approved", candidate=self.digest), completeHistory=True)
        with patch.object(worker, "progress", return_value=history):
            self.assertEqual(self.conform(state=self.state())[2], "ordinary")
            with patch.dict(self.native, dict(check_recorded_disposition=lambda *_: 2)), \
                    self.assertRaisesRegex(Refused, "belongs to another version"):
                self.conform(state=self.state())
            with patch.dict(self.native, dict(check_recorded_disposition=lambda *_: 1)):
                self.assertEqual(self.conform(state=self.state())[2], "launch")
            with patch.dict(self.native, dict(conformance_stopped=lambda record, version: True)):
                self.assertEqual(self.conform(state=self.state())[2], "launch")


class StoppedPlanMeasurementTests(MeasureFixture):
    def test_recorded_rulings_and_stops_move_the_plan_review_to_the_launch_phase(self):
        for label, change in (("ruling", dict(check_recorded_disposition=lambda *_: 3)),
                              ("exhausted", dict(exhausted=lambda record: True))):
            with self.subTest(label), patch.dict(self.native, change):
                self.assertEqual(self.measure(self.subject())[2], "launch")
        self.assertEqual(self.measure(self.subject(), state=self.state(reviewStop={"stage": "plan"}))[2], "launch")
        with patch("kit.runtime.native_review_permits.stopped_native", return_value="receipt"):
            self.assertEqual(self.measure(self.subject())[2], "launch")
