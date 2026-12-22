"""A recorded developer correction whose only finding is about the pull request's risk rationale is not a developer's:
it takes the risk recheck once for a head and finding, and a Task parked at the Governor's stop for it is looked at again."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from kit.runtime.authority import canonical
from kit.runtime.dispatch import new_state
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

HEAD, ISSUE, PR = "a" * 40, 7, 12
RISK = ("G20 PR metadata: assessments.risk.rationale attributes R2 to authorization, persistence and deployment workflow "
        "changes. All 17 changed paths are site markup and styles.")
CODE = "G3 the change breaks the keyboard order of the menu in src/menu.js."
BODY = ("Closes #7\n\n<!-- pr-metadata:\n" + json.dumps(dict(assessments=dict(risk=dict(level="R2", rationale="Authorization and "
        "workflow changes.")))) + "\n-->\n")
SAID = ("the delivery review of PR #12 at aaaaaaaaaaaa was run 3 times and the gates its Not Ready named were measured again and "
        "hold; another run would say the same, and no step is left to the team")


def world(root, findings=(RISK,), *, parked=None, criteria=()):
    """Task #7 as the live record holds it: at development (or parked), the brief of its delivery review recorded as its gate
    correction on the unchanged head, its completion check Complete."""
    storage = Path(root) / "head.pr-evidence"
    evidence = save_bytes(storage.with_suffix(".review-evidence"), canonical(dict(pull=dict(body=BODY))))
    brief = save_bytes(storage, canonical(dict(assessment="s" * 64, criteria=list(criteria), findings=list(findings),
                                               gate="delivery-review", head=HEAD, issue=ISSUE, pr=PR, receipt="review-1")))
    state = new_state("org/repo")
    state.update(epoch=1, owner=dict(machine="m"))
    state["actions"]["review-1"] = dict(id="review-1", issue=ISSUE, stage="delivery-review", status="settled", pr=PR, head=HEAD,
                                        disposition="revision-required", evidence=evidence, assessment="s" * 64)
    state["actions"]["dev-1"] = dict(id="dev-1", issue=ISSUE, stage="development", status="settled", disposition="approved", head=HEAD)
    task = dict(stage="development", active=None, artifact="dev-1", rechecks={}, ownerReopened=[], resolved=[], gateFindings=[brief],
                correction=brief, gateCorrection=dict(head=HEAD, digest=brief), gateRechecked="review-1",
                publication=dict(pr=PR, head=HEAD, merged=False), completionCheck=dict(next="complete", head=HEAD, pr=PR, status="Complete"))
    if parked:
        task.update(stage="owner-decision", ownerDecision=dict(
            ask=False, asked="q" * 64, at=1, defect=True, governor="stop", noticed=True, receipt="p" * 64, resume="development",
            stage="delivery-review", head=HEAD, correction=brief, stopped=parked, reason=parked, examined=dict(kit="old", mark="old")))
    state.setdefault("tasks", {})[str(ISSUE)] = task
    state["stages"].update({f"{ISSUE}/development": ["dev-1"]})
    store = MemoryStore()
    store.state = state
    cfg = dict(machine="m", witness=str(Path(root) / "head"))
    return cfg, store, brief


def sweep(cfg, store):
    from kit.runtime.risk_correction import sweep as run
    said = io.StringIO()
    with contextlib.redirect_stderr(said):
        changed = run(cfg, store, store.read()[1], lambda: True)
    return changed, store.state["tasks"][str(ISSUE)], said.getvalue()


class RiskCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)

    def test_a_recorded_correction_that_is_only_a_risk_finding_takes_the_risk_recheck_once_and_no_developer(self):
        cfg, store, brief = world(self.root.name)
        changed, task, said = sweep(cfg, store)
        self.assertTrue(changed)
        self.assertEqual((task["stage"], task["riskRecheck"]["head"], task["rechecks"]["conformance"]),
                         ("conformance", HEAD, task["riskRecheck"]["digest"]))
        self.assertEqual((task["correction"], "gateCorrection" in task, task["deliveryRisk"]["state"]), (None, False, "asked"))
        self.assertIn("risk", said)
        self.assertEqual(task["deliveryRisk"]["published"], dict(level="R2", rationale="Authorization and workflow changes."))
        # a pass again finds no correction and asks nothing more
        before = json.dumps(store.state, sort_keys=True)
        self.assertFalse(sweep(cfg, store)[0])
        self.assertEqual(json.dumps(store.state, sort_keys=True), before)
        # the same finding recorded again on the same head is not asked a second time: the completion check measures the head
        asked = dict(task["riskRecheck"])
        task.update(stage="development", correction=brief, gateCorrection=dict(head=HEAD, digest=brief))
        again = sweep(cfg, store)[1]
        self.assertEqual((again["stage"], again["riskRecheck"], "gateCorrection" in again), ("verify-task-completion", asked, False))

    def test_a_correction_with_a_code_finding_beside_the_risk_finding_goes_to_a_developer_as_before(self):
        cfg, store, _ = world(self.root.name, (RISK, CODE))
        before = json.dumps(store.state, sort_keys=True)
        self.assertFalse(sweep(cfg, store)[0])
        self.assertEqual(json.dumps(store.state, sort_keys=True), before)
        cfg, store, _ = world(self.root.name, (RISK,), criteria=[dict(number=1, result="failed")])
        before = json.dumps(store.state, sort_keys=True)
        self.assertFalse(sweep(cfg, store)[0])
        self.assertEqual(json.dumps(store.state, sort_keys=True), before)

    def test_the_stop_of_a_spent_delivery_review_for_exactly_that_correction_is_lifted_and_no_other_stop_is(self):
        cfg, store, _ = world(self.root.name, parked=SAID)
        changed, task, said = sweep(cfg, store)
        self.assertTrue(changed)
        self.assertEqual((task["stage"], "ownerDecision" in task, task["riskRecheck"]["head"], task["deliveryRisk"]["state"]),
                         ("conformance", False, HEAD, "asked"))
        self.assertIn("Task #7", said)
        for name, stop in (("another reason", "the development turns were spent"), ("a question", SAID)):
            with self.subTest(name):
                cfg, store, _ = world(self.root.name, parked=stop)
                if name == "a question":
                    store.state["tasks"]["7"]["ownerDecision"]["productQuestion"] = True
                before = json.dumps(store.state, sort_keys=True)
                self.assertFalse(sweep(cfg, store)[0])
                self.assertEqual(json.dumps(store.state, sort_keys=True), before)
        cfg, store, _ = world(self.root.name, (RISK, CODE), parked=SAID)
        before = json.dumps(store.state, sort_keys=True)
        self.assertFalse(sweep(cfg, store)[0])
        self.assertEqual(json.dumps(store.state, sort_keys=True), before)


class ReleaseRepairsTests(unittest.TestCase):
    def test_the_release_repairs_that_run_before_the_governor_is_asked_lift_that_stop(self):
        from kit.runtime import scope_amendment
        with tempfile.TemporaryDirectory() as root:
            cfg, store, _ = world(root, parked=SAID)
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                self.assertTrue(scope_amendment.release_repairs(cfg, store, store.read()[1], lambda: True, clock=lambda: 5000))
            task = store.state["tasks"]["7"]
            self.assertEqual((task["stage"], "ownerDecision" in task, task["riskRecheck"]["head"]), ("conformance", False, HEAD))
