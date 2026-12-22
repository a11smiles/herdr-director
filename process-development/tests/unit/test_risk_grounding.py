"""A published risk verdict is about the pull request's own files, and one that is not goes back to its reviewer."""
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kit.runtime import metadata_assessment as assessment
from kit.runtime import task_publication as tp
from kit.runtime.delivery_publish import route_rejected_delivery
from kit.runtime.dispatch import Refused, acknowledge, new_state
from kit.runtime.workflow import authorize_stage, begin_task, finish_stage

from test_metadata_assessment import HEAD, TARGETS, approved

FILES = ["apps/mobile/App.tsx", "apps/mobile/index.js", "apps/mobile/src/monitoring/sentry.ts"]
WRONG = "Migration 005 in the assessed PR diff deletes orphaned vision_values rows without archiving them."
RIGHT = "Client start-up wiring in apps/mobile/index.js and App.tsx; no auth, data or contract change."
MEASURED = dict(risk=dict(floor="R0"), confidence=dict(ceiling="C3"),
                attribution=dict(files={path: {} for path in FILES}, excluded=[]))


def block(rationale):
    held = dict(agents=[], assessments=dict(risk=dict(level="R3", assessor="reviewer", rationale=rationale),
                                            confidence=dict(level="C2", assessor="analyst")))
    return "Closes #7\n\n<!-- pr-metadata:\n" + json.dumps(held) + "\n-->\n"


