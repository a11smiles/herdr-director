"""A delivery review's Not Ready about the pull request's risk rationale goes to the risk recheck at the verdict."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from kit.runtime.delivery_publish import publish
from kit.runtime.plans import read_plan, save_bytes

import test_delivery_publish as base
from test_adjudication_routes import GateFixture

RISK = ("G20 PR metadata: assessments.risk.rationale attributes R2 to authorization, persistence and deployment workflow "
        "changes. All 17 changed paths are site markup, SCSS and presentation JavaScript.")
LANE = "G20 PR body: the body has no Lane: line."


class DeliveryRiskRoutingTests(unittest.TestCase):
    """The fixture of the verdict publication, with the Task finished at `complete` on the published head."""

    def setUp(self):
        base.DeliveryPublishTests.setUp(self)
        self.issue, self.head = str(self.row["issue"]), self.row["head"]
        self.archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        self.db.state.update(epoch=1, issueTeams={self.issue: "lead"}, stages={},
                             tasks={self.issue: dict(stage="complete", active=None, artifact="dev", rechecks={},
                                                     publication=dict(pr=50, head=self.head),
                                                     completionCheck=dict(next="complete", pr=50, head=self.head))})
        self.db.state["actions"].update(dev=dict(head=self.head), lead=dict(epoch=1, status="acknowledged"))

    def verdict(self, findings, *, results=("passed",), again=False):
        """Publish a Not Ready review with these findings; the Task's state afterwards."""
        criteria = [dict(number=1, result=result, evidence="read the page") for result in results]
        answer = dict(self.answer, criteria=criteria, findings=findings)
        digest = save_bytes(self.archive, json.dumps(answer).encode())
        name = ("b" if again else "a") * 64
        action = dict(self.action, id=name, disposition="revision-required", assessment=digest)
        self.db.state["actions"][name] = action
        self.db.state["jobs"][self.slot].pop("verdicts", None)
        write = Mock(return_value=dict(status="Not Ready", head=self.head, pr=50, issue=self.row["issue"]))
        self.assertTrue(publish(self.cfg, self.db, lambda: True, self.slot, self.row, name, measure=Mock(return_value=self.packet),
                                write=write))
        return self.db.state["tasks"][self.issue], name

    def test_a_finding_about_the_risk_rationale_asks_the_conformance_reviewer_and_not_a_developer(self):
        task, name = self.verdict([RISK])
        self.assertEqual((task["stage"], task["riskRecheck"]["head"], task["rechecks"]["conformance"]),
                         ("conformance", self.head, task["riskRecheck"]["digest"]))
        self.assertEqual((task.get("correction"), task.get("gateCorrection"), task.get("gateDecision")), (None, None, None))
        self.assertEqual(task["gateRechecked"], name)
        self.assertEqual((task["deliveryRisk"]["head"], task["deliveryRisk"]["state"]), (self.head, "asked"))

    def test_a_risk_finding_is_asked_once_for_a_head_and_its_digest_and_other_findings_go_the_installed_way(self):
        first, _ = self.verdict([RISK])
        self.assertEqual(first["stage"], "conformance")
        asked = dict(first["riskRecheck"])
        # the conformance reviewer answered and the completion check brought the Task back to `complete` on the same head
        first["stage"], first["rechecks"] = "complete", {}
        again, _ = self.verdict([RISK], again=True)
        self.assertEqual((again["stage"], again["riskRecheck"]), ("verify-task-completion", asked))
        again["stage"] = "complete"
        fresh, _ = self.verdict([LANE])
        self.assertEqual(fresh["stage"], "verify-task-completion")

    def test_a_risk_finding_after_the_recheck_the_completion_check_asked_goes_to_the_governor_as_one_case(self):
        task = self.db.state["tasks"][self.issue]
        task["riskRecheck"] = dict(head=self.head, digest="d" * 64, named=["the authorization area"])
        task, name = self.verdict([RISK])
        decision = task["gateDecision"]
        self.assertEqual((task["stage"], decision["gate"], decision["head"], decision["receipt"]),
                         ("adjudicate-delivery-gate", "risk", self.head, name))
        packet = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".pr-evidence"), decision["digest"]))
        self.assertEqual(packet["findings"], [RISK])
        self.assertEqual(task["deliveryRisk"]["state"], "governor")

    def test_a_failed_criterion_still_goes_to_the_developer_with_the_risk_finding(self):
        task, _ = self.verdict([RISK], results=("failed",))
        self.assertEqual((task["stage"], "riskRecheck" in task), ("development", False))


