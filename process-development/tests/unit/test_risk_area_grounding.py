"""A risk rationale that claims a risk area no changed file belongs to goes back to its reviewer, once for each head."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kit.runtime import metadata_assessment as assessment
from kit.runtime import task_publication as tp
from kit.runtime.delivery_publish import route_rejected_delivery

from test_metadata_assessment import HEAD, TARGETS, approved

REAL = assessment.recorded
SITE = ["site/index.html", "site/styles/hero.scss", "site/scripts/header.js"]
CLAIM = "Authorization, persistence and deployment workflow changes."
MEASURED = dict(risk=dict(floor="R0"), confidence=dict(ceiling="C3"), attribution=dict(files={path: {} for path in SITE}, excluded=[]))


CONFIGURED = dict(R2={"authorization": ["apps/api/src/auth/**"], "persistence": ["db/migrations/**"],
                      "ci-cd": [".github/workflows/**"]})


def project(riskPaths=CONFIGURED):
    """A checkout whose project.json configures the risk paths: the only definition of what grounds a risk area."""
    root = Path(tempfile.mkdtemp(dir="/private/tmp"))
    (root / ".process").mkdir()
    (root / ".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/n"), prMetadata=dict(riskPaths=riskPaths))))
    return str(root)


def recorded(rationale, level="R2", files=SITE, paths=CONFIGURED, **task):
    state = dict(actions=dict(c=approved("conformance", "risk"), q=approved("qa")), tasks={"7": dict(stage="complete", **task)})
    cfg = dict(witness="/nowhere/head", targets=TARGETS, worktree=project(paths))
    load = lambda storage, digest: json.dumps(dict(risk=dict(level=level, rationale=rationale))).encode()
    evidence = dict(MEASURED, attribution=dict(files={path: {} for path in files}, excluded=[]))
    real = REAL
    return cfg, state, real(cfg, state, 7, HEAD, evidence, load=load), evidence, lambda *a, **k: real(*a, **k, load=load)


class RiskAreaGroundingTests(unittest.TestCase):
    def test_a_raised_level_whose_rationale_claims_areas_no_changed_file_belongs_to_is_not_published(self):
        cfg, state, (assess, notes), *_ = recorded(CLAIM)
        self.assertEqual((assess["risk"]["level"], assess["risk"]["rationale"]), ("R0", assessment.OUTSIDE_RISK))
        self.assertEqual(assessment.outside(notes), ["the authorization area", "the persistence area"])
        # areas a changed file belongs to, a negation, and a level at the floor are grounded
        for rationale, level, files in ((CLAIM, "R2", ["apps/api/src/auth/guard.ts", "db/migrations/001_users.sql",
                                                       ".github/workflows/deploy.yml"]),
                                        ("No auth, data or contract change.", "R2", SITE), (CLAIM, "R0", SITE)):
            _, _, (assess, notes), *_ = recorded(rationale, level, files)
            self.assertEqual((assess["risk"]["level"], assessment.outside(notes)), (level, []), rationale)

    def test_a_claimed_area_the_project_configures_no_paths_for_is_never_flagged(self):
        # no guessing from words: nothing is flagged without configured paths, and the words of other things are no claim
        for rationale, paths in ((CLAIM, {}), (CLAIM, dict(R2={"ci-cd": [".github/workflows/**"]})),
                                 ("Author-facing copy and the onboarding workflow of the JSON schema.", CONFIGURED),
                                 ("The release signing workflow keeps its behaviour.", CONFIGURED)):
            _, _, (assess, notes), *_ = recorded(rationale, "R2", SITE, paths)
            self.assertEqual((assessment.outside(notes), assess["risk"]["rationale"]), ([], rationale), rationale)

    def test_a_signing_workflow_pull_request_grounds_the_area_its_rationale_names(self):
        files = [".github/workflows/release-sign.yml", "scripts/sign.sh"]
        _, _, (assess, notes), *_ = recorded("Changes the ci-cd pipeline that signs releases.", "R2", files)
        self.assertEqual((assessment.outside(notes), assess["risk"]["level"]), ([], "R2"))
        _, _, (assess, notes), *_ = recorded("Changes the ci-cd pipeline that signs releases.", "R2", SITE)
        self.assertEqual(assessment.outside(notes), ["the ci-cd area"])

    def test_the_task_is_asked_for_a_fresh_risk_verdict_once_for_a_head_and_then_the_verdict_stands(self):
        cfg, state, _, evidence, loaded = recorded(CLAIM)
        write = Mock(return_value="new description")
        measured = dict(evidence=evidence, valid=True)
        held = "Closes #7\n\n<!-- pr-metadata:\n" + json.dumps(dict(agents=[], assessments=dict(
            risk=dict(level="R2", assessor="reviewer", rationale=CLAIM),
            confidence=dict(level="C2", assessor="analyst")))) + "\n-->\n"
        patched = patch.object(assessment, "recorded", loaded)
        patched.start()
        self.addCleanup(patched.stop)
        asked = assessment.assess_task(cfg, state, 7, dict(root="/r"), 12, HEAD, measured, held, Mock(), write=write, log=Mock())
        self.assertIsInstance(asked, dict)
        self.assertEqual((asked["next"], len(asked["named"])), ("recheck-task-risk", 2))
        write.assert_not_called()
        state["tasks"]["7"]["riskRecheck"] = dict(head=HEAD, digest="d")
        again = assessment.assess_task(cfg, state, 7, dict(root="/r"), 12, HEAD, measured, held, Mock(), write=write, log=Mock())
        self.assertNotIsInstance(again, dict)
        _, _, (assess, _), *_ = recorded(CLAIM, riskRecheck=dict(head=HEAD, digest="d"))
        self.assertEqual((assess["risk"]["level"], assess["risk"]["rationale"]), ("R2", CLAIM))

    def test_the_returned_task_goes_to_its_conformance_reviewer_and_not_to_a_developer(self):
        cfg, state, _, evidence, loaded = recorded(CLAIM)
        with patch.object(assessment, "recorded", loaded):
            asked = assessment.assess_task(cfg, state, 7, dict(root="/r"), 12, HEAD, dict(evidence=evidence, valid=True), "body",
                                           Mock(), write=Mock(), log=Mock())
        self.assertIsInstance(asked, dict)
        verdict = dict(action="review1", status="Not Ready", pr=12, head=HEAD, issue=7, assessment="a")
        state = dict(project="o/n", epoch=1, owner=dict(machine="m"), issueTeams={"7": "lead"}, tasks={"7": dict(
            stage="complete", active=None, artifact="dev", publication=dict(pr=12, head=HEAD), rechecks={},
            completionCheck=dict(next="complete", head=HEAD, pr=12))},
            actions=dict(lead=dict(epoch=1, status="acknowledged", reviewVerdict=verdict), dev=dict(head=HEAD)))
        route_rejected_delivery(state, verdict, dict(criteria=[dict(result="passed")]), "/nowhere")
        store = Mock()
        store.read.side_effect = lambda: ("tip", json.loads(json.dumps(state)))
        store.append.side_effect = lambda tip, live: state.update(live)
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), store, lambda: True,
                                         metadata=SimpleNamespace(flagged=set(), run=Mock()))
            self.addCleanup(service.close)
            with patch.object(tp, "project_binding", return_value=dict(slug="o/n", branch="main")), \
                    patch.object(tp.TaskPublication, "_follow_up"), patch("sys.stderr", io.StringIO()):
                service.advance(publish=Mock(), complete=Mock(return_value=dict(asked, pr=12, head=HEAD)))
        task = state["tasks"]["7"]
        self.assertEqual((task["stage"], task["riskRecheck"]["head"], task.get("correction")), ("conformance", HEAD, None))