def recorded(rationale, **task):
    state = dict(actions=dict(c=approved("conformance", "risk"), q=approved("qa")), tasks={"7": dict(stage="complete", **task)})
    cfg = dict(witness="/nowhere/head", targets=TARGETS)
    load = lambda storage, digest: json.dumps(dict(risk=dict(level="R3", rationale=rationale))).encode()
    return cfg, state, load


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                           *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class GroundingTests(unittest.TestCase):
    def test_a_rationale_is_grounded_when_every_file_and_migration_it_names_is_changed(self):
        self.assertEqual(assessment.ungrounded(WRONG, FILES), ["migration 005"])
        self.assertEqual(assessment.ungrounded("Touches apps/api/src/rls.test.ts and ci.yml.", FILES),
                         ["apps/api/src/rls.test.ts", "ci.yml"])
        for grounded in (RIGHT, "index.js starts Sentry.init and/or Sentry.wrap under apps/mobile; R1/R2 edge on Node.js 20.",
                         "Only src/monitoring/sentry.ts changes.", "UI and tests only.", ""):
            self.assertEqual(assessment.ungrounded(grounded, FILES), [], grounded)
        migrations = ["apps/api/migrations/005_foreign_keys.sql"]
        self.assertEqual(assessment.ungrounded("Migration 005 adds foreign keys; migration 006 is untouched.", migrations),
                         ["migration 006"])

    def test_the_floor_is_measured_over_the_change_and_not_the_default_branch_merged_into_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, "init", "-q", "-b", "main")
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text("{}")
            (root / "app.ts").write_text("1\n")
            git(root, "add", "-A"); git(root, "commit", "-qm", "base")
            base = git(root, "rev-parse", "HEAD")
            git(root, "checkout", "-qb", "task")
            (root / "app.ts").write_text("2\n"); git(root, "commit", "-qam", "task change")
            git(root, "checkout", "-qb", "side", base)
            (root / "side.test.ts").write_text("t\n"); git(root, "add", "-A"); git(root, "commit", "-qm", "task lineage")
            git(root, "checkout", "-q", "main")
            (root / "005_foreign_keys.sql").write_text("delete\n"); git(root, "add", "-A"); git(root, "commit", "-qm", "main moved")
            moved = git(root, "rev-parse", "HEAD")
            git(root, "checkout", "-q", "task")
            git(root, "merge", "-q", "--no-ff", "-m", "merge main", "main")
            git(root, "merge", "-q", "--no-ff", "-m", "merge the task's own lineage", "side")
            head = git(root, "rev-parse", "HEAD")
            rules = dict(settings_of=lambda project: {}, effective_project=lambda project: project,
                         risk_floor=lambda paths, settings: ("R0", ["tests"], []))
            with patch("kit.runtime.coaching_changes.metadata_rules", return_value=rules):
                whole = assessment.matrix_floor(root, base, head)
                own = assessment.matrix_floor(root, base, head, known=[moved, None, "refs/heads/absent"])
        self.assertEqual(sorted(whole["files"]), ["005_foreign_keys.sql", "app.ts", "side.test.ts"])
        self.assertEqual(sorted(own["files"]), ["app.ts", "side.test.ts"])

    def test_the_reviewer_is_told_its_files_and_a_verdict_about_another_file_is_refused_with_them(self):
        evidence = dict(floor="R0", domains=["user-interface"], rules=[], files=FILES)
        brief = assessment.risk_brief(evidence)
        self.assertIn("This pull request's own changes are 3 files: " + ", ".join(FILES), brief)
        self.assertIn("Commits merged in from the default branch are not its changes", brief)
        with self.assertRaisesRegex(Refused, "risk.rationale names migration 005, which this pull request does not change; "
                                             "its own changes are apps/mobile/App.tsx"):
            assessment.verify_risk(evidence, dict(risk=dict(level="R3", rationale=WRONG)))
        self.assertEqual(assessment.verify_risk(evidence, dict(risk=dict(level="R0", rationale=RIGHT)))["rationale"], RIGHT)
        # A change too large to list is not checked by name.
        self.assertEqual(assessment.verify_risk(dict(evidence, files=None), dict(risk=dict(level="R3", rationale=WRONG)))["level"], "R3")
        self.assertIn("Your earlier rationale named migration 005", assessment.recheck_brief(["migration 005"]))

    def test_a_recorded_rationale_about_other_files_is_never_published_and_its_reviewer_is_asked_once(self):
        cfg, state, load = recorded(WRONG)
        assess, notes = assessment.recorded(cfg, state, 7, HEAD, MEASURED, load=load)
        self.assertEqual((assess["risk"]["level"], assess["risk"]["rationale"]), ("R0", assessment.OUTSIDE_RISK))
        self.assertEqual(assessment.outside(notes), ["migration 005"])
        write = Mock(return_value="new description")
        with patch.object(assessment, "recorded", return_value=(assess, notes)):
            asked = assessment.assess_task(cfg, state, 7, dict(root="/r"), 12, HEAD, dict(evidence=MEASURED, valid=True),
                                           block(WRONG), Mock(), write=write, log=Mock())
            self.assertEqual(asked, dict(next="recheck-task-risk", named=["migration 005"]))
            write.assert_not_called()
            # Asked once on this head and still not grounded: the matrix floor is published in its place.
            state["tasks"]["7"]["riskRecheck"] = dict(head=HEAD, digest="d")
            lines = []
            self.assertIs(assessment.assess_task(cfg, state, 7, dict(root="/r"), 12, HEAD, dict(evidence=MEASURED, valid=True),
                                                 block(WRONG), Mock(), write=write, log=lines.append), True)
        self.assertEqual(write.call_args.args[3]["risk"]["rationale"], assessment.OUTSIDE_RISK)
        cfg, state, load = recorded(RIGHT)
        assess, notes = assessment.recorded(cfg, state, 7, HEAD, MEASURED, load=load)
        self.assertEqual((assess["risk"]["level"], assess["risk"]["rationale"], notes), ("R3", RIGHT, ["confidence from the ceiling C3"]))

    def test_the_sweep_holds_a_valid_block_whose_rationale_is_about_other_files_and_flags_its_task(self):
        measure = Mock(return_value=dict(valid=True, current=True, evidence=MEASURED))
        lines, write = [], Mock()
        outcome = assessment.repair_pull(dict(), dict(), dict(slug="o/n"), 12, HEAD, 7, measure=measure, write=write,
                                         log=lines.append, body=Mock(return_value=block(WRONG)))
        self.assertEqual((outcome, lines), ("ungrounded", [
            "PR #12 metadata held: the published risk rationale names migration 005, which the pull request does not change"]))
        self.assertEqual(assessment.repair_pull(dict(), dict(), dict(slug="o/n"), 12, HEAD, 7, measure=measure, write=write,
                                                log=lines.append, body=Mock(return_value=block(RIGHT))), "valid")
        write.assert_not_called()
        sweep = assessment.MetadataSweep(dict(), None, lambda: True, clock=lambda: 0)
        checkout = Mock()
        checkout.return_value.__enter__ = Mock(return_value=dict(slug="o/n"))
        checkout.return_value.__exit__ = Mock(return_value=False)
        with patch("sys.stderr", io.StringIO()):
            sweep.run(dict(slug="o/n"), dict(), pulls=lambda binding, state: [(12, HEAD, 7, False), (13, HEAD, 8, False)],
                      checkout=checkout, measure=measure, task=Mock(side_effect=["ungrounded", "valid"]))
        self.assertEqual(sweep.flagged, {"7"})