class RiskConfirmationTests(unittest.TestCase):
    """What the completion check does once the conformance reviewer answered the recheck the delivery verdict asked for."""
    KEPT = "Presentation changes only; the shared build output is untouched."

    def check(self, verdict_rationale, published=None):
        from kit.runtime import metadata_assessment as assessment
        import test_risk_area_grounding as grounding
        published = published or self.KEPT
        cfg, state, _, evidence, loaded = grounding.recorded(verdict_rationale, "R2")
        assessor = assessment.identity(grounding.TARGETS["conformance"])["id"]
        held = "Closes #7\n\n<!-- pr-metadata:\n" + json.dumps(dict(agents=[], assessments=dict(
            risk=dict(level="R2", assessor=assessor, rationale=published),
            confidence=dict(level="C2", assessor=assessment.identity(grounding.TARGETS["qa"])["id"])))) + "\n-->\n"
        state["tasks"]["7"].update(riskRecheck=dict(head=grounding.HEAD, digest="d"), deliveryRisk=dict(
            state="asked", head=grounding.HEAD, digest="e", review="r1", findings=[RISK],
            published=dict(level="R2", rationale=published)))
        write = Mock(return_value="new description")
        from unittest.mock import patch
        with patch.object(assessment, "recorded", loaded):
            return assessment.assess_task(cfg, state, 7, dict(root="/r"), 12, grounding.HEAD, dict(evidence=evidence, valid=True),
                                          held, Mock(), write=write, log=Mock()), write

    def test_a_rationale_the_conformance_reviewer_keeps_goes_to_the_governor_with_both_positions(self):
        found, write = self.check(self.KEPT)
        self.assertEqual((found["next"], found["finding"], found["review"]), ("confirm-task-risk", [RISK], "r1"))
        self.assertEqual((found["published"]["rationale"], found["confirmed"]["rationale"]), (self.KEPT, self.KEPT))
        write.assert_not_called()

    def test_a_rationale_the_conformance_reviewer_rewrites_is_written_and_the_review_is_made_again(self):
        found, write = self.check("Site markup and styling only; no authorization, data or workflow change.", self.KEPT)
        self.assertIs(found, True)
        self.assertTrue(write.called)

    def test_the_completion_check_that_confirms_the_risk_stops_the_task_at_the_governor_gate(self):
        import io
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        from kit.runtime import task_publication as tp
        import test_risk_area_grounding as grounding
        head = grounding.HEAD
        confirmed = dict(next="confirm-task-risk", pr=12, head=head, finding=[RISK], review="r1",
                         published=dict(level="R2", rationale="x"), confirmed=dict(level="R2", rationale="x"))
        state = dict(project="o/n", epoch=1, owner=dict(machine="m"), issueTeams={"7": "lead"}, tasks={"7": dict(
            stage="verify-task-completion", active=None, artifact="dev", publication=dict(pr=12, head=head), rechecks={},
            deliveryRisk=dict(state="asked", head=head, digest="e", review="r1", findings=[RISK], published=None),
            completionCheck=dict(next="complete", head=head, pr=12))},
            actions=dict(lead=dict(epoch=1, status="acknowledged"), dev=dict(head=head)))
        store = Mock()
        store.read.side_effect = lambda: ("tip", json.loads(json.dumps(state)))
        store.append.side_effect = lambda tip, live: state.update(live)
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), store, lambda: True,
                                         metadata=SimpleNamespace(flagged=set(), run=Mock()))
            self.addCleanup(service.close)
            with patch.object(tp, "project_binding", return_value=dict(slug="o/n", branch="main")), \
                    patch.object(tp.TaskPublication, "_follow_up"), patch("sys.stderr", io.StringIO()):
                service.advance(publish=Mock(), complete=Mock(return_value=confirmed))
        task = state["tasks"]["7"]
        self.assertEqual((task["stage"], task["gateDecision"]["gate"], task["deliveryRisk"]["state"]),
                         ("adjudicate-delivery-gate", "risk", "governor"))


class RiskCaseRulingTests(GateFixture):
    """The Governor's ruling on the one case of both positions ends it."""

    def case(self):
        from kit.runtime.delivery_publish import risk_case
        task = self.store.state["tasks"]["1"]
        task.update(publication=dict(head="a" * 40, pr=9))
        task.update(risk_case(task, pr=9, head="a" * 40, review="r1", findings=[RISK], published=dict(level="R2", rationale="x"),
                              confirmed=dict(level="R2", rationale="x"), storage=self.root / "head.pr-evidence"))

    def test_the_governor_is_asked_once_with_both_positions_and_a_ruling_to_correct_sends_the_task_to_development(self):
        self.case()
        asked = []
        ruling = dict(route="implement", choice="correct-within-approved-scope", closure="Rewrite the rationale.")
        with patch("builtins.print"):
            _, state = self.store.read()
            with patch.object(adj, "decide_case", side_effect=lambda *a, **k: asked.append(a[3]) or ruling):
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock())
        packet = asked[0]
        self.assertIn(RISK, packet["evidence"])
        self.assertIn("the conformance reviewer", packet["evidence"])
        task = self.store.state["tasks"]["1"]
        self.assertEqual((task["stage"], task["gateCorrection"]["head"], task["deliveryRisk"]["state"]),
                         ("development", "a" * 40, "governor"))
