"""A check the Task carries as not runnable in the worker image never blocks a review settle, and the delivered Task
says so on its pull request and in the backlog."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import carried_checks
from kit.runtime.carried_checks import carried, comment, decided, file_findings, observation, post_comment, record_delivered
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.probe_evidence import ProbeRefused, probe_examples, unavailable_reason, verify_probes
from kit.runtime.reviewer_launch import carried_note
from kit.runtime.worker_receipts import reconsider_refused_proof
from test_effects import MemoryStore

HEAD = "1" * 40
CRITERION = "Gradle uploads the ProGuard mapping."
CONTRACT = dict(id="android-mapping-upload", criterion=CRITERION, entry="./gradlew assembleRelease", target="stub request log",
                postcondition="the stub receives the mapping", environments=["JDK 17"], windows=["during assembleRelease"],
                prerequisites=[], actions=["run ./gradlew clean"], teardownActions=[], redRequired=False)
WHY = "The QA worker has no Java runtime or Android SDK."


def probes(reported, head, carried=()):
    return verify_probes([CONTRACT], reported, head, carried)


def clean_row(**changes):
    return dict(probe_examples(CONTRACT, HEAD)["observed"][0], fixture="f" * 64, **changes)


class ProbeTests(unittest.TestCase):
    def test_a_carried_probe_is_accepted_as_unavailable_in_every_form_a_reviewer_writes(self):
        stopped = clean_row(ownedTarget=None, observedTarget=None, windowObserved=False, beforeTeardown=False, holds=False,
                            observation="java: not found", unavailable=WHY)
        for name, records in (("the row of a run that stopped before it began", [stopped]),
                              ("one bare row", [dict(unavailable=WHY)]),
                              ("an object in place of the list", dict(unavailable=WHY))):
            with self.subTest(name):
                self.assertIsNone(probes({CONTRACT["id"]: records}, HEAD, {CONTRACT["id"]}))
                self.assertEqual(unavailable_reason(records), WHY)
        self.assertIsNone(probes({CONTRACT["id"]: [clean_row()]}, HEAD))
        for nothing in ([], [dict(unavailable=" ")], [None], "no"):
            self.assertIsNone(unavailable_reason(nothing))

    def test_an_inconclusive_probe_is_refused_with_the_accepted_shape_and_an_example(self):
        report = {CONTRACT["id"]: [clean_row(holds=None, unavailable=WHY)]}
        with self.assertRaises(ProbeRefused) as plain:
            probes(report, HEAD)
        text = str(plain.exception)
        for words in ("is inconclusive for criterion " + CRITERION, "JDK 17/during assembleRelease", "at head " + HEAD,
                      "ownedTarget equal to observedTarget", '"phase":"green"'):
            self.assertIn(words, text)
        # every refusal names the one answer a reviewer that cannot run the probe has, and the file holds its shape
        self.assertIn("When this worker cannot run the probe at all, a row with the field unavailable", text)
        self.assertEqual(plain.exception.example, probe_examples(CONTRACT, HEAD, True))
        with self.subTest("a carried check without a reason is shown the unavailable form"), self.assertRaises(ProbeRefused) as carried_refusal:
            probes({CONTRACT["id"]: [clean_row(holds=None)]}, HEAD, {CONTRACT["id"]})
        self.assertIn("a row with the field unavailable", str(carried_refusal.exception))
        self.assertIn('[{"unavailable":', str(carried_refusal.exception))
        self.assertEqual(carried_refusal.exception.example["unavailable"], probe_examples(CONTRACT, HEAD, True)["unavailable"])
        with self.subTest("the example row is itself accepted once filled in"):
            self.assertIsNone(probes({CONTRACT["id"]: [clean_row()]}, HEAD))

    def test_a_defect_that_was_observed_is_never_excused_and_the_probe_set_must_be_complete(self):
        with self.assertRaisesRegex(Refused, "is defect for criterion"):
            probes({CONTRACT["id"]: [clean_row(holds=False, unavailable=WHY)]}, HEAD, {CONTRACT["id"]})
        with self.assertRaisesRegex(Refused, "exactly the keys android-mapping-upload"):
            probes({}, HEAD, {CONTRACT["id"]})
        with self.assertRaisesRegex(Refused, "execution order"):
            probes({CONTRACT["id"]: dict(note="none")}, HEAD, {CONTRACT["id"]})


class CarriedTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.cfg = dict(witness=str(Path(scratch.name) / "head"), machine="m")
        self.store = MemoryStore()
        self.state = self.store.state
        self.state["owner"] = dict(machine="m", terminal="t0")
        proof = json.dumps(dict(assignment={}, command="x", unavailable="no  network here.")).encode()
        digest = save_bytes(Path(self.cfg["witness"]).with_suffix(".review-evidence"), proof)
        self.state["actions"].update(
            dev=dict(id="dev", stage="development", disposition="approved", assessment=digest,
                     proofAssignment=dict(check="c1-signin", criterion="Sign-in sets the user.")),
            ran=dict(id="ran", stage="development", disposition="approved", assessment="0" * 64,
                     proofAssignment=dict(check="other", criterion="x")))
        self.state["stages"]["7/development"] = ["dev", "ran"]
        self.task = dict(stage="complete", publication=dict(pr=81, head=HEAD), criteria=[CRITERION],
                         unverifiedChecks=[dict(check="android-mapping-upload", criterion=CRITERION, receipt="r", head=HEAD),
                                           dict(receipt="q", head=HEAD)])
        self.state["tasks"] = {"7": self.task}
        self.binding = dict(slug="o/r", root=".")

    def test_a_check_is_carried_by_a_referral_or_by_an_unavailable_proof_and_named_once(self):
        rows = carried(self.cfg, self.state, 7, self.task)
        self.assertEqual(rows, [dict(check="android-mapping-upload", criterion=CRITERION),
                                dict(check="c1-signin", criterion="Sign-in sets the user.", reason="no network here.")])
        self.assertEqual(carried({}, self.state, 7, self.task), rows[:1])
        body = comment(rows)
        self.assertEqual(body.splitlines()[0], carried_checks.MARK % "android-mapping-upload,c1-signin")
        self.assertIn("Not verified in the worker image: `android-mapping-upload` — " + CRITERION, body)
        self.assertIn("Not verified in the worker image: `c1-signin` — Sign-in sets the user. (no network here.)", body)
        finding = observation(7, rows[1])
        self.assertEqual(finding["title"], "Verify c1-signin outside the worker image")
        self.assertIn("not run: no network here. Criterion: Sign-in sets the user.", finding["observed"])
        self.assertEqual(set(finding), {"title", "observed", "outcome"})
        criteria = [dict(number=1, text="Unrelated."), dict(number=2, text="  gradle uploads the ProGuard   mapping. ")]
        answer = lambda *results: [dict(number=n + 1, result=r, evidence="e") for n, r in enumerate(results)]
        self.assertIsNone(decided(rows, criteria, answer("unverified", "passed")))
        self.assertIsNone(decided(rows, criteria, answer("passed", "failed")))
        with self.assertRaisesRegex(Refused, r'criterion 2 rests on android-mapping-upload.*\{"number":2,"result":"passed"'):
            decided(rows, criteria, answer("passed", "unverified"))
        note = carried_note(self.cfg, self.state, 7)
        self.assertIn("carries android-mapping-upload, c1-signin as not run", note)
        self.assertIn("Never mark it unverified or Not Ready for that missing run alone", note)
        self.assertEqual(carried_note(self.cfg, self.state, 8), "")

    def test_a_delivered_task_says_so_on_its_pull_request_and_files_each_check_once(self):
        post = Mock()
        advance = lambda: record_delivered(self.cfg, self.store, self.binding, self.store.read()[1], lambda: True, post=post)
        self.assertTrue(advance())
        self.assertFalse(advance())
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.args[1], 81)
        task = self.store.state["tasks"]["7"]
        self.assertEqual(task["unverifiedNoted"], ["android-mapping-upload", "c1-signin"])
        findings = self.store.state["incidentalFindings"]
        self.assertEqual(sorted((row["issue"], row["source"], row["status"]) for row in findings.values()),
                         [(7, "carried-check/android-mapping-upload", "awaiting-architect"),
                          (7, "carried-check/c1-signin", "awaiting-architect")])
        file_findings(self.cfg, self.store.state, 7, carried(self.cfg, self.store.state, 7, task))
        self.assertEqual(len(self.store.state["incidentalFindings"]), 2)
        with self.subTest("a Task with no pull request yet, or a failed post, records nothing"):
            self.setUp()
            self.task.pop("publication")
            self.assertFalse(record_delivered(self.cfg, self.store, self.binding, self.store.read()[1], lambda: True, post=post))
            self.task["publication"] = dict(pr=81)
            with patch("builtins.print"):
                self.assertFalse(record_delivered(self.cfg, self.store, self.binding, self.store.read()[1], lambda: True,
                                                  post=Mock(side_effect=Refused("no network"))))
            self.assertNotIn("unverifiedNoted", self.store.state["tasks"]["7"])

    def test_the_note_is_posted_once_per_set_of_checks(self):
        body = comment(carried(self.cfg, self.state, 7, self.task))
        calls = []
        def run(argv, **options):
            calls.append((argv, options.get("input")))
            return SimpleNamespace(returncode=0, stdout=json.dumps(dict(comments=[dict(body="old")])))
        post_comment(self.binding, 81, body, run=run)
        self.assertEqual((calls[1][0][:4], calls[1][1]), (["gh", "pr", "comment", "81"], body))
        del calls[:]
        post_comment(self.binding, 81, body, run=lambda argv, **options: calls.append(argv) or SimpleNamespace(
            returncode=0, stdout=json.dumps(dict(comments=[dict(body=body)]))))
        self.assertEqual(len(calls), 1)
        with self.assertRaisesRegex(Refused, "could not be read"):
            post_comment(self.binding, 81, body, run=lambda *a, **k: SimpleNamespace(returncode=1, stdout=""))

    def test_a_qa_report_refused_for_a_carried_probe_under_the_earlier_rule_is_taken_up_again(self):
        area = Path(self.cfg["witness"]).parent / "area"
        (area / "grant").mkdir(parents=True)
        (area / "outbox").mkdir()
        raw = json.dumps(dict(request=dict(operation="settle", expires=5000), signature="s")).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (area / "outbox" / f"refused-settle-{digest}.json").write_bytes(raw)
        note = area / "grant/settle-refused.json"
        refusal = dict(receipt="qa", settlement=digest, reason="probe android-mapping-upload is inconclusive for criterion " + CRITERION)
        note.write_text(json.dumps(refusal))
        self.task["probeContracts"] = [CONTRACT]
        self.state.update(epoch=1)
        self.state["actions"]["qa"] = dict(id="qa", issue=7, stage="qa", status="acknowledged", epoch=1, terminal="t9", inputHead=HEAD)
        send = Mock()
        def again(now):
            with patch("kit.runtime.herdr.terminal_identity", return_value=("qa", "t0")):
                return reconsider_refused_proof(dict(self.cfg, worktree="/wt"), self.store, area, "qa", clock=lambda: now, send=send,
                                                observe=Mock(return_value=dict(state="live", address="t9")))
        self.assertEqual(again(1000), "resubmitted")
        self.assertEqual((area / "outbox/settle.json").read_bytes(), raw)
        with self.subTest("an expired request is answered with the unavailable form"):
            (area / "outbox/settle.json").unlink()
            (area / f"reconsidered-{digest}").unlink()
            self.assertEqual(again(4990), "told")
            self.assertIn('{"android-mapping-upload":[{"unavailable":', send.call_args.args[1])
            self.assertIn("example", json.loads(note.read_text()))
        with self.subTest("a probe the Task does not carry yet is answered the same way, once, although its refusal held an example"):
            # 13:12Z: a QA worker was refused eleven times for a probe that runs a hosted workflow on the main branch
            # against a real environment; its report already said unavailable, and nobody else was asked.
            (area / f"reconsidered-{digest}").unlink()
            note.unlink()
            note.write_text(json.dumps(dict(refusal, example=dict(observed=[]))))
            self.task["unverifiedChecks"] = []
            send.reset_mock()
            self.assertEqual(again(4990), "told")
            self.assertIn("the Task then carries the check", send.call_args.args[1])
            self.assertIsNone(again(4990))

    def test_a_probe_its_qa_reviewer_cannot_run_is_carried_by_the_task_and_decided_at_delivery(self):
        from kit.runtime.carried_checks import unrunnable
        self.task["unverifiedChecks"], self.task["probeContracts"] = [], [CONTRACT]
        report = dict(probes={CONTRACT["id"]: [clean_row(holds=None, windowObserved=False, unavailable=WHY)]})
        fresh = unrunnable(self.task, report)
        self.assertEqual(fresh, [dict(check=CONTRACT["id"], criterion=CRITERION, reason=WHY)])
        self.assertEqual(unrunnable(self.task, report, {CONTRACT["id"]}), [], "a check the Task carries already is not recorded twice")
        self.assertEqual(unrunnable(self.task, dict(probes={CONTRACT["id"]: [clean_row()]})), [], "an observation is an observation")
        self.assertIsNone(probes(report["probes"], HEAD, {row["check"] for row in fresh}))
        self.task["unavailableProbes"] = [dict(row, receipt="qa", head=HEAD) for row in fresh]
        rows = carried(self.cfg, self.state, 7, self.task)
        self.assertIn((CONTRACT["id"], WHY), [(row["check"], row.get("reason")) for row in rows])
        self.assertIn(f"Not verified in the worker image: `{CONTRACT['id']}`", comment(rows))
        with self.assertRaisesRegex(Refused, "unverified is not accepted for it"):
            decided(rows, [dict(number=1, text=CRITERION)], [dict(number=1, result="unverified")])


if __name__ == "__main__":
    unittest.main()
