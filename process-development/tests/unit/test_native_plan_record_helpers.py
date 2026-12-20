import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime.native_plan_record import (adopted_scope_digest, check_adopted_history, check_existing_approval,
                                            check_record_blob, import_approval, measure_gates, record_carried)


class Refusal(Exception):
    def __init__(self, code):
        self.code = code


class NativePlanRecordHelperTests(unittest.TestCase):
    def record(self, **extra):
        return dict(dict(issue=7, branch="b", criteria=[], versions=[{}], approved=dict(version=1, sha256="old")), **extra)

    def test_adopted_history_must_match_the_recorded_decision_and_requested_plan(self):
        record = self.record()
        canonical = json.dumps(dict(issue=7, branch="b", criteria=[], versions=[{}], approved=record["approved"]),
                               sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        self.assertEqual(adopted_scope_digest(dict(record, extra="ignored")), digest)
        check_adopted_history(record, dict(adoptedHistory=digest, digest="old"))
        for label, request, record_ in (("other history", dict(adoptedHistory="0" * 64, digest="old"), record),
                                        ("other plan", dict(adoptedHistory=digest, digest="new"), record),
                                        ("no approval", dict(adoptedHistory=digest, digest="old"), dict(record, approved=None))):
            with self.subTest(label), self.assertRaisesRegex(ValueError, "history differs"):
                check_adopted_history(record_, request)

    def test_files_changed_beyond_an_earlier_plan_are_recorded_for_the_start_gate(self):
        record = self.record()
        self.assertFalse(record_carried(record, dict(receipt="rc")))
        self.assertNotIn("carriedScope", record)
        self.assertTrue(record_carried(record, dict(receipt="rc", carried=["tools/b.mjs", ".github/workflows/ci.yml", "tools/b.mjs"])))
        self.assertEqual(record["carriedScope"]["files"], [".github/workflows/ci.yml", "tools/b.mjs"])
        self.assertEqual(record["carriedScope"]["receipt"], "rc")
        forged = self.record(carriedScope=dict(files=["anything/else.ts"], receipt="rc"))
        self.assertTrue(record_carried(forged, dict(receipt="rc")), "the record is written again without the list")
        self.assertNotIn("carriedScope", forged, "a list that came with the branch is never kept")
        forged = self.record(carriedScope=dict(files=["anything/else.ts", "tools/b.mjs"], receipt="rc"))
        record_carried(forged, dict(receipt="rc", carried=["tools/b.mjs"]))
        self.assertEqual(forged["carriedScope"]["files"], ["tools/b.mjs"], "only the journal's files are listed")
        for bad in ("ci.yml", [1], [""]):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "carried scope must list file paths"):
                record_carried(self.record(), dict(receipt="rc", carried=bad))

    def test_a_start_resuming_delivered_work_is_marked_by_the_process_alone(self):
        record = self.record()
        self.assertTrue(record_carried(record, dict(receipt="rc", resumed=True)))
        self.assertEqual(record["resumedStart"]["receipt"], "rc")
        forged = self.record(resumedStart=dict(receipt="other"))
        self.assertTrue(record_carried(forged, dict(receipt="rc")))
        self.assertNotIn("resumedStart", forged, "a mark that came with the branch is never kept")

    def test_existing_approval_requires_a_recorded_decision_for_every_successor(self):
        criteria = [(1, "Return the result.")]
        request = dict(root="/r", issue=7, digest="old", criteria=["Return the result."], text="plan", receipt="rc")
        gate = Mock()
        native = dict(require_current_approval=gate, scope_paths=Mock(return_value=["b.py", "a.py"]))
        check_existing_approval(native, request, self.record(), criteria, "body")
        gate.assert_not_called()
        for label, native_, request_, record, pattern in (
                ("unresolved successor without the gate", dict(scope_paths=native["scope_paths"]), request, self.record(versions=[{}, {}]), "recovery decision"),
                ("unresolved successor for another plan", native, dict(request, digest="new"), self.record(versions=[{}, {}]), "recovery decision"),
                ("no decision", native, dict(request, digest="new"), self.record(), "recorded decision"),
                ("decision for another approval", native, dict(request, digest="new", scopeDecision=dict(approved="x")), self.record(), "recorded decision"),
                ("decision for other criteria", native, dict(request, digest="new", scopeDecision=dict(approved="old", criteria=["x"])), self.record(), "recorded decision"),
                ("decision for other files", native, dict(request, digest="new", scopeDecision=dict(
                    approved="old", criteria=request["criteria"], resources=dict(files=["a.py"]))), self.record(), "recorded decision")):
            with self.subTest(label), self.assertRaisesRegex(ValueError, pattern):
                check_existing_approval(native_, request_, record, criteria, "body")
        resumed = self.record(versions=[{}, {}], approved=dict(version=1, sha256="old"))
        check_existing_approval(native, request, resumed, criteria, "body")
        gate.assert_called_once_with(Path("/r"), 7, resumed, "body")
        decision = dict(approved="old", criteria=request["criteria"], resources=dict(files=["a.py", "b.py"]))
        record = self.record()
        check_existing_approval(native, dict(request, digest="new", scopeDecision=decision), record, criteria, "body")
        self.assertEqual(record["scopeDecisions"], [dict(decision, priorCriteria=[], receipt="rc", successor="new")])
        self.assertEqual(record["criteria"], [dict(number=1, text="Return the result.")])

    def test_import_approval_records_the_review_at_the_settlement_or_native_time(self):
        native = dict(new_version=Mock(return_value=dict(version=3)), utc_now=Mock(return_value="NOW"), record_review=Mock())
        record = {}
        for settled, reviewer, at in ((86400, "assigned", "1970-01-02T00:00:00+00:00"), (None, None, "NOW")):
            with self.subTest(settled=settled):
                request = dict(text="plan", settledAt=settled, receipt="rc")
                if reviewer:
                    request["reviewer"] = reviewer
                import_approval(native, Path("rec.json"), record, request)
                call = native["record_review"].call_args.args
                self.assertEqual(call[:3], ("rec.json", record, dict(version=3)))
                self.assertEqual((call[3]["at"], call[3]["reviewer"], call[3]["receipt"]), (at, reviewer or "codex", "rc"))

    def test_record_blob_must_be_a_regular_file_inside_the_tree_with_the_inspected_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            tree.mkdir()
            (tree / "plan.json").write_bytes(b"plan")
            (Path(tmp) / "outside.json").write_bytes(b"plan")
            (tree / "link.json").symlink_to(Path(tmp) / "outside.json")
            digest = hashlib.sha256(b"plan").hexdigest()
            self.assertEqual(check_record_blob(dict(record="plan.json", sha256=digest), tree), tree / "plan.json")
            for label, name, sha in (("changed", "plan.json", "0" * 64), ("symlink", "link.json", digest),
                                     ("escaped", "../outside.json", digest)):
                with self.subTest(label), self.assertRaisesRegex(ValueError, "differs from the inspected blob"):
                    check_record_blob(dict(record=name, sha256=sha), tree)
            with self.assertRaises(FileNotFoundError):
                check_record_blob(dict(record="missing.json", sha256=digest), tree)

    def test_measure_gates_records_how_far_the_gates_got(self):
        record = dict(approved=dict(version=1, sha256="approved"), versions=[dict(text="plan")])
        diff = Mock(digest="d")
        diff.empty.return_value = False
        def native(**extra):
            api = {name: Mock() for name in ("require_branch", "require_current_approval", "check_plan", "require_findings",
                                             "require_scope", "require_conformance", "require_approved")}
            api.update(task_diff=Mock(return_value=diff), **extra)
            return api
        request = dict(root="/r", issue=7, record="plan.json")
        for label, api, empty, outcome in (
                ("full", native(), False, dict(approved=True, scope=True, conforms=True, version=1, plan="approved", diff="d")),
                ("empty diff", native(), True, dict(approved=True, scope=True, conforms=True, version=1, plan="approved", diff="d"))):
            with self.subTest(label):
                diff.empty.return_value = empty
                result = dict(approved=False, scope=False, conforms=False)
                measure_gates(api, request, Path("/t"), record, "body", result)
                self.assertEqual(result, outcome)
                self.assertEqual(api["require_scope"].called, not empty)
                api["require_approved"].assert_not_called()
        api = native(require_scope=Mock(side_effect=Refusal(2)))
        diff.empty.return_value = False
        result = dict(approved=False, scope=False, conforms=False)
        with self.assertRaises(Refusal):
            measure_gates(api, request, Path("/t"), record, "body", result)
        self.assertEqual((result["approved"], result["scope"], result["conforms"], result["diff"]), (True, False, False, "d"))
        plain = native()
        del plain["require_current_approval"]
        measure_gates(plain, request, Path("/t"), record, "body", dict(approved=False, scope=False, conforms=False))
        plain["require_approved"].assert_called_once_with(7, record)
        plain["check_plan"].assert_called_once_with(7, "plan", "body", record)
