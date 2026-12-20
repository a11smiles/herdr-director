"""Coaching PR metadata: identity and assessor refusals, admission limits, security evidence and publication checks."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from contextlib import nullcontext, ExitStack
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.authority import canonical
from kit.runtime.coaching_metadata import (assessed_body, check_publication, correction_from_security, has_assessment,
                                           launch_metadata, security_evidence, verify_metadata)
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

HEAD = "a" * 40
ACTOR = dict(id="architect-docs", role="architect", model="docs", harness="Codex")


def metadata_body(**sections):
    meta = dict(agents=[], assessments=dict(risk=dict(level="unknown", assessor=None, domains=["ci-cd"]),
                                            confidence=dict(level="unknown", assessor=None, basis=[], limitations=[])))
    meta["assessments"]["risk"].update(sections.get("risk", {}))
    meta["agents"].extend(sections.get("agents", []))
    return "Lane: High\n\n<!-- pr-metadata:\n" + json.dumps(meta) + "\n-->\n"


class AssessmentRefusalTests(unittest.TestCase):
    def packet(self, body):
        return dict(head=HEAD, pr=12, actor=ACTOR, slot="w", body=body,
                    evidence=dict(confidence=dict(ceiling="C2"), risk=dict(floor="R2"), lane=dict(value="High")))

    report = dict(pr=12, head=HEAD, risk="R2", rationale="Only process text changes.", confidence="C1", limitations=["none"])

    def test_assessments_cannot_borrow_another_identity_or_overwrite_another_assessor(self):
        with self.assertRaisesRegex(Refused, "identity conflicts with measured attribution"):
            assessed_body(self.packet(metadata_body(agents=[dict(ACTOR, model="other")])), self.report)
        with self.assertRaisesRegex(Refused, "overwrite another assessor"):
            assessed_body(self.packet(metadata_body(risk=dict(assessor="someone-else"))), self.report)
        body = assessed_body(self.packet(metadata_body(agents=[dict(ACTOR)])), self.report)
        self.assertEqual(json.loads(body.split("<!-- pr-metadata:\n")[1].split("\n-->")[0])["agents"], [ACTOR])

    def test_a_signed_assessment_must_match_its_assignment_and_remain_in_the_published_body(self):
        packet = self.packet(metadata_body())
        action = dict(inputHead=HEAD, pr=12, cause="w")
        self.assertIn("Only process text changes.", verify_metadata(packet, action, self.report, "approved"))
        for label, args in (("outcome", (action, "revision-required")), ("head", (dict(action, inputHead="b" * 40), "approved")),
                            ("slot", (dict(action, cause="other"), "approved"))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "differs from its signed assignment"):
                verify_metadata(packet, args[0], self.report, args[1])
        body = assessed_body(packet, self.report)
        self.assertTrue(has_assessment(body, packet, self.report))
        self.assertFalse(has_assessment(metadata_body(), packet, self.report))
        self.assertFalse(has_assessment(body, packet, dict(self.report, rationale="Changed.")))


class LaunchAdmissionTests(unittest.TestCase):
    def test_metadata_assignment_is_admitted_once_for_the_current_publication_within_five_turns(self):
        store = MemoryStore()
        owner = store.state["owner"] = dict(machine="m", terminal="t")
        store.state["epoch"] = 1
        store.state["jobs"] = {"w": dict(state="checking-publication", published=dict(pr=12, head=HEAD))}
        with tempfile.TemporaryDirectory() as tmp:
            director = SimpleNamespace(cfg=dict(targets=dict(completion=dict(harness="codex", role="architect",
                                                                           model="docs"))), store=store,
                                       broker=SimpleNamespace(capacity=None))
            pull = dict(pr=12, head=HEAD, body=metadata_body())
            with patch("kit.runtime.reviewer_launch.deliver_train_review", return_value="launched") as deliver:
                self.assertEqual(launch_metadata(director, {}, "w", dict(store.state, owner=owner), pull,
                                                 dict(evidence={}), Path(tmp) / "archive", "patch", lambda: None,
                                                 lambda: True), "launched")
            admit = deliver.call_args.args[6]
            _, current = store.read()
            action = admit(current, None, "coaching-metadata", "w", 1)
            self.assertEqual((action["ordinal"], action["status"]), (1, "reserved"))
            self.assertIs(admit(current, None, "coaching-metadata", "w", 1), action)
            for label, change in (("issue", lambda c: admit(c, 5, "coaching-metadata", "w", 1)),
                                  ("stage", lambda c: admit(c, None, "other", "w", 1)),
                                  ("state", lambda c: c["jobs"]["w"].update(state="assessed") or admit(c, None, "coaching-metadata", "w", 1))):
                _, fresh = store.read()
                with self.subTest(label), self.assertRaisesRegex(Refused, "requires the current published PR"):
                    change(fresh)
            _, fresh = store.read()
            fresh["stages"]["w/metadata"] = ["x"] * 5
            with self.assertRaisesRegex(Refused, "five-turn limit"):
                admit(fresh, None, "coaching-metadata", "w", 1)


class SecurityEvidenceTests(unittest.TestCase):
    def test_security_evidence_must_match_the_published_assignment_and_a_correction_needs_a_blocking_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "head.pr-evidence"
            packet = dict(issue=None, pr=12, head=HEAD, slot="w", blockAtLevel="R2")
            evidence = save_bytes(storage, canonical(packet))
            report = dict(issue=None, pr=12, head=HEAD, evidence=evidence, verdict="pass", findings=[])
            action = dict(stage="security", slot="w", status="settled", pr=12, head=HEAD, issue=None, evidence=evidence,
                          assessment=save_bytes(storage, canonical(report)), disposition="approved")
            state = dict(actions={"s": action}, jobs={"w": dict(published=dict(pr=12, head=HEAD), publishedFiles=["a.md"])},
                         stages={})
            review = dict(action="s", head=HEAD, verdict="pass", review=1)
            self.assertEqual(security_evidence(state, "w", review, storage)[2], report)
            with self.assertRaisesRegex(Refused, "needs a blocking finding|a correction needs"):
                correction_from_security(state, "w", review, storage, Path(tmp) / "archive")
            with self.assertRaisesRegex(Refused, "differs from its signed assessment"):
                security_evidence(state, "w", dict(review, verdict="fail"), storage)
            for label, change in (("status", lambda: action.update(status="reserved")),
                                  ("head", lambda: (action.update(status="settled"), review.update(head="b" * 40)))):
                change()
                with self.subTest(label), self.assertRaisesRegex(Refused, "differs from its published assignment"):
                    security_evidence(state, "w", review, storage)
            review["head"] = HEAD
            blocking = dict(report, verdict="fail", findings=[dict(level="R3", path="a.md", line=1, body="Unsafe.")])
            action.update(disposition="revision-required", assessment=save_bytes(storage, canonical(blocking)))
            review["verdict"] = "fail"
            fixed = correction_from_security(state, "w", review, storage, Path(tmp) / "archive")
            self.assertEqual((fixed["state"], len(fixed["securityRechecks"])), ("correction-required", 1))
            state["stages"]["w/qa"] = ["r"] * 5
            self.assertEqual(correction_from_security(state, "w", review, storage, Path(tmp) / "archive")["state"],
                             "adjudicate-coaching")


class PublicationCheckTests(unittest.TestCase):
    def scenario(self, stack, **overrides):
        store = MemoryStore()
        state = store.state
        owner = state["owner"] = dict(machine="local", terminal="director")
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        cfg = dict(machine="local", project=state["project"], worktree=str(tmp), witness=str(tmp / "head"))
        job = dict(job="coaching", state="checking-publication", lane="Standard", published=dict(pr=12, head=HEAD))
        state.setdefault("jobs", {})["w"] = job
        director = SimpleNamespace(cfg=cfg, store=store, broker=SimpleNamespace(capacity=None))
        binding = dict(root=str(tmp), slug=overrides.get("slug", state["project"]), branch="main")
        pull = dict(pr=12, head=HEAD, base="main", baseOid="b" * 40, state="OPEN", body=metadata_body(), unresolved=[])
        pull.update(overrides.get("pull", {}))
        evidence = dict(risk=dict(floor="R2", intermediate=dict(verdict="not required")), confidence=dict(ceiling="C2"),
                        lane=dict(value="Standard"))
        measured = dict(current=True, valid=True, validationReport="ok", evidence=evidence)
        measured.update(overrides.get("measured", {}))
        patches = stack.enter_context(ExitStack())
        for target, kwargs in (("kit.runtime.config.project_binding", dict(return_value=binding)),
                               ("kit.runtime.pull_review.review_checkout", dict(side_effect=lambda _: nullcontext(binding))),
                               ("kit.runtime.pull_review.inspect_pull", dict(side_effect=lambda *a, **k: dict(pull))),
                               ("kit.runtime.pull_review._read_metadata", dict(side_effect=lambda *a: dict(measured)))):
            patches.enter_context(patch(target, **kwargs))
        return director, store, job, pull, measured

    def test_hosted_pr_defects_stop_the_check_with_the_reason_named(self):
        table = [
            ("registered repository", dict(slug="other/repo")),
            ("changed destination or closed without merging", dict(pull=dict(state="CLOSED"))),
            ("metadata block is malformed", dict(measured=dict(malformed=True))),
            ("lacks current Git note attribution", dict(measured=dict(current=False))),
        ]
        for message, change in table:
            with self.subTest(message), ExitStack() as stack:
                director, *_ = self.scenario(stack, **change)
                with patch("kit.runtime.pull_review.refresh_attribution") as refresh, \
                        self.assertRaisesRegex(Refused, message):
                    check_publication(director, "w", lambda: True)
                if "attribution" in message:
                    refresh.assert_called_once()

    def test_stale_attribution_is_refreshed_before_the_architect_assessment_is_launched(self):
        with ExitStack() as stack:
            director, store, job, pull, measured = self.scenario(stack)
            archive = Path(director.cfg["witness"]).with_suffix(".coaching-evidence")
            job["assessment"] = save_bytes(archive, canonical(dict(delivery=dict(patch="the patch"))))
            store.state["jobs"]["w"] = job
            stale = dict(now=True)
            def refresh(*a, **k):
                stale["now"] = False
            with patch("kit.runtime.pull_review._read_metadata", side_effect=lambda *a: dict(measured, current=not stale["now"])), \
                    patch("kit.runtime.pull_review.refresh_attribution", side_effect=refresh) as refreshed, \
                    patch("kit.runtime.coaching_metadata.launch_metadata") as launch:
                check_publication(director, "w", lambda: True)
            refreshed.assert_called_once()
            self.assertEqual(launch.call_args.args[7], "the patch")

    def test_security_results_are_recorded_once_and_a_lost_journal_race_leaves_the_job_unchanged(self):
        with ExitStack() as stack:
            director, store, job, pull, measured = self.scenario(stack)
            job["lane"] = "High"
            passed = dict(verdict="pass", head=HEAD, base=pull["baseOid"], review=1)
            with patch("kit.runtime.reviewer_launch.run_task_security", return_value=dict(securityReview=passed)), \
                    patch.object(store, "append", side_effect=Conflict()):
                check_publication(director, "w", lambda: True)
            self.assertNotIn("securityReview", store.state["jobs"]["w"])
            failed = dict(passed, verdict="fail")
            with patch("kit.runtime.reviewer_launch.run_task_security", return_value=dict(securityReview=failed)), \
                    patch("kit.runtime.coaching_metadata.correction_from_security",
                          return_value=dict(state="correction-required")):
                check_publication(director, "w", lambda: True)
            self.assertEqual(store.state["jobs"]["w"]["state"], "correction-required")
        with ExitStack() as stack:
            director, store, job, pull, measured = self.scenario(stack)
            job.update(lane="High", securityReview=dict(verdict="pass", head=HEAD, base=pull["baseOid"], review=1))
            measured["evidence"]["risk"].update(securityReview="completed")
            measured["evidence"]["risk"]["intermediate"]["verdict"] = "passed"
            recorded = metadata_body().replace('"domains"', '"securityReview": "completed", "domains"')
            def refresh(*a, **k):
                pull["body"] = recorded
            with patch("kit.runtime.pull_review.refresh_attribution", side_effect=refresh) as refreshed, \
                    patch("kit.runtime.coaching_metadata.launch_metadata") as launch:
                job["assessment"] = save_bytes(Path(director.cfg["witness"]).with_suffix(".coaching-evidence"),
                                               canonical(dict(delivery=dict(patch="p"))))
                check_publication(director, "w", lambda: True)
                refreshed.assert_called_once()
                launch.assert_called_once()
            # the default branch moved since the pass: covered by the principal review, it stands for the head and no
            # review is made again
            job["securityReview"]["base"] = "c" * 40
            measured["evidence"]["risk"]["principalCovered"] = True
            with patch("kit.runtime.pull_review.refresh_attribution", side_effect=refresh), \
                    patch("kit.runtime.reviewer_launch.run_task_security", side_effect=AssertionError("reviewed again")), \
                    patch("kit.runtime.coaching_metadata.launch_metadata"):
                pull["body"] = metadata_body()
                check_publication(director, "w", lambda: True)
            # not covered (or not stated), the pass counts only on its own base: the review is made again
            for covered in (False, None):
                measured["evidence"]["risk"].pop("principalCovered", None)
                if covered is not None:
                    measured["evidence"]["risk"]["principalCovered"] = covered
                with patch("kit.runtime.pull_review.refresh_attribution", side_effect=refresh), \
                        patch("kit.runtime.reviewer_launch.run_task_security", side_effect=AssertionError("reviewed again")), \
                        patch("kit.runtime.coaching_metadata.launch_metadata"), self.assertRaisesRegex(AssertionError, "reviewed again"):
                    pull["body"] = metadata_body()
                    check_publication(director, "w", lambda: True)
            measured["evidence"]["risk"]["principalCovered"] = True
            job["securityReview"]["base"] = pull["baseOid"]
            with patch("kit.runtime.pull_review.refresh_attribution"), \
                    self.assertRaisesRegex(Refused, "did not record the verified security review"):
                pull["body"] = metadata_body()
                check_publication(director, "w", lambda: True)

    def test_a_check_waits_without_changing_the_job_for_a_foreign_owner_or_an_unsettled_assessment(self):
        for label, change in (("disabled", lambda d, s, j: None), ("state", lambda d, s, j: j.update(state="assessed")),
                              ("owner", lambda d, s, j: s.state["owner"].update(machine="other"))):
            with self.subTest(label), ExitStack() as stack:
                director, store, job, pull, measured = self.scenario(stack)
                change(director, store, job)
                store.state["jobs"]["w"] = job
                before = store.tip
                check_publication(director, "w", lambda: label != "disabled")
                self.assertEqual(store.tip, before)
        with ExitStack() as stack:
            director, store, job, pull, measured = self.scenario(stack)
            job["metadataAction"] = "architect"
            store.state["jobs"]["w"] = job
            store.state["actions"]["architect"] = dict(status="reserved")
            before = store.tip
            check_publication(director, "w", lambda: True)
            self.assertEqual(store.tip, before)
