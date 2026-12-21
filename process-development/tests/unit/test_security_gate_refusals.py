import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime.dispatch import Refused, new_state
from kit.runtime.plans import save_bytes
from kit.runtime.task_security import (admit_coaching_security, admit_security, publish_security,
                                       security_correction, verify_security)

HEAD = "a" * 40
FINDING = dict(path="src/a.py", line=3, body="Missing access check", level="R3")
PLAN = b"## Criterion 1\n> AC1\nVerify the requirement.\n## Scope\n- `src/a.py`\n"


class SecurityCorrectionRouteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "evidence"
        self.plan = save_bytes(self.root, PLAN)
        self.packet = dict(issue=7, pr=77, head=HEAD, base="c" * 40, blockAtLevel="R3")
        self.evidence = save_bytes(self.root, json.dumps(self.packet).encode())
        self.identity = dict(issue=7, pr=77, head=HEAD, evidence=self.evidence)

    def state(self, findings, **action_changes):
        report = dict(self.identity, verdict="fail", findings=findings)
        security = dict(self.identity, assessment=save_bytes(self.root, json.dumps(report).encode()), status="settled",
                        stage="security", disposition="revision-required")
        security.update(action_changes)
        task = dict(stage="verify-task-completion", approvedPlan=self.plan, criteria=["AC1"], resolved=[],
                    publication=dict(pr=77, head=HEAD), artifact="dev", historyBaseline=dict(remaining={}),
                    securityReview=dict(action="security", head=HEAD, verdict="fail", review=901))
        return dict(tasks={"7": task}, actions={"security": security, "dev": dict(head=HEAD)}, stages={})

    def test_a_correction_needs_the_settled_failing_review_of_the_published_artifact(self):
        state = self.state([FINDING])
        state["actions"]["security"]["status"] = "reserved"
        with self.assertRaisesRegex(Refused, "settled failing review"):
            security_correction(state, 7, self.root, self.root)
        state = self.state([FINDING], disposition="approved")
        with self.assertRaisesRegex(Refused, "settled failing review"):
            security_correction(state, 7, self.root, self.root)

    def test_exhausted_stages_or_out_of_scope_findings_go_to_adjudication_and_a_repeat_is_refused(self):
        outside = dict(FINDING, path="elsewhere.py")
        routed = security_correction(self.state([outside]), 7, self.root, self.root)
        self.assertEqual(routed["stage"], "adjudicate-delivery-gate")
        self.assertEqual(routed["gateDecision"]["reason"], "blocking finding outside approved paths")
        exhausted = self.state([FINDING])
        exhausted["stages"]["7/security"] = ["r"] * 5
        routed = security_correction(exhausted, 7, self.root, self.root)
        self.assertEqual((routed["gateDecision"]["reason"], routed["gateDecision"]["exhausted"]), ("stage limit", ["security"]))
        self.assertEqual(security_correction(self.state([FINDING], disposition="exhausted"), 7, self.root, self.root)
                         ["gateDecision"]["reason"], "stage limit")
        state = self.state([FINDING])
        correction = security_correction(state, 7, self.root, self.root)
        self.assertEqual(correction["stage"], "development")
        state["tasks"]["7"]["resolved"].append(correction["correction"])
        with self.assertRaisesRegex(Refused, "already has a completed handoff"):
            security_correction(state, 7, self.root, self.root)

    def test_stages_given_turns_are_not_spent_and_the_finding_goes_to_development_as_task_367_needed(self):
        # Task #367: development, conformance, QA and completion had used 10, 9, 7 and 6 turns of 5, and the Task had been
        # given more (4 each, and turns lost to process faults). Counted bare they read as spent; counted as every turn is admitted they have one left.
        state = self.state([FINDING])
        state["actions"]["r"] = dict(issue=7, stage="development", status="settled", disposition="approved", head=HEAD)
        for stage, used, given in (("development", 10, 6), ("conformance", 9, 5), ("qa", 7, 3), ("completion", 6, 2)):
            state["stages"][f"7/{stage}"] = ["r"] * used
            state["tasks"]["7"].setdefault("ownerTurns", {})[stage] = given
        state["tasks"]["7"]["historyBaseline"] = dict(remaining={stage: 5 for stage in ("development", "conformance", "qa", "completion", "security")})
        routed = security_correction(state, 7, self.root, self.root)
        self.assertEqual((routed["stage"], routed["gateCorrection"]["head"]), ("development", HEAD))
        state["tasks"]["7"]["ownerTurns"]["qa"] = 0
        spent = security_correction(state, 7, self.root, self.root)
        self.assertEqual((spent["stage"], spent["gateDecision"]["exhausted"]), ("adjudicate-delivery-gate", ["qa"]))


