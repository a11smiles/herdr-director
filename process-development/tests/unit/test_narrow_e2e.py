"""A narrow head through the delivery publisher (publish_locked) and the completion step (complete_task), against a real
temporary git repository, the real qa-gate-check, the real pr-metadata reader of the signed journal, and the GitHub stub
for the review threads. The tracker's write is the boundary: its exact calls are asserted. A forged, mismatched or missing
record fails exactly as a wrong head does today; `gate` configured and not configured."""
import runtime_loaded  # noqa: F401
import copy
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import test_qa_gate_check as qg
import test_delivery_publish
from test_narrow_gates import FIXTURE_POLICY, Record_narrow, COPILOT
from tests import github_stub
from kit.runtime import narrow_correction as nc, pull_review, review_threads
from kit.runtime.delivery_publish import publish_locked
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.process_text import exempt_recorded  # noqa: F401
from kit.runtime.task_completion import complete_task

METADATA = qg.SCRIPTS / "pr-metadata.py"


class Narrow(qg.Fixture):
    """A real repository whose PR head corrects the head QA approved, the real gate script, the signed journal as a state."""

    def setUp(self):
        super().setUp()
        self.repo = qg.Git(self.base / "whole")
        self.repo.write(".process/project.json", json.dumps(FIXTURE_POLICY))
        self.repo.commit("project")
        self.repo.git("push", "-q", "origin", "main")
        self.repo.git("fetch", "-q", "origin")
        self.approved = self.repo.branch(**{"docs__x.md": "".join(f"line {i}\n" for i in range(1, 21))})
        self.repo.write("docs/x.md", "".join(f"line {i}\n" for i in range(1, 21)).replace("line 10\n", "line 10 fixed\n"))
        self.head = self.repo.commit("correction")
        self.repo.git("push", "-q", "origin", "HEAD:refs/heads/feature")
        self.root = str(self.repo.repo)
        self.pr = {"headRefOid": self.head, "body": qg.body(self.approved).replace("Head: " + self.approved, "Head: " + self.head),
                   "mergeable": "MERGEABLE", "baseRefName": "main", "closingIssuesReferences": [{"number": 12}]}
        self.meta = runpy.run_path(str(METADATA))

    def journal(self, record):
        task = dict(narrow=record, publication=dict(pr=5, head=self.head)) if record else dict(publication=dict(pr=5, head=self.head))
        return dict(tasks={"7": task})

    def run_script(self, argv, journal):
        """The real qa-gate-check, GitHub answering at the script's own query boundary, the signed journal as `journal`."""
        reader = lambda slug, branch: ("c" * 40, journal)
        verify = lambda slug, branch, number, head, named: self.meta["signed_narrow"](slug, branch, number, head, named)
        out = io.StringIO()
        with patch.dict(self.meta["signed_narrow"].__globals__, signed_project_state=reader), \
                patch.dict(self.g, gh=lambda *args: self.pr if args[:2] == ("pr", "view") else [],
                           check_queue=lambda r, n, h: [], check_scanning=lambda n, s, h, b: [],
                           check_blockers=lambda c, s, f: [], narrow_verified=verify), patch.object(sys, "stdout", out):
            code = self.m["checked"](argv, self.root)
        return code, out.getvalue()

    def gate(self, journal, approved, configured=True):
        binding = dict(project={"gate": [1]} if configured else {}, root=self.root)

        def run(argv, cwd, env, **kw):
            with patch.dict(os.environ, {k: v for k, v in env.items() if k == "PROCESS_QA_APPROVED_HEAD"}):
                code, text = self.run_script(argv[-4:], journal)
            return subprocess.CompletedProcess(argv, code, text, "")
        return getattr(pull_review, "review_qa_gate")(binding, 5, self.head, run=run, approved=approved)


