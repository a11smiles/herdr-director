import json
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import native_plan_record


class ExistingPlanVerificationTests(unittest.TestCase):
    class Refusal(Exception):
        def __init__(self, code):
            self.code = code

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        record = Path(tmp.name) / "plan.json"
        record.write_bytes(b"approved plan")
        self.request = dict(root=tmp.name, tree=tmp.name, record=record.name, issue=7,
                            sha256=hashlib.sha256(record.read_bytes()).hexdigest(), program="native")
        self.diff = Mock(digest="measured-diff")
        self.diff.empty.return_value = False
        self.native = {name: Mock() for name in ("require_branch", "require_current_approval", "check_plan",
                                                 "require_findings", "require_scope", "require_conformance")}
        self.native.update(Refused=self.Refusal, fetch_issue=Mock(return_value=("Task", "body")),
                           issue_slug=Mock(return_value="task-7"), task_diff=Mock(return_value=self.diff),
                           load_valid_record=Mock(return_value=dict(approved=dict(version=1, sha256="approved"),
                                                                    versions=[dict(text="the plan")])))
        loader = patch.object(native_plan_record.runpy, "run_path", return_value=self.native)
        loader.start()
        self.addCleanup(loader.stop)

    def test_existing_nonempty_diff_records_exact_approval_scope_and_conformance(self):
        result = native_plan_record.verify_existing(self.request)
        self.assertEqual(result, dict(approved=True, scope=True, conforms=True, version=1,
                                      plan="approved", diff="measured-diff"))
        self.native["require_scope"].assert_called_once()
        self.native["require_conformance"].assert_called_once_with(7, self.native["load_valid_record"].return_value, self.diff)
        with self.subTest("empty diff skips scope and conformance but is still approved"):
            self.native["require_scope"].reset_mock()
            self.diff.empty.return_value = True
            self.assertEqual(native_plan_record.verify_existing(self.request)["diff"], "measured-diff")
            self.native["require_scope"].assert_not_called()
        with self.subTest("projects without current-approval support use the plain approval gate"):
            del self.native["require_current_approval"]
            self.native["require_approved"] = Mock()
            self.assertTrue(native_plan_record.verify_existing(self.request)["approved"])
            self.native["require_approved"].assert_called_once_with(7, self.native["load_valid_record"].return_value)

    def test_rejected_conformance_preserves_the_verified_scope_only(self):
        self.native["require_conformance"].side_effect = self.Refusal(2)
        result = native_plan_record.verify_existing(self.request)
        self.assertEqual((result["approved"], result["scope"], result["conforms"]), (True, True, False))

    def test_unavailable_native_measurement_cannot_publish_a_verdict(self):
        self.native["require_branch"].side_effect = self.Refusal(1)
        with self.assertRaisesRegex(ValueError, "measurement unavailable"):
            native_plan_record.verify_existing(self.request)
        self.native["task_diff"].assert_not_called()
        with self.subTest("a plan record that differs from the inspected blob is refused first"):
            self.request["sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "differs from the inspected blob"):
                native_plan_record.verify_existing(self.request)


class NativePlanRecordTests(unittest.TestCase):
    def prepare_approval(self, existing):
        with tempfile.TemporaryDirectory() as folder:
            tree = Path(folder) / "worker"
            tree.mkdir()
            text = "Implement the written result."
            digest = hashlib.sha256(text.encode()).hexdigest()
            approval = {"version": 1, "sha256": digest} if existing else None
            record = {"versions": [{}] if existing else [], "approved": approval}
            api = {"fetch_issue": Mock(return_value=("Task", "body")),
                   "parse_criteria": Mock(return_value=[(1, "Return the result.")]),
                   "issue_slug": Mock(return_value="issue-7"),
                   "record_path": Mock(return_value=tree / "record.json"),
                   "load_valid_record": Mock(return_value=record),
                   "check_plan": Mock(), "new_version": Mock(return_value={"version": 1}),
                   "record_review": Mock()}
            request = {"root": folder, "tree": str(tree), "issue": 7, "program": "native",
                       "criteria": ["Return the result."], "head": "a" * 40, "text": text,
                       "digest": digest, "settledAt": 0, "receipt": "signed-receipt", "reviewer": "assigned"}
            with patch.object(native_plan_record.runpy, "run_path", return_value=api), patch.object(subprocess, "run"):
                self.assertEqual(native_plan_record.prepare(request), "issue-7")
            api["check_plan"].assert_called_once_with(7, text, "body", record)
            return api

    def test_imported_approval_keeps_the_authenticated_reviewer_receipt_and_settlement_time(self):
        api = self.prepare_approval(existing=False)
        api["record_review"].assert_called_once()
        review = api["record_review"].call_args.args[-1]
        self.assertEqual((review["result"], review["reviewer"], review["receipt"], review["at"]),
                         ("approved", "assigned", "signed-receipt", "1970-01-01T00:00:00+00:00"))

    def test_resuming_the_same_approved_plan_does_not_create_a_version_or_another_review(self):
        api = self.prepare_approval(existing=True)
        api["new_version"].assert_not_called()
        api["record_review"].assert_not_called()

    def test_child_uses_its_project_module_and_refuses_changed_scope_before_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            program = root/"project_plan.py"
            program.write_text("def fetch_issue(root, issue): return 'Task', 'body'\n"
                               "def parse_criteria(issue, body): return [(1, 'Changed')]\n")
            request = dict(root=tmp,tree=str(root/"task"),program=str(program),issue=7,criteria=["Original"])
            reply = subprocess.run([sys.executable,"-I","-B",native_plan_record.__file__],
                                   input=json.dumps(request),text=True,capture_output=True,timeout=10)
            self.assertEqual(reply.returncode,2,reply.stderr)
            self.assertIn("criteria changed",json.loads(reply.stdout)["refusal"])
            self.assertFalse((root/"task").exists())


class PrepareDecisionTests(unittest.TestCase):
    text = "Implement the written result."

    def run_prepare(self, record, native_extra=(), escape=False, **override):
        digest = hashlib.sha256(self.text.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            tree = Path(folder) / "worker"
            tree.mkdir()
            api = {"fetch_issue": Mock(return_value=("Task", "body")),
                   "parse_criteria": Mock(return_value=[(1, "Return the result.")]),
                   "issue_slug": Mock(return_value="issue-7"),
                   "record_path": Mock(return_value=(Path(folder) / "outside.json") if escape else tree / "record.json"),
                   "load_valid_record": Mock(return_value=record), "scope_paths": Mock(return_value=["b.py", "a.py"]),
                   "check_plan": Mock(), "new_version": Mock(return_value={"version": 2}),
                   "utc_now": Mock(return_value="NOW"), "record_review": Mock(), "new_record": Mock()}
            api.update(native_extra)
            request = {"root": folder, "tree": str(tree), "issue": 7, "program": "native", "text": self.text,
                       "criteria": ["Return the result."], "head": "a" * 40, "digest": digest,
                       "settledAt": None, "receipt": "receipt"}
            request.update(override)
            with patch.object(native_plan_record.runpy, "run_path", return_value=api), patch.object(subprocess, "run"):
                return native_plan_record.prepare(request), api, digest

    def test_prepare_refuses_escaped_records_and_unrecorded_history_or_successor_decisions(self):
        record = lambda **extra: dict(issue=7, branch="issue-7", criteria=[], versions=[{}], approved=None, **extra)
        with self.subTest("record path escaping the worktree"), self.assertRaisesRegex(ValueError, "escaped"):
            self.run_prepare(record(), escape=True)
        scope = dict(issue=7, branch="issue-7", criteria=[], versions=[{}], approved={"version": 1, "sha256": "old"})
        history = hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                            allow_nan=False).encode()).hexdigest()
        with self.subTest("adopted history that does not match the recorded decision"), \
                self.assertRaisesRegex(ValueError, "history differs"):
            self.run_prepare(dict(scope), adoptedHistory="0" * 64)
        with self.subTest("adopted history whose approval differs from the requested plan"), \
                self.assertRaisesRegex(ValueError, "history differs"):
            self.run_prepare(dict(scope), adoptedHistory=history)
        stale = dict(scope, versions=[{}, {}])
        with self.subTest("unresolved successor without the project's current-approval gate"), \
                self.assertRaisesRegex(ValueError, "recovery decision"):
            self.run_prepare(dict(stale))
        with self.subTest("a successor needs the decision for its previous approval"), \
                self.assertRaisesRegex(ValueError, "recorded decision"):
            self.run_prepare(dict(scope), scopeDecision=dict(approved="other"))
        gate = Mock()
        digest = hashlib.sha256(self.text.encode()).hexdigest()
        resumed = dict(scope, approved={"version": 1, "sha256": digest}, versions=[{}, {}])
        with self.subTest("an approved plan behind its latest version runs the current-approval gate"):
            branch, api, _ = self.run_prepare(resumed, native_extra=dict(require_current_approval=gate))
            gate.assert_called_once()
            self.assertEqual(branch, "issue-7")
        with self.subTest("a decided successor records the decision and imports a new approval at the native clock"):
            decision = dict(approved="old", criteria=["Return the result."], resources=dict(files=["a.py", "b.py"]))
            old = dict(scope, versions=[{}])
            branch, api, digest = self.run_prepare(old, scopeDecision=decision)
            self.assertEqual(old["scopeDecisions"][0]["successor"], digest)
            self.assertEqual(old["criteria"], [dict(number=1, text="Return the result.")])
            self.assertEqual(api["record_review"].call_args.args[-1]["at"], "NOW")
