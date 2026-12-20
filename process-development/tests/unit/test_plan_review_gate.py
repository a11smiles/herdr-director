import json
import os
import subprocess
from unittest.mock import patch

from test_plan_review_commands import BRANCH, PLAN, PLAN_TWO, PlanReviewHarness


class PlanReviewGateTests(PlanReviewHarness):
    def approve(self):
        self.assertEqual(self.main("submit", "3", self.plan())[0], 0)

    def record_file(self):
        return self.root / ".process-records/plans" / (BRANCH + ".json")

    def edit_record(self, change):
        value = json.loads(self.record_file().read_text())
        change(value)
        self.record_file().write_text(json.dumps(value))

    def test_the_gate_names_the_missing_step_for_each_state_of_the_record(self):
        code, _, err = self.main("gate", "3")
        self.assertEqual(code, 2)
        self.assertIn("craft a plan and submit it (no record at", err)
        self.verdicts[:] = ["VERDICT: REJECTED\nno\n"]
        self.main("submit", "3", self.plan())
        self.assertIn("Codex approval (version 1 was rejected; revise the plan)", self.main("gate", "3")[2])
        self.verdicts[:] = ["VERDICT: APPROVED\n"]
        self.main("revise", "3", self.plan(PLAN_TWO))
        self.edit_record(lambda v: v.update(approved=None))
        self.assertIn("Codex approval (run plan-review store)", self.main("gate", "3")[2])
        self.edit_record(lambda v: v["versions"][1]["reviews"].clear())
        self.assertIn("submit (Codex has not reviewed version 2)", self.main("gate", "3")[2])
        self.edit_record(lambda v: v.update(versions=[]))
        self.assertIn("submit (the record has no version)", self.main("gate", "3")[2])

    def test_the_gate_refuses_another_branch_and_a_plan_changed_after_its_approval(self):
        self.approve()
        self.git("checkout", "-q", "-b", "issue-9-other")
        code, _, err = self.main("gate", "3")
        self.assertEqual(code, 2)
        self.assertIn("its branch %s is not the current branch issue-9-other" % BRANCH, err)
        self.git("checkout", "-q", BRANCH)
        self.git("checkout", "-q", "--detach")
        self.assertIn("a detached HEAD", self.main("gate", "3")[2])
        self.git("checkout", "-q", BRANCH)
        self.edit_record(lambda v: v["versions"].append(dict(v["versions"][0], version=2, reviews=[])))
        code, _, err = self.main("gate", "3")
        self.assertEqual(code, 2)
        self.assertIn("recorded Director recovery decision (version 2 changed the plan after version 1 was approved)", err)

    def test_a_retained_director_recovery_keeps_an_earlier_approval_in_force(self):
        self.approve()
        self.edit_record(lambda v: v["versions"].append(dict(v["versions"][0], version=2, reviews=[])))
        record = json.loads(self.record_file().read_text())
        scope = {key: record[key] for key in ("issue", "branch", "criteria", "versions", "approved")}
        import hashlib
        digest = hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                           allow_nan=False).encode()).hexdigest()
        row = {"history": digest, "issue": 3, "retain": record["approved"]["sha256"], "criteria": ["Keep the value"]}
        original = self.broker
        def recovery(arguments, **kwargs):
            if arguments[0] == "plan-recovery":
                self.assertIn(digest, arguments)
                return subprocess.CompletedProcess([], 0, json.dumps(row), "")
            return original(arguments, **kwargs)
        self.p["main"].__globals__["protected_process"] = recovery
        code, out, _ = self.main("gate", "3")
        self.assertEqual((code, json.loads(out)["version"]), (0, 1))
        row["criteria"] = ["Another"]
        self.assertEqual(self.main("gate", "3")[0], 2)

    def test_changed_files_must_be_inside_the_approved_scope_and_conform_to_the_plan(self):
        self.approve()
        (self.root / "other.py").write_text("x\n")
        code, _, err = self.main("gate", "3")
        self.assertEqual(code, 2)
        self.assertIn("adds work outside the approved plan (version 1): other.py (not in scope)", err)
        (self.root / "other.py").unlink()
        (self.root / "a.py").write_text("changed\n")
        code, _, err = self.main("gate", "3")
        self.assertIn("missing step: Codex conformance review of the diff (run plan-review conform 3)", err)
        self.verdicts[:] = ["CONFORMANCE: DEVIATES\nremove the cache\nextra\n"]
        code, out, err = self.main("conform", "3")
        self.assertEqual((code, json.loads(out)["result"]), (2, "deviates"))
        self.assertIn("the diff deviates from the approved plan (version 1):\nremove the cache\nextra", err)
        code, _, err = self.main("gate", "3")
        self.assertIn("deviates from the approved plan (version 1): remove the cache", err)
        (self.root / "a.py").write_text("conforming\n")
        self.verdicts[:] = ["CONFORMANCE: CONFORMS\n"]
        code, out, _ = self.main("conform", "3")
        self.assertEqual((code, json.loads(out)["result"]), (0, "conforms"))
        self.assertEqual(self.main("conform", "3")[0], 0)  # the recorded answer for this exact diff is reused
        self.assertEqual(len(self.record()["conformance"]), 2)
        self.assertEqual(self.main("gate", "3")[0], 0)

    def test_a_start_counts_carried_files_as_planned_and_leaves_earlier_work_to_the_review_of_its_head(self):
        self.approve()
        (self.root / "other.py").write_text("x\n")
        (self.root / "a.py").write_text("changed\n")
        self.assertIn("other.py (not in scope)", self.main("gate", "3", "--for-start")[2])
        self.edit_record(lambda record: record.update(carriedScope=dict(files=["other.py"], receipt="rc", reason="earlier")))
        code, out, err = self.main("gate", "3", "--for-start")
        self.assertEqual((code, json.loads(out)["result"]), (0, "approved"), err)
        self.assertIn("other.py (not in scope)", self.main("gate", "3")[2],
                      "only the start gate, whose record the process wrote, reads the carried list")
        self.edit_record(lambda record: record.pop("carriedScope"))
        (self.root / "other.py").unlink()
        self.assertIn("missing step: Codex conformance review of the diff", self.main("gate", "3")[2],
                      "outside a start the diff still needs its conformance answer")
        (self.root / "other.py").write_text("x\n")
        self.edit_record(lambda record: record.update(carriedScope=dict(files=["other.py"], receipt="rc", reason="earlier")))
        (self.root / "third.py").write_text("x\n")
        self.assertIn("third.py (not in scope)", self.main("gate", "3", "--for-start")[2])

    def test_a_start_that_resumes_delivered_work_names_the_files_outside_the_scope_and_the_head_is_still_judged_in_full(self):
        self.approve()
        (self.root / "other.py").write_text("x\n")
        (self.root / "a.py").write_text("changed\n")
        self.assertIn("other.py (not in scope)", self.main("gate", "3", "--for-start")[2], "a fresh start stays strict")
        self.edit_record(lambda record: record.update(resumedStart=dict(receipt="rc", reason="delivered")))
        code, out, err = self.main("gate", "3", "--for-start")
        self.assertEqual((code, json.loads(out)["result"], json.loads(out)["remove"]), (0, "approved", ["other.py"]), err)
        self.assertIn("other.py (not in scope)", self.main("gate", "3")[2], "the handed back head is refused for it")
        self.assertIn("other.py (not in scope)", self.main("conform", "3")[2])

    def test_conform_with_no_changes_or_no_answer_records_nothing_to_judge(self):
        self.approve()
        code, out, _ = self.main("conform", "3")
        self.assertEqual((code, json.loads(out)["result"]), (0, "none"))
        (self.root / "a.py").write_text("changed\n")
        self.verdicts[:] = ["gibberish"]
        self.assertEqual(self.main("conform", "3")[0], 4)
        self.assertNotIn("conformance", self.record())
        self.edit_record(lambda v: v.update(conformance=[{"diffSha256": "a" * 64, "approvedVersion": 1, "result": "unavailable",
                                                          "reviewer": "c", "reviewerVersion": "m", "at": "t", "reason": "down"}]))
        self.assertIn("missing step: Codex conformance review", self.main("gate", "3")[2])
        self.verdicts[:] = ["still gibberish"]
        self.assertEqual(self.main("conform", "3", "--timeout", "5")[0], 4)
        self.assertEqual(len(self.record()["conformance"]), 1)

    def test_the_diff_covers_untracked_files_and_links_but_not_the_plan_record(self):
        self.approve()
        diff = self.p["task_diff"](str(self.root), ".process-records/plans/%s.json" % BRANCH)
        self.assertTrue(diff.empty())
        (self.root / "new.py").write_text("n\n")
        os.symlink("a.py", self.root / "link.py")
        diff = self.p["task_diff"](str(self.root), ".process-records/plans/%s.json" % BRANCH)
        self.assertEqual(diff.paths, {"new.py", "link.py"})
        self.assertIn("--- untracked file link.py\na.py", diff.text())
        self.assertEqual(diff.digest, self.p["task_diff"](str(self.root), ".process-records/plans/%s.json" % BRANCH).digest)
        with self.assertRaisesRegex(self.p["Refused"], "can't read the untracked file nope"):
            self.p["untracked_bytes"](str(self.root), "nope")

    def test_the_ruling_file_is_the_one_project_json_names_and_an_unsafe_name_is_refused(self):
        rulings = self.p["review_dispositions"]
        (self.root / "docs").mkdir(exist_ok=True)
        (self.root / ".process/project").mkdir(parents=True, exist_ok=True)
        (self.root / "docs/rulings.json").write_text('{"3": 2}')
        (self.root / ".process/project/review-dispositions.json").write_text('{"3": 9}')
        for name, expected in (("docs/rulings.json", {"3": 2}), (None, {"3": 9}), ("/abs.json", "relative path"),
                               ("../up.json", "relative path"), ("a//b.json", "relative path"), (5, "relative path")):
            with self.subTest(name=name):
                review = {} if name is None else {"dispositionsFile": name}
                (self.root / ".process/project.json").write_text(json.dumps({"review": review}))
                self.git("add", "-A")
                self.git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-qm", "name")
                self.git("update-ref", "refs/remotes/origin/main", "HEAD")
                if isinstance(expected, dict):
                    self.assertEqual(rulings(str(self.root)), expected)
                else:
                    with self.assertRaisesRegex(self.p["Refused"], expected):
                        rulings(str(self.root))

    def test_every_project_ruling_must_be_a_regular_file_of_issue_to_version_numbers(self):
        rulings = self.p["review_dispositions"]
        self.assertEqual(rulings(str(self.root)), {})
        for text, expected in (('{"3": 2}', {"3": 2}), ('{"x": 2}', "cannot verify"), ('{"3": 0}', "cannot verify"),
                               ('[1]', "cannot verify"), ('{"3": true}', "cannot verify")):
            with self.subTest(text=text):
                (self.root / ".process/project").mkdir(parents=True, exist_ok=True)
                (self.root / ".process/project/review-dispositions.json").write_text(text)
                self.git("add", "-A")
                self.git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-qm", "ruling")
                self.git("update-ref", "refs/remotes/origin/main", "HEAD")
                if isinstance(expected, dict):
                    self.assertEqual(rulings(str(self.root)), expected)
                else:
                    with self.assertRaisesRegex(self.p["Refused"], expected):
                        rulings(str(self.root))
        os.chmod(self.root / ".process/project/review-dispositions.json", 0o755)
        self.git("add", "-A")
        self.git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-qm", "mode")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        with self.assertRaisesRegex(self.p["Refused"], "regular project file"):
            rulings(str(self.root))
