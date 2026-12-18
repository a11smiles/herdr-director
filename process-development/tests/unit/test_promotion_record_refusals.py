"""promotion_record: refusals when matrix, description, check and merge evidence do not agree."""
import hashlib
import json
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import promotion_record as pr
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.pull_review import ReviewEvidenceChanged

HEAD, BASE = "a" * 40, "b" * 40


class MatrixRecordRefusalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)
        entry = dict(pr=3, issue=8, head=HEAD, added_at="now", added_by_run="build", exemption=None, resolutions=[])
        self.record = dict(train="train/test", head=HEAD, base=BASE, runs=[], matrix=None, dropped=[], included=[entry])
        self.train = dict(pr=17, head=HEAD, base=BASE)

    def prepared(self, result="PASS", timing=True, **extra):
        lines = ["# QA matrix evidence", "", f"PR 17 at head {HEAD}.", f"Matrix from base {BASE}.", "## unit",
                 "- Command: test unit", "- Exit: 0", f"- Result: {result}", "- Output: unit.log"]
        if timing:
            lines += ["## Row timing", "| unit | 2026-12-01T12:00:00+00:00 | 2026-12-01T12:00:03+00:00 | 0 | 0.05 | PASS |"]
        files = {"evidence.md": save_bytes(self.storage, "\n".join(lines).encode()), "unit.log": save_bytes(self.storage, b"log")}
        rows = {"unit": result}
        matrix = save_bytes(self.storage, json.dumps(dict(pr=17, head=HEAD, base=BASE, rows=rows, files=files)).encode())
        return dict(dict(rows=["unit"], matrix=dict(evidence=matrix, rows=rows)), **extra)

    def comparison(self, verdict, failures=False):
        return dict(baseline=dict(evidence=save_bytes(self.storage, canonical(
            dict(trainFailures=failures, rows=[dict(id="unit", verdict=verdict, tests=["t"])])))))

    def test_only_passing_baseline_or_exempt_rows_with_measured_timing_enter_the_final_record(self):
        done = pr.matrix_record(self.record, self.train, self.prepared(), self.storage)
        self.assertEqual((done["matrix"][0]["result"], done["matrix"][0]["seconds"], done["runs"][0]["result"]), ("PASS", 3, "PASS"))
        exempt = pr.matrix_record(self.record, self.train, self.prepared("PASS (EXEMPT: reason)"), self.storage)
        self.assertEqual(exempt["runs"][0]["result"], "PASS with documented exceptions")
        for name, call, text in (
                ("other train", lambda: pr.matrix_record(self.record, dict(self.train, pr=18), self.prepared(), self.storage), "different train"),
                ("rows disagree", lambda: pr.matrix_record(self.record, self.train, dict(self.prepared(), matrix=dict(
                    self.prepared()["matrix"], rows={"unit": "FAIL"})), self.storage), "disagrees with the signed row results"),
                ("no timing", lambda: pr.matrix_record(self.record, self.train, self.prepared(timing=False), self.storage), "timing or command evidence is incomplete"),
                ("train failures", lambda: pr.matrix_record(self.record, self.train, self.prepared(**self.comparison("NEW", True)), self.storage),
                 "new or unsettled matrix failure"),
                ("failing row", lambda: pr.matrix_record(self.record, self.train, self.prepared("FAIL"), self.storage), "failing matrix row"),
                ("unverified bug", lambda: pr.matrix_record(self.record, self.train, self.prepared(
                    "FAIL", **self.comparison("BASELINE"), bugs=save_bytes(self.storage, canonical(dict(verified=False, bugs={"t": 5})))),
                    self.storage), "lacks a verified Bug"),
                ("bug number", lambda: pr.matrix_record(self.record, self.train, self.prepared(
                    "FAIL", **self.comparison("BASELINE"), bugs=save_bytes(self.storage, canonical(dict(verified=True, bugs={"t": 0})))),
                    self.storage), "lacks a verified Bug")):
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                call()


class FinalDescriptionRefusalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)
        self.block = json.dumps(dict(prs=[dict(pr=3, head=HEAD)]))
        self.body = "Owner preamble\n## Included PRs\n\nold\n<!-- train-metadata:\n" + self.block + "\n-->\n"
        entry = dict(pr=3, issue=8, head=HEAD, added_at="now", added_by_run="build", exemption=None, resolutions=[])
        self.record = dict(train="train/test", head=HEAD, base=BASE, runs=[], matrix=None, dropped=[], included=[entry])
        self.binding = dict(slug="o/r", branch="main", root=str(self.storage), project=dict(train=dict(branchPrefix="train/")))

    def describe(self, body=None, record=None, prepared=None, hosted_body=None):
        body = self.body if body is None else body
        repo = {"full_name": "o/r"}
        read = Mock(return_value=dict(number=17, state="open", draft=True, title="t", body=hosted_body or body,
                                      base=dict(repo=repo, ref="main"), head=dict(repo=repo, ref="train/test", sha=HEAD)))
        train = dict(pr=17, head=HEAD, base=BASE, body=hashlib.sha256(body.encode()).hexdigest())
        with patch.object(pr, "matrix_record", return_value=dict(self.record, matrix=[], included=self.record["included"])):
            return pr.final_description(self.binding, dict(train=train, branch="train/test"), prepared or {}, self.storage,
                                        record or self.record, read=read)

    def test_the_description_is_refused_when_its_body_metadata_or_findings_do_not_match(self):
        self.assertEqual(self.describe()["title"], "[train] test: 1 PRs")
        with self.assertRaisesRegex(ReviewEvidenceChanged, "body changed before preparing"):
            self.describe(hosted_body=self.body + "edited")
        other = dict(self.record, included=[dict(self.record["included"][0], head="c" * 40)])
        with self.assertRaisesRegex(Refused, "does not cover the included heads"):
            self.describe(record=other)
        with self.assertRaisesRegex(Refused, "does not cover the included heads"):
            self.describe(body="no metadata here\n")
        wrong = save_bytes(self.storage, canonical(dict(prs=[])))
        with self.assertRaisesRegex(Refused, "missing its verified principal findings"):
            self.describe(prepared=dict(principal=True, principalReport=dict(metadata=wrong)))

    def test_a_train_metadata_block_that_pushes_the_description_past_the_hosted_limit_is_refused(self):
        # train-record fit() bounds the rendered record at 60000 characters, but the verified metadata block is
        # appended afterwards, so the hosted size limit can still be exceeded only by the block itself.
        big = json.dumps(dict(prs=[dict(pr=3, head=HEAD, note="x" * 70000)]))
        body = "Owner preamble\n## Included PRs\n\nold\n<!-- train-metadata:\n" + big + "\n-->\n"
        with self.assertRaisesRegex(Refused, "exceeds the hosted size limit"):
            self.describe(body=body)
        small = json.dumps(dict(prs=[dict(pr=3, head=HEAD, note="x" * 5000)]))
        body = "Owner preamble\n## Included PRs\n\nold\n<!-- train-metadata:\n" + small + "\n-->\n"
        self.assertLess(len(self.describe(body=body)["title"]), 100)

    def test_publication_refuses_unreviewed_predecessors_failed_edits_and_unconfirmed_readback(self):
        old, new = "old body", "new body"
        intent = dict(publication=dict(pr=17, branch="train/test", head=HEAD), title="new",
                      previous=hashlib.sha256(old.encode()).hexdigest(), body=save_bytes(self.storage, new.encode()))
        def publish(run, *, title, body):
            def read(args):
                return dict(number=17, state="open", draft=True, title=title, base=dict(repo={"full_name": "o/r"}, ref="main"),
                            head=dict(repo={"full_name": "o/r"}, ref="train/test", sha=HEAD), body=body)
            return pr.publish_final_description(dict(slug="o/r", branch="main", root="/r"), intent, self.storage, 3, read=read, run=run)
        run = Mock(return_value=Mock(returncode=0))
        with self.assertRaisesRegex(ReviewEvidenceChanged, "unreviewed train changes predate"):
            publish(run, title="new", body="someone else")
        run.assert_not_called()
        with self.assertRaisesRegex(Refused, "publication needs readback"):
            publish(Mock(return_value=Mock(returncode=1)), title="old", body=old)
        with self.assertRaisesRegex(ReviewEvidenceChanged, "changed during final publication"):
            publish(run, title="old", body=old)
        self.assertEqual(run.call_args.args[0][:4], ["gh", "api", "--method", "PATCH"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), dict(title="new", body=new))
        self.assertEqual(publish(Mock(), title="new", body=new), intent["body"])


