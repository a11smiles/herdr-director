"""A correct-requirement verdict is worked by the business analyst, beside the teams, and never restructures."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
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
TASK_CORRECTED = TASK.replace("the account's { id, role }.", "the account's { id, role } and fails with no-account when none is found.")
TASK_GROWN = TASK + "- [ ] 2. verify fails with no-account when the lookup finds none.\n"
SOURCE = [dict(issue=32, criterion=2, question=518)]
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
        self.sent, self.writes, self.asked, self.notes, self.out, self.now = [], [], [], [], io.StringIO(), 100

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
                              out=self.out, clock=lambda: self.now,
                              comment=lambda issue, text: self.notes.append((issue, text)), **options)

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
        self.assertEqual(packet["answers"], [dict(question=518, title="Where does the web app get the user?", comment=77, text=ANSWER, criteria=[])])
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
        self.settle(dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED), dict(issue=601, body=TASK_CORRECTED)], added=SOURCE))
        self.assertEqual(self.step(), rc.REVIEWING)
        self.assertEqual((self.writes, self.bodies[32], self.bodies[601]), ([32, 601], CORRECTED, TASK_CORRECTED))
        self.assertIn("Requirement #32 corrected: #32, #601 rewritten by the business analyst", self.out.getvalue())
        self.assertIsNone(self.step())  # the changed text is now the review's to judge
        self.assertEqual(self.notes, [])  # every added criterion named its source
        # a later review that proposes the missing Tasks asks for no rewrite: a description cannot supply a Task
        later = dict(verdict(), receipt=REVIEW, proposedTasks=2, questionRoutes=[], findings=[dict(issue=32, reason="Criterion 2 has no owning Task.")],
                     gaps=[dict(issue=32, criterion=2, reason="missing implementation coverage"), dict(issue=32, reason="Criterion 2 has no owning Task.")])
        self.store.state["requirementCorrections"]["32"]["review"] = "earlier"
        self.assertIsNone(self.step(later))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.store.state["requirementCorrections"]["32"]["turns"], 1)

    def test_a_task_registered_and_nothing_more_is_corrected_and_its_registration_is_withdrawn(self):
        state = self.store.state
        blank = dict(stage="plan", criteria=["verify returns the account"], resolved=[], active=None, correction=None, scope_evidence="e")
        state["tasks"].update({"601": dict(blank), "158": dict(blank, candidatePlan="p" * 64)})
        state["taskRecovery"] = {"601": dict(issue=601, next="dispatch", source="s", admissionHold="Task #601 requires correct-requirement")}
        self.assertEqual(rc.unstarted_tasks(self.store.state, context()), [601])  # #158 has a drafted plan: a team took it up
        # a lead that is out is a team at work, though no stage has had a turn; its settled lead is not
        state["actions"]["lead"] = dict(id="lead", issue=601, stage="issue-team", status="acknowledged", epoch=1)
        state["issueTeams"] = {"601": "lead"}
        self.assertEqual(rc.unstarted_tasks(self.store.state, context()), [])
        self.assertEqual(rc.withdraw(self.cfg, self.store, self.binding, lambda: True, {601}, out=self.out), [])
        state["actions"]["lead"].update(status="settled", disposition="interrupted")
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        packet = self.sent[0]["packet"]
        # the registered Task that never had a team is the anchor and an item, like a Task never registered
        self.assertEqual((packet["correction"], [row["number"] for row in packet["tasks"]]), (601, [601]))
        state = self.store.state
        self.assertEqual((sorted(state["tasks"]), state["taskRecovery"]), (["157", "158"], {}))
        self.assertEqual(self.out.getvalue().count("Task #601: its registration is withdrawn while the business analyst corrects"), 1)
        # registered again while the analyst writes, it is withdrawn once more when its criteria are rewritten
        self.store.state["tasks"]["601"] = dict(blank)
        self.settle(dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED), dict(issue=601, body=TASK_CORRECTED)], added=SOURCE))
        self.assertEqual(self.step(), rc.REVIEWING)
        self.assertEqual((self.writes, sorted(self.store.state["tasks"])), ([32, 601], ["157", "158"]))

    def test_a_report_that_restructures_is_refused_and_a_missing_decision_becomes_a_question_not_a_guess(self):
        self.step(verdict())
        packet = self.settle(dict(requirement=32, question=dict(title="Is signing required?", body="Options: sign, or shape check.")))
        row = self.store.state["actions"][self.store.state["requirementCorrections"]["32"]["action"]]
        for name, report in (("drops a criterion", dict(requirement=32, bodies=[dict(issue=32, body=NUMBERED.replace(
                                 "- [ ] 1. Sentry is initialized.", "- [ ] 1. Other."), ), dict(issue=601, body="### Acceptance criteria\n")])),
                             ("drops a section", dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED.replace("### Context", "### Notes"))])),
                             ("a Task under work", dict(requirement=32, bodies=[dict(issue=157, body=TASK_CORRECTED)])),
                             ("a criterion from a review finding alone", dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED)])),
                             ("a criterion no existing text states", dict(requirement=32, bodies=[dict(issue=601, body=TASK_GROWN)], added=[
                                 dict(issue=601, criterion=2, quote="verify fails with no-account")])),
                             ("a Question nobody answered", dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED)], added=[
                                 dict(issue=32, criterion=2, question=999)])),
                             ("a source for nothing added", dict(requirement=32, bodies=[dict(issue=601, body=TASK_CORRECTED)], added=SOURCE)),
                             ("unchanged", dict(requirement=32, bodies=[dict(issue=32, body=NUMBERED)])),
                             ("a new issue", dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED)], added=SOURCE, newTasks=[])),
                             ("nothing", dict(requirement=32))):
            with self.subTest(name), self.assertRaises(Refused):
                rc.verify_correction(packet, row, report, "approved")
        # a criterion the existing text already states may be added, naming that text
        rc.verify_correction(packet, row, dict(requirement=32, bodies=[dict(issue=32, body=NUMBERED.replace(
            "initialized.\n", "initialized.\n- [ ] 2. The app reports to Sentry.\n"))], added=[
                dict(issue=32, criterion=2, quote="The app reports to Sentry.")]), "approved")
        raised = []
        self.assertEqual(self.step(raise_question=lambda *a: raised.append(a[4:])), rc.QUESTION)
        self.assertEqual((self.writes, raised[0][0], raised[0][3]["title"]), ([], 158, "Is signing required?"))
        # the open Question holds the correction: no second analyst turn builds on a default
        self.assertEqual(self.step(verdict(), waits=lambda *a, **k: True), rc.QUESTION)
        self.assertEqual(len(self.sent), 1)

    def test_a_criterion_an_earlier_correction_added_without_a_source_stays_and_is_noted_once_for_the_program_manager(self):
        self.step(verdict())
        row = self.store.state["actions"][self.store.state["requirementCorrections"]["32"]["action"]]
        # written before additions had to name their source: the report is taken as it was recorded
        row.update(status="settled", disposition="approved",
                   assessment=save_bytes(self.archive, canonical(dict(requirement=32, bodies=[dict(issue=32, body=CORRECTED)]))))
        self.assertEqual(self.step(), rc.REVIEWING)
        self.assertEqual(self.bodies[32], CORRECTED)
        self.step()
        self.step(verdict())
        self.assertEqual(len(self.notes), 1)
        issue, text = self.notes[0]
        self.assertEqual(issue, 32)
        self.assertIn('Program manager: criterion 2 ("The sign-in verify response returns user { id, role }.") of this Requirement '
                      "was added by the business analyst's criteria correction", text)
        self.assertIn("leaves it as written", text)
        self.assertEqual(self.bodies[32], CORRECTED)  # nothing is removed by the process
        self.assertIn("Requirement #32: criterion 2 came from a review finding, not an owner answer; noted for the program manager",
                      self.out.getvalue())

    def test_a_turn_dispatched_for_missing_tasks_ends_without_asking_anyone(self):
        self.step(verdict())
        # its review proposed the missing Tasks: a question about scheduling them is the program manager's, not a product decision
        review = self.store.state["actions"][REVIEW]
        review["assessment"] = save_bytes(self.archive, canonical(dict(newTasks=[dict(title="Show telemetry arriving")], questions=[])))
        self.settle(dict(requirement=32, question=dict(title="Must criteria 2 and 4 be delivered this iteration?", body="Scheduling.")))
        raised = []
        self.assertIsNone(self.step(raise_question=lambda *a: raised.append(a)))
        self.assertEqual((raised, self.asked, self.store.state["requirementCorrections"]["32"]["status"]), ([], [], "closed"))
        self.assertIn('Requirement #32 correction ended: its question ("Must criteria 2 and 4 be delivered this iteration?") is about '
                      "the Tasks its review proposed", self.out.getvalue())
        # and the review that proposes Tasks starts no further turn
        self.assertIsNone(self.step(dict(verdict(), proposedTasks=1, questionRoutes=[],
                                         gaps=[gap for gap in verdict()["gaps"] if gap["issue"] == 32 and gap["reason"] != rc.UNWRITTEN],
                                         findings=[gap for gap in verdict()["findings"] if gap["issue"] == 32])))
        self.assertEqual(len(self.sent), 1)

    def test_three_turns_are_tried_then_a_fault_is_logged_once_nobody_is_asked_and_a_changed_item_is_tried_after_the_wait(self):
        for turn in range(4):  # the first turn numbers the criteria, so its item set is another one
            self.assertEqual(self.step(verdict()), rc.CORRECTING)
            self.settle(None, disposition="interrupted")
            self.assertEqual(self.step(), rc.CORRECTING)  # the failed turn is closed
            self.bodies[601] = TASK + f"\nNote {turn}.\n"  # a changed text is a new measurement
        self.assertEqual(self.step(verdict()), rc.OWNER)
        self.assertEqual(self.step(verdict()), rc.OWNER)
        self.assertEqual((len(self.sent), self.asked), (4, []))
        self.assertEqual(self.out.getvalue().count("Requirement correction fault: Requirement #32"), 1)
        self.assertTrue(self.store.state["requirementCorrections"]["32"]["faultItems"])
        # the same items wait out the growing backoff, then are tried again: a ruling fault says so until the criterion is amended
        self.now += rc.BACKOFF - 1
        self.assertEqual(self.step(verdict()), rc.OWNER)
        self.now += rc.BACKOFF * 10
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.assertEqual(len(self.sent), 5)

    def test_a_different_set_of_items_starts_at_zero_and_is_sent_to_the_analyst_at_once_even_when_the_last_set_is_spent(self):
        """Live #134: eight tries spent on older findings held back the next finding set, only logged as a new fault."""
        self.bodies[32] = NUMBERED
        for turn in range(3):
            self.assertEqual(self.step(verdict()), rc.CORRECTING)
            self.settle(None, disposition="interrupted")
            self.assertEqual(self.step(), rc.CORRECTING)
            self.bodies[601] = TASK + f"\nNote {turn}.\n"
        self.store.state["requirementCorrections"]["32"]["rulingTries"] = {"518": rc.RULING_TRIES}  # no ruling is owed any more
        self.assertEqual(self.step(verdict()), rc.OWNER)
        later = dict(verdict(), questionRoutes=[], findings=[dict(issue=601, reason="Task #601 says Blocked by #158 but has no native dependency.")],
                     gaps=[dict(issue=601, reason="Task #601 says Blocked by #158 but has no native dependency.")])
        self.assertEqual(self.step(later), rc.CORRECTING)
        self.assertEqual(len(self.sent), 4)
        row = self.store.state["requirementCorrections"]["32"]
        self.assertEqual(row["turns"], 1)

    def test_an_owner_ruling_in_no_criterion_has_its_own_turns_then_one_process_defect_line_and_nobody_is_asked(self):
        """Live #134 Question #910: the ruling is never refused for the tries spent on the same Requirement's other findings."""
        self.bodies[32] = NUMBERED
        items, _ = rc.correction_items(self.store.state, context(), verdict())
        key = rc.items_key(items)
        self.store.state["requirementCorrections"] = {"32": dict(turns=8, turnsFor=key, at=self.now, status="closed", rulingTries={})}
        self.assertEqual(self.step(verdict()), rc.CORRECTING)  # spent turns, unwritten ruling: sent at once
        self.assertEqual(len(self.sent), 1)
        row = self.store.state["requirementCorrections"]["32"]
        self.assertEqual(row["rulingTries"], {"518": 1})
        self.store.state["requirementCorrections"]["32"].update(status="closed", action=None, rulingTries={"518": rc.RULING_TRIES})
        self.assertEqual(self.step(verdict()), rc.OWNER)
        self.assertEqual(self.step(verdict()), rc.OWNER)
        self.assertEqual((len(self.sent), self.asked), (1, []))
        self.assertEqual(self.out.getvalue().count("Process defect: Requirement #32: the owner's answer to Question #518"), 1)

    def test_a_reworded_finding_is_the_same_set_and_a_churning_reviewer_cannot_spin_more_than_the_hourly_dispatches(self):
        # the bound is rc.HOURLY (6); four keep the fixture's own launch budget out of the way
        with patch.object(rc, "HOURLY", 4):
            self.churning_reviewer()

    def churning_reviewer(self):
        self.bodies[32] = NUMBERED
        def churn(n, wording="has no native dependency"):
            gap = dict(issue=601, reason=f"Task #601 says Blocked by #{900 + n} but {wording}.")
            return dict(verdict(), questionRoutes=[], findings=[gap], gaps=[gap])
        def spend(result):
            self.bodies[601] = TASK + f"\nNote {len(self.sent)}.\n"  # a changed text is a new measurement
            self.assertEqual(self.step(result), rc.CORRECTING)
            self.settle(None, disposition="interrupted")
            self.assertEqual(self.step(), rc.CORRECTING)
        for _ in range(3):
            spend(churn(1))
        self.assertEqual(self.step(churn(1, "its dependencies are not recorded")), rc.OWNER)  # the same finding, reworded: still spent
        self.assertEqual(len(self.sent), 3)
        spend(churn(2))  # a different finding: the fourth dispatch in the hour
        self.assertEqual(self.step(churn(3)), rc.OWNER)
        self.assertEqual(self.step(churn(4)), rc.OWNER)
        self.assertEqual((len(self.sent), self.asked), (4, []))
        self.assertEqual(self.out.getvalue().count("keep changing"), 1)
        self.bodies[601] = TASK + "\nNote ruling.\n"
        self.assertEqual(self.step(verdict()), rc.CORRECTING)  # an owner's answer in no criterion is exempt from the hourly bound
        self.settle(None, disposition="interrupted")
        self.assertEqual(self.step(), rc.CORRECTING)
        self.now += rc.HOUR + 1
        self.bodies[601] = TASK + "\nNote later.\n"
        self.step(churn(7))
        self.assertEqual(self.out.getvalue().count("keep changing"), 1)  # the hour is over: the bound says nothing more

    def test_a_refusal_the_broker_recorded_is_named_in_the_next_turns_brief(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        state = self.store.state
        state["actions"][state["requirementCorrections"]["32"]["action"]]["lastRefusal"] = "each corrected description names once the Requirement."
        self.assertIn("each corrected description names once", rc.refusal(state, 32))
        self.assertEqual(rc.refusal(state, 456), "")

    def test_the_analyst_is_handed_each_answer_with_the_criteria_it_governs_and_the_owners_words(self):
        route = dict(verdict()["questionRoutes"][0], criteria=[2, 6, 7])
        _, answers = rc.correction_items(self.store.state, context(), dict(verdict(), questionRoutes=[route]))
        self.assertEqual([(a["question"], a["criteria"], a["text"]) for a in answers], [(518, [2, 6, 7], ANSWER)])
        self.assertIn('each with the numbers of the criteria it governs (its "criteria")', rc.BRIEF)

    def test_a_missing_budget_is_recorded_as_unmeasured_by_the_process_and_is_no_item(self):
        self.assertEqual(rc.add_budget(TASK), TASK.rstrip("\n") + "\n\n### Context\n\n- Budget: unmeasured\n")
        contextual = TASK + "\n### Context\n\n- Parent: #32\n- Lane: Standard\n\n### Source\n\n- Ana\n"
        self.assertIn("- Lane: Standard\n- Budget: unmeasured\n\n### Source", rc.add_budget(contextual))
        self.assertEqual(rc.add_budget(TASK + "\n- Budget: 30 minutes\n"), TASK + "\n- Budget: 30 minutes\n")
        gap = dict(issue=601, reason="Recorded budget is missing (status 'missing', no observations); record one.")
        items, _ = rc.correction_items(self.store.state, context(), dict(verdict(), findings=[gap], gaps=[gap]))
        self.assertNotIn(601, [row["issue"] for row in items if "budget" in row["reason"]])
        row = dict(number=601, state="open", budget=dict(status="missing", observations=[]))
        written = []
        done = rc.record_budgets(self.cfg, self.store, self.binding, lambda: True, dict(context(), tasks=[row]), read=self.read,
                                 write=lambda binding, issue, body, head, fence: (fence(), written.append((issue, body))),
                                 head=lambda binding: REVISION, out=self.out)
        self.assertEqual((done, written), ([601], [(601, rc.add_budget(TASK))]))
        self.assertIn("recorded an explicitly unmeasured budget", self.out.getvalue())

    def test_a_clerical_gap_holds_no_task_and_an_alert_of_the_correction_is_withdrawn(self):
        gap = dict(issue=157, reason="wording the reviewer wants")
        result = dict(requirement=32, gaps=[gap], findings=[])
        self.assertFalse(rc.blocking(result, 157, {"157": "d"}).get("ready"))
        self.assertTrue(rc.blocking(result, 157, {"157": "d"}, {(157, gap["reason"])})["ready"])
        budget = dict(issue=157, reason="Recorded budget is missing (status 'missing')")
        self.assertTrue(rc.blocking(dict(result, gaps=[budget]), 157, {"157": "d"})["ready"])
        self.assertTrue(rc.stale({}, {}, dict(action="requirement-correction/32")))
        self.assertFalse(rc.stale({}, {}, dict(action="parent-capacity")))

    def test_a_resolved_answer_cited_with_its_id_as_digits_and_a_wording_gap_on_it_hold_no_task(self):
        from kit.runtime.requirement_review import question_routes
        native = [dict(number=821, parent=32, resolved=True, ownerComments=[dict(id=77, body="Follow the pattern as is.")])]
        row = dict(issue=821, criteria=[1], reason="Decides naming.",
                   answer=dict(comment="77", quote="Follow the pattern as is.", incorporated=[dict(criterion=1, quote="Do it")]))
        routes, failures = question_routes(native, [row], ["Do it, as written."], 2, "owner")
        self.assertEqual((routes, failures), ([], []))  # the id written as digits is the id
        row["answer"]["incorporated"] = []
        _, failures = question_routes(native, [row], ["Do it, as written."], 2, "owner")
        self.assertTrue(failures[0]["clerical"])
        taken = dict(issue=480, reason="The criterion does not incorporate the owner's answer on #821 (comment 77)")
        result = dict(requirement=32, gaps=[taken], resolvedQuestions=[821])
        self.assertTrue(rc.blocking(result, 480, {"480": "d"}).get("ready"))
        self.assertFalse(rc.blocking(dict(result, resolvedQuestions=[]), 480, {"480": "d"}).get("ready"))

    def test_a_budget_is_recorded_on_a_task_a_team_has_taken_up_too(self):
        self.store.state["tasks"]["601"] = dict(stage="refinement", dispatchWait=dict(kind="gate"))
        self.store.state["stages"]["601/backlog-filing"] = ["x"]
        row = dict(number=601, state="open", budget=dict(status="missing", observations=[]))
        written = []
        done = rc.record_budgets(self.cfg, self.store, self.binding, lambda: True, dict(context(), tasks=[row]), read=self.read,
                                 write=lambda binding, issue, body, head, fence: written.append(issue), head=lambda binding: REVISION,
                                 out=self.out)
        self.assertEqual((done, written), ([601], [601]))


class TaskVerdictTests(unittest.TestCase):
    def review(self, issue, result, state=None, file=None):
        store = MemoryStore()
        store.state.update(project="o/r", owner=dict(machine="m"), **(state or {}))
        binding = dict(slug="o/r", root="/r", project=dict(tracker=dict(requirementCoverage=True)))
        steps = []
        def correct(given=None):
            steps.append(given)
            return rc.CORRECTING if given else None
        ready = Mock(return_value=dict(ready=True, gaps=[], size=dict(requirement=32)))
        with patch("kit.runtime.scope_intake.adopted_until", return_value=0):
            found = task_review(dict(machine="m"), store, binding, issue, lambda: True, None, ready=ready, correct=correct, file=file,
                                review=lambda *a: dict(result, taskCriteria={"157": "x", "158": "y", "600": "z", "601": "w"}))
        return found, steps

    def test_a_task_is_held_only_for_itself_the_criteria_it_delivers_and_a_requirement_without_criteria(self):
        result = dict(verdict(), gaps=[gap for gap in verdict()["gaps"] if gap["issue"] in (157, 158, 601)], questionRoutes=[])
        found, steps = self.review(600, result)
        self.assertEqual((found["ready"], found["next"], found["gaps"]), (True, "ready", []))
        self.assertEqual([step and step["next"] for step in steps], [None, "correct-requirement"])  # still sent for correction
        found, steps = self.review(601, result)
        self.assertEqual((found["ready"], found["next"]), (False, rc.CORRECTING))
        self.assertEqual([gap["issue"] for gap in found["gaps"]], [601])
        # a Requirement with no usable criteria, and an owed answer that names no criterion, hold every Task under it
        found, _ = self.review(600, verdict())
        self.assertEqual((found["ready"], [gap["issue"] for gap in found["gaps"]]), (False, [32, 518]))
        # a criterion nobody owns, an answer owed to another criterion and an iteration with no room hold only the
        # Requirement: the Task that delivers a covered criterion starts
        unowned = dict(requirement=32, ready=False, next="correct-requirement", receipt=REVIEW, proposedTasks=2,
                       delivers={"600": [5], "158": [3], "601": [2, 5]},
                       findings=[dict(issue=32, reason="Criterion 2 has no owning Task."), dict(issue=32, reason="187 assigned against 150.")],
                       questionRoutes=[dict(issue=518, parent=32, criteria=[3], role="product-owner", next="record-answer-on-backlog-question")],
                       gaps=[dict(issue=32, criterion=2, reason="missing implementation coverage"),
                             dict(issue=32, criterion=4, reason="missing verification coverage"),
                             dict(issue=32, reason="Iteration has 0 available Task slots for 2 additional Tasks"),
                             dict(issue=32, reason="Requirement sizing failed (8 Tasks, other iteration [610])"),
                             dict(issue=518, reason="applicable Question needs a recorded owner answer and resolution"),
                             dict(issue=32, reason="Criterion 2 has no owning Task."), dict(issue=32, reason="187 assigned against 150.")])
        filed = []
        found, _ = self.review(600, unowned, file=filed.append)
        self.assertEqual((found["ready"], found["next"], found["gaps"], len(filed)), (True, "ready", [], 1))
        self.assertEqual([(gap["issue"], gap.get("criterion")) for gap in self.review(601, unowned)[0]["gaps"]], [(32, 2)])
        self.assertEqual([(gap["issue"], gap.get("criterion")) for gap in self.review(158, unowned)[0]["gaps"]], [(518, None)])


class ConflictQuestionTests(unittest.TestCase):
    TIMED = dict(issue=123, criterion=2, conflict="contradiction", affected=[123],
                 reason="Criterion 2 requires timed sets, but the prototype has none.")
    COMMA = dict(issue=123, criterion=5, conflict="contradiction", affected=[123],
                 reason="Criterion 5 requires the Oxford comma, but the prototype omits it.")

    def test_only_contradictions_that_name_no_question_are_conflicts_one_for_each_reason(self):
        other = dict(issue=123, reason="No Task criterion owns criterion 5.")
        duplicate = dict(self.TIMED, criterion=6)
        asked = dict(issue=456, criterion=1, conflict="contradiction", reason="Questions disagree.")
        verdict = dict(gaps=[self.TIMED, duplicate, other, asked, dict(self.COMMA, conflict="dependency-conflict")],
                       questionRoutes=[dict(issue=456)])
        self.assertEqual(rc.conflicts(verdict), [self.TIMED])

    def test_one_conflict_keeps_its_key_and_its_question_carries_the_options(self):
        self.assertEqual(rc.conflict_key(123, self.TIMED), rc.conflict_key(123, dict(self.TIMED, criterion=6)))
        self.assertNotEqual(rc.conflict_key(123, self.TIMED), rc.conflict_key(123, self.COMMA))
        question = rc.conflict_question(123, 789, self.TIMED)
        self.assertTrue(question["title"].startswith("Requirement #123: Criterion 2 requires timed sets"))
        self.assertIn("### Options\nA. Criterion 2 of #123 stands as written", question["body"])
        self.assertIn("C. Other: answer in your own words.", question["body"])

    def test_each_conflict_is_queued_once_for_the_waiting_task_and_stops_waiting_when_answered(self):
        store = MemoryStore()
        store.state.update(project="o/r", owner=dict(machine="m"), productQuestions={}, questionPublications={})
        queued = []

        def raised(cfg, store, binding, enabled, issue, receipt, packet, question, *, conflict=None):
            queued.append((issue, packet["requirement"]["number"], conflict))
            key = "q" + conflict[:6]
            store.state["productQuestions"].setdefault(key, dict(issue=issue, status="pending", conflict=conflict))
            return key
        with patch.object(rc, "owned_state", lambda cfg, store, binding, enabled: store.read()):
            waiting = rc.file_conflicts({}, store, {}, lambda: True, 123, 789, dict(receipt="r", gaps=[self.TIMED, self.COMMA]),
                                        raise_question=raised)
            self.assertEqual([gap for gap, number in waiting], [self.TIMED, self.COMMA])
            self.assertEqual({issue for issue, _, _ in queued}, {123}, "filed under what the gap names, not the Task under review")
            row = store.state["productQuestions"]["q" + rc.conflict_key(123, self.TIMED)[:6]]
            row.update(status="filed", number=456, applied=True)
            waiting = rc.file_conflicts({}, store, {}, lambda: True, 123, 789, dict(receipt="r", gaps=[self.TIMED, self.COMMA]),
                                        raise_question=raised)
        self.assertEqual(waiting, [(self.COMMA, None)])

    def test_the_same_conflict_worded_again_is_the_question_already_queued(self):
        from kit.runtime import description_rewrite
        store = MemoryStore()
        store.state.update(project="o/r", owner=dict(machine="m"), productQuestions={})
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = dict(witness=str(Path(temp.name) / "head"))
        packet = dict(requirement=dict(number=123))
        with patch.object(description_rewrite, "owned_state", lambda cfg, store, binding, enabled: store.read()):
            first = description_rewrite.raise_question(cfg, store, {}, lambda: True, 789, "r1", packet,
                                                       dict(title="A", body="one"), conflict="k")
            second = description_rewrite.raise_question(cfg, store, {}, lambda: True, 789, "r2", packet,
                                                        dict(title="B", body="two"), conflict="k")
        self.assertEqual((first, len(store.state["productQuestions"])), (second, 1))
