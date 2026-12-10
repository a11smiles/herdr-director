import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
BODY = "### Acceptance criteria\n- [ ] 1. Keep the value\n"
PLAN = "## Criterion 1\n> Keep the value\nKeep it by copying.\n## Scope\n- `a.py`\n"
PLAN_TWO = PLAN.replace("copying", "caching")
BRANCH = "issue-3-do-the-thing"


class PlanReviewHarness(unittest.TestCase):
    """A git work tree on an issue branch, a fake gh and a fake review broker around the real plan_review.py."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git("init", "-qb", "main")
        (self.root / ".process").mkdir()
        (self.root / ".process/project.json").write_text(json.dumps(
            {"repository": {"slug": "example/project"}, "review": {"queue": {"escalationAuthors": ["Bot"],
                                                                            "needsReviewStatus": "Needs Review"}}}))
        (self.root / "a.py").write_text("base\n")
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "Baseline")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-qb", BRANCH)
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)
        self.p = runpy.run_path(str(SCRIPTS / "plan_review.py"))
        self.verdicts = ["VERDICT: APPROVED\nfine\n"]
        self.comments, self.tools, self.permits = [], [], []
        self.broker_down, self.permit_ok = False, False
        self.p["main"].__globals__.update(fetch_issue=lambda root, number: ("Do the thing", BODY),
                                          protected_process=self.broker, run_tool=self.tool)
        self.plan_file = self.root.parent / (self.root.name + "-plan.md")
        self.addCleanup(lambda: self.plan_file.unlink(missing_ok=True))

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True, text=True).stdout

    def broker(self, arguments, **kwargs):
        if self.broker_down:
            return subprocess.CompletedProcess([], 1, "", "broker is down\n")
        packet = json.loads(kwargs["input"])
        if arguments[0] == "consume-review-permit":
            self.permits.append(packet)
            if not self.permit_ok:
                return subprocess.CompletedProcess([], 1, "", "no permit")
            return subprocess.CompletedProcess([], 0, json.dumps({"status": "eligible" if packet["phase"] == "inspect" else "checked"}), "")
        if arguments[0] == "plan-recovery":
            return subprocess.CompletedProcess([], 1, "", "")
        text = self.verdicts.pop(0)
        return subprocess.CompletedProcess([], 0, json.dumps({
            "subject": packet["subject"], "receipt": hashlib.sha256(text.encode()).hexdigest(), "state": "settled",
            "text": text, "actor": {"harness": "codex", "model": "gpt"}}), "")

    def tool(self, argv, cwd=None, input=None):
        if argv[0] == "git":
            return subprocess.run(argv, cwd=cwd, input=input, capture_output=True, text=True, check=True).stdout
        self.tools.append(argv)
        if argv[:3] == ["gh", "api", "user"]:
            return "bot\n"
        if "--paginate" in argv:
            return "\n".join(json.dumps(c) for c in self.comments)
        if "POST" in argv:
            self.comments.append({"id": 100 + len(self.comments), "body": json.loads(input)["body"], "user": {"login": "Bot"}})
        return ""

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.p["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def plan(self, text=PLAN):
        self.plan_file.write_text(text)
        return str(self.plan_file)

    def record(self):
        return json.loads((self.root / ".process-records/plans" / (BRANCH + ".json")).read_text())


class PlanReviewCommandTests(PlanReviewHarness):
    def test_unknown_commands_and_bad_arguments_print_usage_with_exit_one(self):
        for argv in ([], ["nope"], ["path"], ["path", "x"], ["submit", "3"], ["gate", "3", "4"], ["finding", "3", "qa"]):
            with self.subTest(argv=argv):
                code, out, err = self.main(*argv)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("usage: plan-review", err)

    def test_path_and_check_report_the_record_location_and_the_plan_coverage(self):
        code, out, _ = self.main("path", "3")
        self.assertEqual((code, out.strip()), (0, str(self.root / ".process-records/plans" / (BRANCH + ".json"))))
        code, out, _ = self.main("check", "3", self.plan())
        self.assertEqual((code, out), (0, "plan covers every acceptance criterion of issue 3\n"))
        code, _, err = self.main("check", "3", self.plan("## Criterion 1\nnothing\n"))
        self.assertEqual((code, err), (2, "Missing criteria: 1\n"))
        code, _, err = self.main("check", "3", str(self.root / "absent.md"))
        self.assertEqual(code, 2)
        self.assertIn("can't read the plan", err)

    def test_an_approved_plan_is_recorded_stored_and_passes_the_start_gate_with_its_criteria(self):
        code, out, _ = self.main("submit", "3", self.plan())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"issue": 3, "version": 1, "result": "approved",
                                           "record": str(self.root / ".process-records/plans" / (BRANCH + ".json"))})
        stored = self.record()
        self.assertEqual((stored["approved"]["version"], stored["approved"]["reviewer"], stored["versions"][0]["text"]),
                         (1, "codex", PLAN))
        code, _, err = self.main("submit", "3", self.plan())
        self.assertEqual(code, 5)
        self.assertIn("correct the observed failure within the approved scope", err)
        code, out, _ = self.main("store", "3")
        self.assertEqual((code, json.loads(out)["version"]), (0, 1))
        code, out, _ = self.main("gate", "3")
        self.assertEqual((code, json.loads(out)), (0, {"issue": 3, "version": 1, "result": "approved"}))
        receipt = json.loads(self.main("gate", "3", "--for-start")[1])
        self.assertEqual(receipt["criteria"], [{"number": 1, "text": "Keep the value"}])

    def test_a_rejected_plan_needs_a_changed_revision_and_two_rejections_escalate_to_the_director(self):
        self.verdicts[:] = ["VERDICT: REJECTED\nmissing steps\n", "VERDICT: REJECTED\nstill missing\n", "VERDICT: REJECTED\nno\n"]
        self.assertEqual(self.main("submit", "3", self.plan())[0], 0)
        code, _, err = self.main("submit", "3", self.plan(PLAN_TWO))
        self.assertEqual(code, 2)
        self.assertIn("use revise", err)
        code, _, err = self.main("revise", "3", self.plan())
        self.assertEqual(code, 2)
        self.assertIn("must differ", err)
        code, out, err = self.main("revise", "3", self.plan(PLAN_TWO))
        self.assertEqual((code, json.loads(out)["result"]), (5, "rejected"))
        self.assertIn("2 rejected plans; escalated to the Director (Status Needs Review)", err)
        self.assertEqual(len(self.comments), 1)
        self.assertIn("<!-- plan-review-escalation: #3 -->", self.comments[0]["body"])
        self.assertIn("> still missing", self.comments[0]["body"])
        self.assertEqual(self.tools[-1][1:], ["3", "Needs Review"])
        self.assertEqual(self.record()["versions"][1]["reviews"][0]["result"], "rejected")
        # A later attempt keeps one comment and sets the Status again, before any review.
        self.verdicts[:] = []
        code, _, err = self.main("revise", "3", self.plan(PLAN_TWO + "more\n"))
        self.assertEqual(code, 5)
        self.assertEqual(len(self.comments), 1)
        self.assertEqual(self.tools[-1][1:], ["3", "Needs Review"])

    def test_a_reviewer_that_cannot_answer_records_nothing_and_a_later_submit_succeeds(self):
        self.broker_down = True
        code, out, err = self.main("submit", "3", self.plan())
        self.assertEqual((code, out), (5, ""))
        self.assertIn("broker is down", err)
        self.assertFalse((self.root / ".process-records").exists())
        self.broker_down = False
        self.verdicts[:] = ["no verdict here"]
        code, out, err = self.main("submit", "3", self.plan())
        self.assertEqual(code, 4)
        self.assertIn("managed review unavailable: no valid verdict line", err)
        self.assertFalse((self.root / ".process-records").exists())
        self.verdicts[:] = ["VERDICT: APPROVED\n"]
        self.assertEqual(self.main("submit", "3", self.plan())[0], 0)
        self.assertEqual(len(self.record()["versions"]), 1)

    def test_a_recorded_approval_is_not_reviewed_again_and_a_changed_plan_needs_a_director_decision(self):
        self.main("submit", "3", self.plan())
        code, _, err = self.main("revise", "3", self.plan(PLAN_TWO))
        self.assertEqual(code, 5)
        self.assertIn("correct the observed failure within the approved scope", err)

    def test_findings_are_recorded_once_and_a_plan_made_after_them_must_answer_each(self):
        self.verdicts[:] = ["VERDICT: REJECTED\nno\n", "VERDICT: APPROVED\n"]
        self.main("submit", "3", self.plan())
        finding = self.root.parent / (self.root.name + "-finding.md")
        self.addCleanup(lambda: finding.unlink(missing_ok=True))
        finding.write_text("The value is lost\n")
        code, out, _ = self.main("finding", "3", "qa", "f-1", str(finding))
        self.assertEqual((code, json.loads(out)["afterVersion"]), (0, 1))
        self.assertEqual(self.record()["findings"][0]["id"], "f-1")
        code, _, err = self.main("finding", "3", "qa", "f-1", str(finding))
        self.assertEqual((code, err), (2, "plan-review: finding f-1 is already recorded\n"))
        self.assertIn("is not a finding kind", self.main("finding", "3", "other", "f-2", str(finding))[2])
        self.assertIn("is not a finding id", self.main("finding", "3", "qa", "-bad", str(finding))[2])
        finding.write_text("  \n")
        self.assertIn("is empty", self.main("finding", "3", "qa", "f-2", str(finding))[2])
        code, _, err = self.main("revise", "3", self.plan(PLAN_TWO))
        self.assertEqual((code, err), (2, "Missing findings: f-1\n"))
        answered = PLAN_TWO + "## Finding f-1\nThe value is lost\nWe keep it by copying.\n"
        self.assertEqual(self.main("revise", "3", self.plan(answered))[0], 0)
        self.assertEqual(self.main("gate", "3")[0], 0)