class RouteTests(unittest.TestCase):
    def state(self, **task):
        verdict = dict(action="review1", status="Not Ready", pr=12, head=HEAD, issue=7, assessment="a")
        held = dict(stage="complete", active=None, artifact="dev", publication=dict(pr=12, head=HEAD), rechecks={},
                    completionCheck=dict(next="complete", head=HEAD, pr=12))
        held.update(task)
        return dict(project="o/n", epoch=1, owner=dict(machine="m"), tasks={"7": held}, issueTeams={"7": "lead"},
                    actions=dict(lead=dict(epoch=1, status="acknowledged", reviewVerdict=verdict), dev=dict(head=HEAD)))

    def test_a_not_ready_that_passed_every_criterion_has_its_gates_measured_once(self):
        state = self.state()
        self.assertEqual(tp.returned_gate(state, "7", state["tasks"]["7"]), "review1")
        for change in (dict(gateRechecked="review1"), dict(publication=dict(pr=12, head="b" * 40)), dict(publication=None)):
            other = self.state(**change)
            self.assertIsNone(tp.returned_gate(other, "7", other["tasks"]["7"]), change)
        for field in ("criterionRejection", "qaRecheck"):
            other = self.state()
            other["actions"]["lead"][field] = "review1"
            self.assertIsNone(tp.returned_gate(other, "7", other["tasks"]["7"]))
        other = self.state()
        other["actions"]["lead"]["reviewVerdict"]["status"] = "Ready"
        self.assertIsNone(tp.returned_gate(other, "7", other["tasks"]["7"]))
        # The review's own route records the verdict it sends to the completion check.
        receipt = dict(state["actions"]["lead"]["reviewVerdict"])
        route_rejected_delivery(state, receipt, dict(criteria=[dict(result="passed")]), "/nowhere")
        self.assertEqual((state["tasks"]["7"]["stage"], state["tasks"]["7"]["gateRechecked"]), ("verify-task-completion", "review1"))

    def advance(self, state, result, flagged=()):
        store = Mock()
        store.read.side_effect = lambda: ("tip", json.loads(json.dumps(state)))
        store.append.side_effect = lambda tip, live: state.update(live)
        complete, publish = Mock(return_value=result), Mock()
        with tempfile.TemporaryDirectory() as tmp:
            metadata = SimpleNamespace(flagged=set(flagged), run=Mock())
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), store, lambda: True,
                                         metadata=metadata)
            self.addCleanup(service.close)
            with patch.object(tp, "project_binding", return_value=dict(slug="o/n", branch="main")), \
                    patch.object(tp.TaskPublication, "_follow_up"), patch("sys.stderr", io.StringIO()) as err:
                service.advance(publish=publish, complete=complete)
                service.advance(publish=publish, complete=complete)
            publish.assert_not_called()
            return complete, err.getvalue(), metadata.flagged

    def test_the_returned_task_goes_to_its_conformance_reviewer_when_its_risk_names_other_files(self):
        state = self.state()
        step = dict(next="recheck-task-risk", named=["migration 005"], pr=12, head=HEAD)
        complete, said, _ = self.advance(state, step)
        task = state["tasks"]["7"]
        self.assertEqual(complete.call_count, 1)
        self.assertEqual((task["stage"], task["gateRechecked"], task["riskRecheck"]["head"], task["riskRecheck"]["named"]),
                         ("conformance", "review1", HEAD, ["migration 005"]))
        self.assertEqual(task["rechecks"], dict(conformance=task["riskRecheck"]["digest"]))
        self.assertIn("Task #7 returns to conformance for its risk verdict: the recorded rationale names migration 005, "
                      "which PR #12 does not change", said)

    def test_a_returned_task_whose_gates_now_pass_and_a_flagged_one_are_measured_once_each(self):
        state = self.state()
        done = dict(next="complete", head=HEAD, pr=12)
        complete, _, _ = self.advance(state, done)
        self.assertEqual((complete.call_count, state["tasks"]["7"]["stage"], state["tasks"]["7"]["gateRechecked"]),
                         (1, "complete", "review1"))
        state = self.state(gateRechecked="review1")
        complete, _, flagged = self.advance(state, done, flagged={"7"})
        self.assertEqual((complete.call_count, flagged), (1, set()))
        # Measured already for its gates and once for its record (qaRecordRaised): nothing is owed again.
        complete, _, _ = self.advance(self.state(gateRechecked="review1", qaRecordRaised=HEAD), done)
        complete.assert_not_called()

    def test_the_risk_recheck_is_one_uncharged_conformance_turn_that_returns_to_the_completion_check(self):
        state = new_state("project"); state["epoch"] = 1
        begin_task(state, 31, ["AC-1"])
        def turn(stage, **fields):
            action = authorize_stage(state, 31, stage, 1)
            acknowledge(state, action["id"], 1, "t1")
            action.update(fields)
            finish_stage(state, 31, action["id"], 1, "approved")
            return action
        turn("plan"); development = turn("development", head=HEAD)
        turn("conformance", inputHead=HEAD); turn("qa", inputHead=HEAD)
        task = state["tasks"]["31"]
        task.update(stage="complete", artifact=development["id"], publication=dict(pr=12, head=HEAD))
        with tempfile.TemporaryDirectory() as tmp:
            task.update(tp.risk_recheck(task, dict(pr=12, head=HEAD, named=["migration 005"]), Path(tmp) / "pr-evidence"))
        digest = task["riskRecheck"]["digest"]
        action = authorize_stage(state, 31, "conformance", 1)
        self.assertEqual((action["cause"], action["riskRecheck"], action["ordinal"]), ("recheck/" + digest, digest, 2))
        acknowledge(state, action["id"], 1, "t1")
        action["inputHead"] = HEAD
        finish_stage(state, 31, action["id"], 1, "approved")
        self.assertEqual((task["stage"], task["rechecks"]), ("verify-task-completion", {}))


if __name__ == "__main__":
    unittest.main()
