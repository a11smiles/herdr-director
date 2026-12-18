"""A correct-requirement verdict is worked by the business analyst, beside the teams, and never restructures."""
from contextlib import contextmanager
from functools import partial
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import requirement_correction as rc
from kit.runtime.analyst import task_review
from kit.runtime.authority import canonical
from kit.runtime.director import seat_held
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.prior_work import planning_review
from test_effects import MemoryStore

REVISION = "a" * 40
REVIEW = "f" * 64
UNNUMBERED = "### Outcome\n\nThe app reports to Sentry.\n\n### Acceptance criteria\n\n- [ ] Sentry is initialized.\n\n### Context\n\n- Parent: #2\n"
NUMBERED = UNNUMBERED.replace("- [ ] Sentry", "- [ ] 1. Sentry")
CORRECTED = NUMBERED.replace("initialized.\n", "initialized.\n- [ ] 2. The sign-in verify response returns user { id, role }.\n")
TASK = "Return the user.\n\n### Acceptance criteria\n\n- [ ] 1. verify returns the account's { id, role }.\n"
TASK_CORRECTED = TASK + "- [ ] 2. verify fails with no-account when the lookup finds none.\n"
ANSWER = "Option 2. The user is shared by context."


def context():
    return dict(requirement=dict(number=32, criteria=[]),
                tasks=[dict(number=157, state="open"), dict(number=158, state="open"), dict(number=601, state="open")],
                questions=[dict(number=518, title="Where does the web app get the user?", body="...",
                                ownerComments=[dict(id=77, body=ANSWER)])])


def verdict():
    findings = [dict(issue=32, reason="The answer to #518 is carried by no Requirement criterion."),
                dict(issue=601, reason="The criteria do not say what verify does when no account is found."),
                dict(issue=157, reason="#157 holds two independent outcomes."),
                dict(issue=158, reason="No budget is recorded.")]
    return dict(requirement=32, ready=False, next="correct-requirement", receipt=REVIEW, findings=findings,
                gaps=[dict(issue=32, reason=rc.UNWRITTEN), dict(issue=518, reason="owner answer needs a current written criterion citation"),
                      *findings],
                questionRoutes=[dict(issue=518, parent=32, criteria=[], role="business-analyst", answerComment=77,
                                     next=rc.INCORPORATE)])


class CorrectionCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = MemoryStore()
        self.cfg = dict(project="o/r", machine="m", worktree="/wt", witness=scratch.name + "/head",
                        targets={"requirement-review": dict(harness="claude", role="business-analyst")})
        self.archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        evidence = save_bytes(self.archive, canonical(dict(context=context(), head=REVISION)))
        self.store.state.update(project="o/r", owner=dict(machine="m", terminal="t1"), tasks={"157": dict(stage="qa")},
                                stages={"32/requirement-review": [REVIEW]},
                                actions={REVIEW: dict(id=REVIEW, issue=32, stage="requirement-review", status="settled",
                                                      disposition="approved", evidence=evidence, epoch=1, ordinal=1)})
        self.binding = dict(slug="o/r", branch="main", root="/r", project={})
        self.bodies = {32: UNNUMBERED, 158: TASK, 601: TASK}
        self.sent, self.writes, self.asked, self.out = [], [], [], io.StringIO()

    def read(self, args):
        path = args[1].removeprefix("repos/o/r/issues/")
        if path.endswith("/parent"):
            return dict(number=2, title="Observability", body="Observe the product.", type=dict(name="Feature"))
        number = int(path)
        return dict(number=number, title=f"Issue {number}", body=self.bodies[number], state="open",
                    type=dict(name="Requirement" if number == 32 else "Task"))

    def launch(self, cfg, store, enabled, source, head, spec, command, files, row, *, writable):
        self.sent.append(dict(role=spec["role"], packet=json.loads(files["packet.json"]), row=dict(row), writable=writable))
        return "t9"

    def number(self, binding, issue):
        if self.bodies[issue] == UNNUMBERED:
            self.bodies[issue] = NUMBERED
            return True
        return False

    def write(self, binding, issue, body, head, fence):
        fence()
        self.bodies[issue] = body
        self.writes.append(issue)

    def step(self, result=None, **options):
        @contextmanager
        def checkout(binding):
            yield dict(root="/src")
        review = lambda packet: planning_review(self.cfg, self.store, self.binding, packet, lambda: True, None, subject=rc.SUBJECT,
                                                stage=rc.STAGE, archive_name=rc.ARCHIVE, brief=rc.BRIEF,
                                                report_fields=("bodies", "question"), checkout=checkout, send=self.launch)
        options.setdefault("waits", lambda *a, **k: False)
        with patch("kit.runtime.prior_work.git", return_value=REVISION), \
                patch("kit.runtime.harness.launch_argv", side_effect=lambda harness, role, brief, model: [harness, role, brief]):
            return rc.advance(self.cfg, self.store, self.binding, 32, lambda: True, result, read=self.read, review=review,
                              write=self.write, number=self.number, head=lambda binding: REVISION, answer=lambda row: None,
                              ask=lambda *a: self.asked.append(a[-1]), out=self.out, clock=lambda: 100, **options)

    def settle(self, report, disposition="approved"):
        """Record the analyst's settlement the way the broker does once verify_correction accepts the report."""
        state = self.store.state
        row = state["actions"][state["requirementCorrections"]["32"]["action"]]
        packet = json.loads(read_plan(self.archive, row["evidence"]))
        if disposition == "approved":
            rc.verify_correction(packet, row, report, disposition)
            row["assessment"] = save_bytes(self.archive, canonical(report))
        row.update(status="settled", disposition=disposition)
        return packet


