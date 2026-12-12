import hashlib
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from test_plan_review_commands import BRANCH, PLAN, PLAN_TWO, PlanReviewHarness

RECEIPT = "d" * 64


def reply(subject, state="settled", text="VERDICT: APPROVED\n", receipt=RECEIPT, harness="claude", model="m"):
    value = {"subject": subject, "receipt": receipt, "state": state, "actor": {"harness": harness, "model": model}}
    if text is not None:
        value["text"] = text
    return subprocess.CompletedProcess([], 0, json.dumps(value), "")


class PlanReviewBrokerTests(PlanReviewHarness):
    SUBJECT = {"issue": 3, "operation": "submit", "version": 0, "candidate": "c", "head": "h"}

    def review(self, replies, timeout=5, parser=None):
        queue, packets = list(replies), []
        def process(arguments, **kwargs):
            packets.append((arguments, json.loads(kwargs["input"])))
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        with patch.dict(self.p["main"].__globals__, protected_process=process), \
                patch("time.sleep") as sleep:
            try:
                result = self.p["isolated_review"](str(self.root), self.SUBJECT, "plan", timeout, parser or self.p["parse_verdict"])
            except self.p["Refused"] as refusal:
                result = refusal
        return result, packets, sleep

    def test_a_settled_receipt_becomes_a_review_with_its_actor_and_text(self):
        result, packets, _ = self.review([reply(self.SUBJECT, model=None)])
        self.assertEqual({k: result[k] for k in ("result", "reviewer", "reviewerVersion", "receipt", "text")},
                         {"result": "approved", "reviewer": "claude", "reviewerVersion": "unrecorded", "receipt": RECEIPT,
                          "text": "VERDICT: APPROVED\n"})
        self.assertEqual(packets[0][0], ["native-review", "--project", str(self.root)])
        self.assertEqual(packets[0][1], {"subject": self.SUBJECT, "plan": "plan"})

    def test_a_pending_receipt_is_polled_by_receipt_until_it_settles_or_the_deadline_passes(self):
        result, packets, sleep = self.review([reply(self.SUBJECT, state="pending", text=None),
                                              reply(self.SUBJECT, text="VERDICT: REJECTED\nno")])
        self.assertEqual(result["result"], "rejected")
        self.assertEqual(packets[1][1], {"subject": self.SUBJECT, "receipt": RECEIPT})
        self.assertEqual(sleep.call_count, 1)
        with patch("time.monotonic", side_effect=[0, 1, 99, 99]):
            result, _, _ = self.review([reply(self.SUBJECT, state="pending", text=None)], timeout=5)
        self.assertEqual((result.code, str(result)), (4, "plan-review: awaiting signed verdict on " + RECEIPT))

    def test_receipts_that_do_not_match_the_request_are_unavailable_never_a_verdict(self):
        cases = [
            ([subprocess.CompletedProcess([], 1, "", "broker said no\n")], 5, "broker said no"),
            ([subprocess.CompletedProcess([], 1, "", "")], 5, "broker refused the review"),
            ([reply(dict(self.SUBJECT, issue=4))], 4, "invalid reviewer receipt"),
            ([reply(self.SUBJECT, receipt="short")], 4, "managed review unavailable"),
            ([reply(self.SUBJECT, harness="other")], 4, "invalid reviewer receipt"),
            ([reply(self.SUBJECT, text="")], 4, "settled without a verdict"),
            ([reply(self.SUBJECT, text="maybe")], 4, "no valid verdict line"),
            ([subprocess.CompletedProcess([], 0, "not json", "")], 4, "managed review unavailable"),
            ([OSError("no broker")], 4, "no broker"),
            ([subprocess.TimeoutExpired("p", 1)], 4, "managed review unavailable"),
        ]
        for replies, code, text in cases:
            with self.subTest(text=text):
                result, _, _ = self.review(replies)
                self.assertEqual(result.code, code)
                self.assertIn(text, str(result))

    def test_a_protected_process_runs_isolated_with_a_minimal_environment(self):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run, \
                patch.dict(os.environ, SSH_AUTH_SOCK="/s", SECRET="x"):
            self.p["protected_process"](["native-review"], input="i", text=True, timeout=3)
        argv, options = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual((argv[1], argv[3:]), ("-IB", ["native-review"]))
        self.assertTrue(argv[2].endswith(".process/bin/process"))
        self.assertEqual(options["timeout"], 3)
        self.assertEqual(set(options["env"]), {"HOME", "PATH", "SSH_AUTH_SOCK"})
        self.assertNotIn("SECRET", options["env"])
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run, \
                patch.dict(os.environ, clear=True):
            self.p["protected_process"](["x"])
        self.assertEqual(run.call_args.kwargs["timeout"], 60)
        self.assertNotIn("SSH_AUTH_SOCK", run.call_args.kwargs["env"])

    def test_the_protected_path_adds_only_the_package_folders_this_machine_has(self):
        layouts = {"mac": {"/usr/local/bin", "/opt/homebrew/bin"}, "linux": {"/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin"},
                   "bare": set()}
        for name, present in layouts.items():
            with self.subTest(layout=name), patch("os.path.isdir", side_effect=lambda folder: folder in present), \
                    patch.dict(os.environ, PATH="/caller/bin"):
                found = self.p["protected_path"]()
                self.assertTrue(found.startswith(os.defpath + os.pathsep) or not present and found == os.defpath)
                self.assertEqual(set(found[len(os.defpath):].split(os.pathsep)) - {""}, present)
                self.assertNotIn("/caller/bin", found)

    def test_a_review_permit_is_spent_only_when_the_protected_service_confirms_the_phase(self):
        permit, subject = self.p["protected_review"], {"issue": 3}
        for phase, status in (("inspect", "eligible"), ("hook", "checked"), ("launch", "spent"), ("ordinary", "charged")):
            with self.subTest(phase=phase), patch.dict(self.p["main"].__globals__, protected_process=lambda *a, **k: subprocess.CompletedProcess(
                    [], 0, json.dumps({"status": status}), "")):
                self.assertTrue(permit(str(self.root), subject, phase, 4))
        with patch("sys.stderr") as err, patch.dict(self.p["main"].__globals__, protected_process=lambda *a, **k: subprocess.CompletedProcess(
                [], 0, json.dumps({"status": "wrong"}), "")):
            self.assertFalse(permit(str(self.root), subject, "inspect", 4))
        self.assertIn("observedNativeTurns", "".join(c.args[0] for c in err.write.call_args_list))
        for failing in (lambda *a, **k: subprocess.CompletedProcess([], 1, "", ""), lambda *a, **k: (_ for _ in ()).throw(OSError()),
                        lambda *a, **k: subprocess.CompletedProcess([], 0, "[]", "")):
            with patch.dict(self.p["main"].__globals__, protected_process=failing):
                self.assertFalse(permit(str(self.root), subject, "inspect", 4))
        with patch.dict(self.p["main"].__globals__, protected_process=lambda *a, **k: self.fail("a spent stage asks nothing")):
            self.assertFalse(permit(str(self.root), subject, "inspect", 5))

    def test_the_stage_limit_stops_further_reviews_before_any_broker_call(self):
        self.verdicts[:] = ["VERDICT: REJECTED\nno\n"]
        self.main("submit", "3", self.plan())
        def more(record):
            version = record["versions"][0]
            record["versions"][0]["reviews"] = [version["reviews"][0]] * 5
        value = json.loads((self.root / ".process-records/plans" / (BRANCH + ".json")).read_text())
        more(value)
        (self.root / ".process-records/plans" / (BRANCH + ".json")).write_text(json.dumps(value))
        self.permit_ok = False
        code, _, err = self.main("revise", "3", self.plan(PLAN_TWO))
        self.assertEqual(code, 5)
        self.assertEqual(self.verdicts, [])

    def hook(self, command):
        event = {"cwd": str(self.root), "tool_input": {"command": command}}
        with patch("os.chdir"):
            return self.p["hook_admission"](event)

    def test_the_hook_ignores_other_commands_and_admits_a_first_review_but_stops_an_exhausted_one(self):
        self.assertIsNone(self.hook("ls -la"))
        self.assertIsNone(self.hook("git status"))
        plan = self.plan()
        self.assertIsNone(self.hook("plan-review submit 3 %s" % plan))  # no record: nothing is exhausted
        self.verdicts[:] = ["VERDICT: REJECTED\nno\n", "VERDICT: REJECTED\nno\n"]
        self.main("submit", "3", plan)
        self.main("revise", "3", self.plan(PLAN_TWO))
        self.permit_ok = False
        with self.assertRaisesRegex(self.p["Refused"], "protected Director decision is required"):
            self.hook(".process/scripts/plan-review revise 3 %s" % plan)
        self.assertEqual(self.permits[-1]["phase"], "hook")
        for command in ("plan-review revise 3 %s; echo done" % plan, "echo hi && plan-review revise 3 %s" % plan):
            with self.subTest(command=command), self.assertRaisesRegex(self.p["Refused"], "one standalone command"):
                self.hook(command)
        self.permit_ok = True
        self.assertIsNone(self.hook("plan-review revise 3 %s" % plan))

    def test_asking_the_director_about_an_issue_with_a_recorded_ruling_is_refused(self):
        (self.root / ".process/project").mkdir(parents=True)
        (self.root / ".process/project/review-dispositions.json").write_text('{"3": 1}')
        self.git("add", "-A")
        self.git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-qm", "ruling")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        with self.assertRaisesRegex(self.p["Refused"], "Apply the recorded project disposition"):
            self.hook("director-ask q1 'Title' 'About #3 please' yes no")
        self.assertIsNone(self.hook("director-ask q1 'Title' 'About #33' yes no"))
        self.assertIsNone(self.hook("tools/ask.sh about #4"))