class SecurityAdmissionRefusalTests(unittest.TestCase):
    packet = dict(issue=7, pr=77, head=HEAD, base="c" * 40, blockAtLevel="R3")

    def published(self):
        state = new_state("o/r")
        state.update(epoch=1, tasks={"7": dict(stage="verify-task-completion", completionCheck=dict(next="review-task-security"),
                                               publication=dict(pr=77, head=HEAD))})
        return state

    def admit(self, state, evidence="b" * 64, stage="security", cause=None):
        return admit_security(state, 7, stage, cause or "security/" + evidence, 1, packet=self.packet, evidence=evidence)

    def test_assignment_must_match_the_published_task_and_a_head_has_one_assignment(self):
        state = self.published()
        first = self.admit(state)
        self.assertIs(self.admit(state), first)
        with self.assertRaisesRegex(Refused, "already has a security assignment"):
            self.admit(state, "c" * 64)
        for label, bad in (("stage", dict(stage="qa")), ("cause", dict(cause="security/other"))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "differs from the published Task"):
                self.admit(self.published(), **bad)
        state = self.published()
        state["tasks"]["7"]["active"] = True
        with self.assertRaisesRegex(Refused, "differs from the published Task"):
            self.admit(state)

    def test_coaching_security_records_the_patch_and_stops_after_five_turns(self):
        state = new_state("o/r")
        state.update(epoch=1, owner=dict(machine="local", terminal="director"))
        slot = "o/r/coaching/window"
        state["jobs"] = {slot: dict(job="coaching", state="checking-publication", published=dict(pr=77, head=HEAD))}
        packet = dict(self.packet, issue=None, slot=slot, patch=dict(sha256="d" * 64))
        def admit(n):
            evidence = f"{n}" * 64
            return admit_coaching_security(state, None, "security", "security/" + evidence, 1,
                                           packet=dict(packet, base=f"{n}" * 40), evidence=evidence)
        self.assertEqual(admit(1)["patch"], "d" * 64)
        for n in (2, 3, 4, 5):
            admit(n)
        with self.assertRaisesRegex(Refused, "five-turn limit"):
            admit(6)


class SecurityReportAndPublicationTests(unittest.TestCase):
    identity = dict(issue=7, pr=77, head=HEAD, evidence="b" * 64)
    packet = dict(issue=7, pr=77, head=HEAD, base="c" * 40, blockAtLevel="R3")

    def test_reports_must_be_objects_with_list_findings_and_unfixed_rechecks_need_a_blocking_finding(self):
        for report, message in ((None, "must identify"), (dict(self.identity, verdict="pass", findings="none"), "must be a list")):
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                verify_security(self.packet, self.identity, report, "approved")
        packet = dict(self.packet, rechecks=[dict(id="x")])
        report = dict(self.identity, verdict="pass", findings=[], rechecks=[dict(id="x", fixed=False, evidence="open")])
        with self.assertRaisesRegex(Refused, "requires a current blocking finding"):
            verify_security(packet, self.identity, report, "approved")
        with self.assertRaisesRegex(Refused, "recheck and evidence"):
            verify_security(packet, self.identity, dict(report, rechecks="x"), "approved")

    def test_publication_requires_a_writer_an_unmoved_pr_unique_reviews_and_a_readable_review(self):
        action = dict(self.identity, assessment="c" * 64)
        report = dict(self.identity, verdict="fail", findings=[FINDING])
        def publish(*, login="writer", sha=HEAD, reviews=(), post=None):
            def read(args):
                if args[-1] == "user":
                    return dict(login=login)
                if args[-1].endswith("77"):
                    return dict(head=dict(sha=sha))
                return [list(reviews) if "/reviews?" in args[-1] else []]
            run = Mock(side_effect=post or (lambda *a, **k: SimpleNamespace(returncode=3)))
            try:
                return publish_security(dict(slug="o/r"), action, report, "model", Mock(), read=read, run=run), run
            except Refused as error:
                error.run = run
                raise
        def review(n):
            marker = json.dumps(dict(level="intermediate", assessor="codex:model", verdict="fail"))
            text = "<!-- security-review: " + marker + " -->\n<!-- process-assessment: " + "c" * 64 + " -->"
            return dict(id=n, body=text, commit_id=HEAD, state="COMMENTED", user=dict(login="writer"))
        with self.assertRaisesRegex(Refused, "registered GitHub writer"):
            publish(login="")
        with self.assertRaisesRegex(Refused, "multiple reviews") as raised:
            publish(reviews=[review(1), review(2)])
        raised.exception.run.assert_not_called()
        with self.assertRaisesRegex(Refused, "advanced before publication") as raised:
            publish(sha="d" * 40)
        raised.exception.run.assert_not_called()
        with self.assertRaisesRegex(Refused, r"needs readback \(exit 3\)") as raised:
            publish()
        raised.exception.run.assert_called_once()
        self.assertEqual(json.loads(raised.exception.run.call_args.kwargs["input"])["comments"][0]["path"], "src/a.py")


if __name__ == "__main__":
    unittest.main()