class CorrectionTests(CorrectionCase):
    def test_the_verdict_is_dispatched_once_to_the_analyst_beside_the_teams_then_written_and_reviewed_again(self):
        self.assertIsNone(self.step())  # nothing is under way and there is no verdict to work
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.assertEqual(self.step(), rc.CORRECTING)
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        # one analyst session, on the lowest Task nobody started, read-only, with the recorded answer
        self.assertEqual([(row["role"], row["writable"]) for row in self.sent], [("business-analyst", False)])
        packet = self.sent[0]["packet"]
        self.assertEqual((packet["correction"], packet["requirement"]["body"]), (158, NUMBERED))
        self.assertEqual([row["number"] for row in packet["tasks"]], [158, 601])
        self.assertEqual(packet["answers"], [dict(question=518, title="Where does the web app get the user?", comment=77, text=ANSWER)])
        # the split of the Task under work is no item, and neither is anything about that Task
        self.assertEqual([row["issue"] for row in packet["items"]], [32, 32, 601, 158])
        self.assertNotIn("independent outcomes", json.dumps(packet["items"]))
        log = self.out.getvalue()
        self.assertIn("Requirement #32: the process numbered its written acceptance criteria", log)
        self.assertEqual(log.count("Requirement #32 correction dispatched: #32 the owner's answer to Question #518 is in no written "
                                   "criterion of the Requirement; #32 The answer to #518"), 1)
        # it holds no team slot while it runs
        action = self.store.state["actions"][self.store.state["requirementCorrections"]["32"]["action"]]
        self.assertEqual((action["planningSubject"], action["issue"], action["status"]), ("correction", 158, "launched"))
        self.assertFalse(seat_held(dict(self.store.state, epoch=action["epoch"]), 158))
        # the settled descriptions are written through the issue editor and the Requirement goes back to review
        self.settle(dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED), dict(issue=601, body=TASK_CORRECTED)]))
        self.assertEqual(self.step(), rc.REVIEWING)
        self.assertEqual((self.writes, self.bodies[32], self.bodies[601]), ([32, 601], CORRECTED, TASK_CORRECTED))
        self.assertIn("Requirement #32 corrected: #32, #601 rewritten by the business analyst", self.out.getvalue())
        self.assertIsNone(self.step())  # the changed text is now the review's to judge
        # a later review that proposes the missing Tasks asks for no rewrite: a description cannot supply a Task
        later = dict(verdict(), receipt=REVIEW, proposedTasks=2, questionRoutes=[], findings=[dict(issue=32, reason="Criterion 2 has no owning Task.")],
                     gaps=[dict(issue=32, criterion=2, reason="missing implementation coverage"), dict(issue=32, reason="Criterion 2 has no owning Task.")])
        self.store.state["requirementCorrections"]["32"]["review"] = "earlier"
        self.assertIsNone(self.step(later))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.store.state["requirementCorrections"]["32"]["turns"], 1)

    def test_a_report_that_restructures_is_refused_and_a_missing_decision_becomes_a_question_not_a_guess(self):
        self.step(verdict())
        packet = self.settle(dict(requirement=32, question=dict(title="Is signing required?", body="Options: sign, or shape check.")))
        row = self.store.state["actions"][self.store.state["requirementCorrections"]["32"]["action"]]
        for name, report in (("drops a criterion", dict(requirement=32, bodies=[dict(issue=32, body=NUMBERED.replace(
                                 "- [ ] 1. Sentry is initialized.", "- [ ] 1. Other."), ), dict(issue=601, body="### Acceptance criteria\n")])),
                             ("drops a section", dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED.replace("### Context", "### Notes"))])),
                             ("a Task under work", dict(requirement=32, bodies=[dict(issue=157, body=TASK_CORRECTED)])),
                             ("unchanged", dict(requirement=32, bodies=[dict(issue=32, body=NUMBERED)])),
                             ("a new issue", dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED)], newTasks=[])),
                             ("nothing", dict(requirement=32))):
            with self.subTest(name), self.assertRaises(Refused):
                rc.verify_correction(packet, row, report, "approved")
        raised = []
        self.assertEqual(self.step(raise_question=lambda *a: raised.append(a[4:])), rc.QUESTION)
        self.assertEqual((self.writes, raised[0][0], raised[0][3]["title"]), ([], 158, "Is signing required?"))
        # the open Question holds the correction: no second analyst turn builds on a default
        self.assertEqual(self.step(verdict(), waits=lambda *a, **k: True), rc.QUESTION)
        self.assertEqual(len(self.sent), 1)

    def test_three_turns_are_tried_and_then_the_owner_is_told_once(self):
        for turn in range(3):
            self.assertEqual(self.step(verdict()), rc.CORRECTING)
            self.settle(None, disposition="interrupted")
            self.assertEqual(self.step(), rc.CORRECTING)  # the failed turn is closed
            self.bodies[601] = TASK + f"\nNote {turn}.\n"  # a changed text is a new measurement
        self.assertEqual(self.step(verdict()), rc.OWNER)
        self.assertEqual(self.step(verdict()), rc.OWNER)
        self.assertEqual((len(self.sent), len(self.asked)), (3, 1))