class PublishedNarrowHead(Narrow):
    def setUp(self):
        super().setUp()
        test_delivery_publish.DeliveryPublishTests.setUp(self)
        issue = self.row["issue"]
        self.record = dict(Record_narrow(self.approved, self.head))
        actions = {}
        for stage in ("conformance", "qa"):
            actions[stage] = dict(id=stage, issue=issue, stage=stage, status="settled", disposition="approved",
                                  inputHead=self.approved, plan="P", texts=None)
        self.db.state["actions"].update(actions)
        self.db.state["stages"] = {f"{issue}/conformance": ["conformance"], f"{issue}/qa": ["qa"]}
        self.db.state["tasks"] = {str(issue): dict(approvedPlan="P", textDigest=None, narrow=self.record,
                                                   publication=dict(pr=5, head=self.head))}
        for item in (self.row, self.action, self.db.state["jobs"][self.slot]["preparations"][str(issue)]):
            item["head"] = self.head
        self.write = Mock(return_value=dict(status="Ready", head=self.head, pr=self.row["pr"], issue=issue))
        self.seen = []

    def measure(self, configured=True):
        def measure(binding, issue, pr, head, previous, approved=None):
            self.seen.append(approved)
            gate = self.gate(self.journal(self.db.state["tasks"][str(issue)].get("narrow")), approved, configured)
            return dict(self.packet, qaGate=gate)
        return measure

    def publish(self, configured=True):
        prior = dict(self.packet, qaGate=dict(required=configured, passed=True)) if configured else dict(self.packet, qaGate=dict(required=False))
        return publish_locked(self.cfg, self.db, lambda: True, self.slot, self.row, self.action["id"], self.measure(configured), self.write), prior

    def test_a_valid_record_publishes_ready_with_the_gate_reading_the_approved_heads_rows(self):
        self.rebuild_prior(True)
        self.assertTrue(self.publish()[0])
        self.assertEqual(self.seen, [self.approved])
        self.write.assert_called_once()
        self.assertEqual(self.write.call_args[0][3:], ("Ready", True))

    def test_without_a_gate_configured_the_publisher_never_runs_the_gate_script(self):
        self.rebuild_prior(False)
        self.assertTrue(self.publish(False)[0])
        self.write.assert_called_once()

    def test_a_forged_mismatched_or_missing_record_is_refused_with_no_write(self):
        self.rebuild_prior(True)
        issue = str(self.row["issue"])
        forged = copy.deepcopy(self.record)
        forged["entries"][0]["lines"] = 1
        for name, change in (("forged", lambda t: t.update(narrow=forged)), ("missing", lambda t: t.pop("narrow")),
                             ("other head", lambda t: t["narrow"].update(head="c" * 40))):
            with self.subTest(name):
                db = copy.deepcopy(self.db.state)
                change(self.db.state["tasks"][issue])
                self.write.reset_mock()
                try:
                    with self.assertRaises(Refused):
                        self.publish()
                    self.write.assert_not_called()
                finally:
                    self.db.state.clear()
                    self.db.state.update(db)

    def rebuild_prior(self, passed):
        """The review the reviewer signed saw the same gate result the record gives."""
        archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        packet = dict(self.packet, qaGate=dict(required=passed, passed=True) if passed else dict(required=False))
        # the measured packet carries the gate's own report; the signed one is compared on what decides: required and passed
        self.packet.update(qaGate=packet["qaGate"])
        evidence = save_bytes(archive, json.dumps(self.packet).encode())
        self.answer.update(head=self.head, evidence=evidence)
        self.action["evidence"] = evidence
        self.action["assessment"] = save_bytes(archive, json.dumps(self.answer).encode())
        self.db.state["jobs"][self.slot]["preparations"][str(self.row["issue"])]["evidence"] = evidence

    def test_the_thread_read_the_correction_was_measured_against_comes_from_the_stub_with_its_side(self):
        gh = github_stub.GitHub(self.base / "stub")
        gh.patch_environment()
        gh.branch("task-7")
        gh.commit("task-7", "c")
        number = gh.pull("task-7")
        gh.thread(number, path="docs/x.md", line=11, start=10, author=COPILOT)
        gh.thread(number, path="docs/x.md", line=3, author=COPILOT, side="LEFT")
        gh.thread(number, path="docs/x.md", line=12, original=12, outdated=True, author=COPILOT)
        rows = getattr(review_threads, "read_threads")(dict(slug="o/r"), number)["threads"]
        self.assertEqual([(r["start"] if "start" in r else None, r["line"], bool(r.get("left")), bool(r.get("outdated"))) for r in rows],
                         [(10, 11, False, False), (None, 3, True, False), (None, 12, False, True)])