class HostedCheckTests(unittest.TestCase):
    TRAIN = dict(pr=17, head=HEAD, base=BASE, body="c" * 64)

    def gate(self, **overrides):
        real = pr.runpy.run_path(str(Path(pr.__file__).resolve().parents[1] / "scripts/qa-gate-check.py"))
        real.update(overrides)
        return real

    def checks(self, rows, *, project=None, gate=None, member=False, code=0):
        reply = Mock(returncode=code, stdout=json.dumps(rows))
        binding = dict(slug="o/r", project=project or {})
        with patch.object(pr.runpy, "run_path", return_value=gate or self.gate()):
            return pr.current_train_checks(binding, self.TRAIN, Mock(return_value=reply), member=member)

    def test_scanning_exceptions_member_rows_and_pending_scans_decide_whether_the_checks_pass(self):
        scanning = dict(matrix=[dict(id="codeql")])
        billed = dict(scanning, codeScanningBillingException=True)
        fail = [dict(name="Analyze (python)", bucket="fail"), dict(name="validate", bucket="pass")]
        waived = Mock(return_value={"Analyze (python)"})
        self.assertTrue(self.checks(fail, project=billed, gate=self.gate(billing_disabled=waived, scanning_problems=Mock(return_value=[]))))
        self.assertEqual(waived.call_args.args[:3], ("o/r", HEAD, {"Analyze (python)"}))
        with self.assertRaisesRegex(pr.TrainRejected, "failed hosted checks: Analyze"):
            self.checks(fail, project=scanning, gate=self.gate(scanning_problems=Mock(return_value=[])))
        passing = [dict(name="Analyze (python)", bucket="pass")]
        self.assertFalse(self.checks(passing, project=scanning, gate=self.gate(scanning_problems=Mock(return_value=["pending"]))))
        clean = Mock(return_value=[])
        self.assertTrue(self.checks(passing, project=scanning, gate=self.gate(scanning_problems=clean)))
        self.assertEqual(clean.call_args.kwargs, dict(threads=False))
        self.assertFalse(self.checks(passing, code=4))
        self.assertFalse(pr.current_train_checks(dict(slug="o/r", project={}), self.TRAIN, Mock(return_value=Mock(returncode=0, stdout=" "))))
        link = lambda run: f"https://github.com/o/r/actions/runs/{run}/job/9"
        rows = [dict(name="train", bucket="fail", workflow="trusted-train", link=link(5)),
                dict(name="other", bucket="pass", workflow="trusted-train", link=link(6)),
                dict(name="unit", bucket="pass", workflow="ci", link="")]
        paths = {"5": ".github/workflows/trusted-train.yml", "6": ".github/workflows/other.yml"}
        read = Mock(side_effect=lambda args: dict(path=paths[args[1].rsplit("/", 1)[1]]))
        kept = pr.member_check_rows("o/r", rows, read=read)
        self.assertEqual([r["name"] for r in kept], ["other", "unit"])
        self.assertEqual(read.call_count, 2)

    def test_the_metadata_receipt_needs_a_completed_successful_run_and_its_named_job(self):
        run = dict(event="pull_request_target", path=".github/workflows/trusted-train.yml", display_title="trusted-train-17",
                   head_repository=dict(full_name="O/R"), run_number=3, run_attempt=1, created_at="2026-12-04T18:00:00Z",
                   status="completed", conclusion="success", id=70)
        receipt = "train-17-" + BASE + "-" + HEAD + "-" + "c" * 64
        jobs = dict(jobs=[dict(name=receipt, status="completed", conclusion="success")])
        def check(runs, changed="2026-12-04T17:00:00Z", jobs=jobs, pages=None):
            calls = []
            def read(args):
                calls.append(args[1])
                if "/jobs" in args[1]:
                    return jobs
                return dict(workflow_runs=(pages or [runs])[min(len(calls) - 1, len(pages or [runs]) - 1)])
            return pr.train_metadata_check_passed("o/r", "train/x", self.TRAIN, changed, read=read), calls
        self.assertEqual(check([run])[0], True)
        self.assertFalse(pr.train_metadata_check_passed("o/r", "train/x", self.TRAIN, None, read=Mock()))
        self.assertFalse(check([])[0])
        self.assertFalse(check([dict(run, display_title="trusted-train-18")])[0])
        self.assertFalse(check([dict(run, created_at="2026-12-04T16:00:00Z")])[0])
        for change in (dict(status="queued"), dict(conclusion="failure")):
            self.assertFalse(check([dict(run, **change)])[0])
        self.assertFalse(check([run], jobs=dict(jobs=[dict(name=receipt, status="completed", conclusion="failure")]))[0])
        newest = [dict(run, run_number=2), dict(run, run_number=4, conclusion="failure")]
        self.assertFalse(check(newest)[0])
        full = [dict(run, run_number=n, id=n) for n in range(100)]
        found, calls = check(None, pages=[full, [dict(run, run_number=200, id=71)]])
        self.assertTrue(found)
        self.assertEqual(sum("/jobs" not in c for c in calls), 2)


class PromoteVerifiedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)
        self.body = "verified build"
        digest = hashlib.sha256(self.body.encode()).hexdigest()
        self.train = dict(pr=4, head=HEAD, base=BASE, body=digest)
        self.packet = dict(self.train, report=dict(exit=0))
        self.binding = dict(slug="o/r", branch="main", root=str(self.storage))
        self.pull = dict(state="OPEN", base="main", headBranch="train/test", body=self.body, unresolved=[], draft=False,
                         mergeState="CLEAN", mergeable="MERGEABLE", readyAt="2026-12-04T17:07:05Z", lastEditedAt="2026-12-04T17:00:00Z")
        self.merged = dict(pr=4, train="train/test", exit=0, verified_merge="c" * 40)

    def promote(self, *, pull=None, base=BASE, packet=None, report=None, reply=None):
        evidence = dict(verifiedProvenance=save_bytes(self.storage, canonical(packet or self.packet)),
                        provenanceReport=report or dict(body=self.train["body"]))
        reply = reply or Mock(returncode=0, stdout=json.dumps(self.merged), stderr="")
        run = Mock(return_value=reply)
        with patch.object(pr, "review_checkout", return_value=nullcontext(self.binding)), patch.object(pr, "git", return_value=base), \
                patch.object(pr, "inspect_pull", return_value=dict(self.pull, **(pull or {}))), \
                patch.object(pr, "current_train_checks", return_value=True), \
                patch.object(pr, "train_metadata_check_passed", return_value=True) as hosted:
            result = pr.promote_verified(self.binding, dict(branch="train/test", train=self.train), evidence, self.storage, 3, run=run)
        self.run, self.hosted = run, hosted
        return result

    def test_the_merge_writer_runs_only_for_the_exact_verified_unconflicted_train_and_must_confirm_it(self):
        self.assertEqual(self.promote(), self.merged)
        self.assertEqual(self.run.call_args.args[0][1:], ["4", "--json", "--verified-body=" + self.train["body"]])
        self.assertEqual(self.hosted.call_args.args[3], "2026-12-04T17:07:05Z")
        refused = (
            ("base moved", dict(base="d" * 40), ReviewEvidenceChanged, "default branch advanced"),
            ("conflicting", dict(pull=dict(mergeable="CONFLICTING")), pr.TrainRejected, "conflicts with the default branch"),
            ("closed", dict(pull=dict(state="CLOSED")), ReviewEvidenceChanged, "hosted train changed"),
            ("writer failed", dict(reply=Mock(returncode=3, stdout="o", stderr="e")), Refused, r"hosted reconciliation \(exit 3, log"),
            ("wrong pr", dict(reply=Mock(returncode=0, stdout=json.dumps(dict(self.merged, pr=5)))), Refused, "did not confirm"))
        for name, options, error, text in refused:
            with self.subTest(name), self.assertRaisesRegex(error, text):
                self.promote(**options)
        for name, pull in (("not yet ready", dict(readyAt=None, lastEditedAt=None)), ("not clean", dict(mergeState="BLOCKED"))):
            with self.subTest(name):
                self.assertIsNone(self.promote(pull=pull))
        self.assertIsNone(self.promote(pull=dict(mergeState="UNSTABLE", readyAt=None)))

    def test_the_final_provenance_must_be_the_clean_report_of_this_exact_train(self):
        evidence = lambda packet, report: dict(verifiedProvenance=save_bytes(self.storage, canonical(packet)),
                                               provenanceReport=report)
        pr.require_verified_provenance(self.train, evidence(self.packet, dict(body=self.train["body"])), self.storage)
        for name, packet, report in (("other head", dict(self.packet, head="c" * 40), dict(body=self.train["body"])),
                                     ("other pr", dict(self.packet, pr=5), dict(body=self.train["body"])),
                                     ("other body", dict(self.packet, body="0" * 64), dict(body=self.train["body"])),
                                     ("failed provenance", dict(self.packet, report=dict(exit=1)), dict(body=self.train["body"])),
                                     ("other report body", self.packet, dict(body="0" * 64))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "differs from the train at merge time"):
                pr.require_verified_provenance(self.train, evidence(packet, report), self.storage)

    def test_the_hosted_train_must_be_the_open_unedited_unconflicted_pull_the_review_saw(self):
        def inspect(**change):
            with patch.object(pr, "inspect_pull", return_value=dict(self.pull, **change)):
                return pr.inspect_open_train(self.binding, "train/test", self.train)
        self.assertEqual(inspect()["mergeState"], "CLEAN")
        for name, change, error, text in (
                ("closed", dict(state="CLOSED"), ReviewEvidenceChanged, "hosted train changed"),
                ("other base", dict(base="trunk"), ReviewEvidenceChanged, "hosted train changed"),
                ("other branch", dict(headBranch="train/other"), ReviewEvidenceChanged, "hosted train changed"),
                ("edited body", dict(body="edited"), ReviewEvidenceChanged, "hosted train changed"),
                ("conflicting", dict(mergeable="CONFLICTING"), pr.TrainRejected, "conflicts with the default branch"),
                ("dirty", dict(mergeState="DIRTY"), pr.TrainRejected, "conflicts with the default branch")):
            with self.subTest(name), self.assertRaisesRegex(error, text):
                inspect(**change)
        # A review thread never rejects the train: the inspection only names the ones the backlog does not hold yet.
        threads = [dict(thread="recorded"), dict(thread="new")]
        with patch.object(pr, "inspect_pull", return_value=dict(self.pull, unresolved=threads)):
            self.assertEqual(pr.inspect_open_train(self.binding, "train/test", self.train)["uncarried"], ["recorded", "new"])
            self.assertEqual(pr.inspect_open_train(self.binding, "train/test", self.train, ["recorded"])["uncarried"], ["new"])

    def test_the_merge_writer_reply_must_name_this_train_and_a_verified_merge(self):
        observation = dict(branch="train/test", train=self.train)
        reply = lambda **change: Mock(returncode=0, stdout=json.dumps(dict(self.merged, **change)), stderr="")
        self.assertEqual(pr.confirm_merge(reply(), self.storage, self.train, observation), self.merged)
        for name, change in (("pr", dict(pr=5)), ("train", dict(train="x")), ("exit", dict(exit=1)),
                             ("unverified", dict(verified_merge=""))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "did not confirm"):
                pr.confirm_merge(reply(**change), self.storage, self.train, observation)
        failed = Mock(returncode=3, stdout="out", stderr="err")
        with self.assertRaisesRegex(Refused, r"hosted reconciliation \(exit 3, log"):
            pr.confirm_merge(failed, self.storage, self.train, observation)