class TaskVerdictTests(unittest.TestCase):
    def review(self, issue, result, state=None):
        store = MemoryStore()
        store.state.update(project="o/r", owner=dict(machine="m"), **(state or {}))
        binding = dict(slug="o/r", root="/r", project=dict(tracker=dict(requirementCoverage=True)))
        steps = []
        def correct(given=None):
            steps.append(given)
            return rc.CORRECTING if given else None
        ready = Mock(return_value=dict(ready=True, gaps=[], size=dict(requirement=32)))
        with patch("kit.runtime.scope_intake.adopted_until", return_value=0):
            found = task_review(dict(machine="m"), store, binding, issue, lambda: True, None, ready=ready, correct=correct,
                                review=lambda *a: dict(result, taskCriteria={"157": "x", "158": "y", "600": "z", "601": "w"}))
        return found, steps

    def test_another_task_s_finding_never_holds_this_task_and_its_own_is_sent_for_correction(self):
        result = dict(verdict(), gaps=[gap for gap in verdict()["gaps"] if gap["issue"] in (157, 158, 601)], questionRoutes=[])
        found, steps = self.review(600, result)
        self.assertEqual((found["ready"], found["next"], found["gaps"]), (True, "ready", []))
        self.assertEqual(steps, [None])
        found, steps = self.review(601, result)
        self.assertEqual((found["ready"], found["next"]), (False, rc.CORRECTING))
        self.assertEqual([gap["issue"] for gap in found["gaps"]], [601])
        self.assertEqual([gap["issue"] for gap in steps[1]["gaps"]], [601])
        # the Requirement's own gaps and an owed answer hold every Task under it
        found, _ = self.review(600, verdict())
        self.assertEqual((found["ready"], [gap["issue"] for gap in found["gaps"]]), (False, [32, 518, 32]))