class CompletedNarrowHead(Narrow):
    def setUp(self):
        super().setUp()
        self.storage = self.base / "qa"
        qa = dict(issue=7, head=self.approved, report="Passed 2 tests", plan="p", criteria=[dict(criterion="Met", evidence="2 tests passed")])
        digest = save_bytes(self.storage, json.dumps(qa).encode())
        record = Record_narrow(self.approved, self.head)
        actions = {stage: dict(id=stage, issue=7, stage=stage, status="settled", disposition="approved", inputHead=self.approved,
                               plan="p", texts=None, assessment=digest if stage == "qa" else None) for stage in ("conformance", "qa")}
        self.state = dict(actions=dict(actions, approval=dict(actions["qa"], id="approval")),
                          stages={"7/conformance": ["conformance"], "7/qa": ["qa"]},
                          tasks={"7": dict(publication=dict(pr=77, head=self.head), qaReceipt="approval", approvedPlan="p",
                                           textDigest=None, narrow=record)})
        self.binding = dict(branch="main", project=dict(tracker=dict(completion=dict(status="Complete", finished=["Complete", "Ready"]),
                                                                    openStatuses=["In Progress"]), gate=[1]))
        self.pull = dict(base="main", baseOid="b" * 40, state="OPEN", body=qa["report"], head=self.head, unresolved=[], pendingChecks=[],
                         reviewedHead=True, mergeable="MERGEABLE", checkRollup="SUCCESS")
        self.source = dict(criteria=[dict(number=1, text="Met")], criterionProblems=[],
                           qaRecords={"1": dict(evidence=self.approved + " 2 tests passed")})
        self.seen = []

    def advance(self, configured=True, journal_record="state"):
        def measure(binding, issue, pr, head, approved=None):
            self.seen.append(approved)
            record = self.state["tasks"]["7"].get("narrow") if journal_record == "state" else journal_record
            gate = self.gate(self.journal(record), approved, configured)
            return dict(pull=self.pull, task=self.source, metadata=dict(current=True, valid=True), qaGate=gate,
                        exemptions=dict(required=False), trunk=dict(required=False), provenance=dict(exit=0))
        security = dict(verdict="passed")
        self.state["tasks"]["7"]["securityReview"] = dict(head=self.head, base=self.pull["baseOid"], verdict="pass")
        status, write, ledger = Mock(return_value="In Progress"), Mock(), Mock(side_effect=AssertionError("the ledger already holds the approved head's QA evidence"))
        write.side_effect = lambda *_: setattr(status, "return_value", "Complete")
        result = complete_task(self.binding, self.state, 7, self.storage, self.storage, Mock(), inspect=Mock(return_value=self.pull),
                               evidence=Mock(return_value=self.source), measure=measure, ledger=ledger,
                               metadata=Mock(return_value=dict(current=True, evidence=dict(risk=dict(intermediate=security, principalCovered=True)))),
                               checkout=nullcontext, current_status=status, write=write)
        return result, write

    def test_a_valid_record_completes_with_one_status_write_on_the_narrow_head(self):
        result, write = self.advance()
        self.assertEqual(result["next"], "complete")
        self.assertEqual(self.seen, [self.approved])
        write.assert_called_once()
        self.assertEqual(write.call_args[0][1:5], (7, "Complete", 77, self.head))

    def test_a_forged_mismatched_or_missing_record_fails_as_a_wrong_head_does_and_writes_nothing(self):
        record = self.state["tasks"]["7"]["narrow"]
        for name, change in (("forged", lambda r: r["entries"][0].update(lines=1)), ("other head", lambda r: r.update(head="c" * 40))):
            with self.subTest(name):
                self.state["tasks"]["7"]["narrow"] = copy.deepcopy(record)
                change(self.state["tasks"]["7"]["narrow"])
                with self.assertRaisesRegex(Refused, "QA report for this Task's published head"):
                    self.advance()
        self.state["tasks"]["7"].pop("narrow")
        with self.assertRaisesRegex(Refused, "QA report for this Task's published head"):
            self.advance()

    def test_the_gate_fails_when_the_signed_journal_holds_no_record_for_the_head(self):
        result, write = self.advance(journal_record=None)
        self.assertEqual((result["next"], result["failed"]), ("resolve-task-gates", ["qa"]))
        write.assert_not_called()

    def test_a_project_without_a_gate_completes_the_same_way(self):
        self.binding["project"].pop("gate")
        result, write = self.advance(configured=False)
        self.assertEqual(result["next"], "complete")
        write.assert_called_once()


if __name__ == "__main__":
    unittest.main()
