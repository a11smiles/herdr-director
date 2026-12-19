import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import metadata_assessment as assessment
from kit.runtime.dispatch import Refused


HEAD = "a" * 40
EVIDENCE = dict(floor="R1", domains=["business-logic"],
                rules=[dict(minLevel="R1", domains=["business-logic"], files=["apps/api/src/x.ts"])])
TARGETS = dict(conformance=dict(harness="codex", role="codex-plan-reviewer"),
               qa=dict(harness="codex", role="codex-qa-analyst"))
MEASURED = dict(risk=dict(floor="R1"), confidence=dict(ceiling="C3"))


def body(risk_assessor="unknown", confidence_assessor="unknown", rationale="unknown"):
    block = dict(agents=[], assessments=dict(
        risk=dict(level="unknown", assessor=risk_assessor, rationale=rationale),
        confidence=dict(level="unknown", assessor=confidence_assessor)))
    return "Closes #7\n\n<!-- pr-metadata:\n" + json.dumps(block) + "\n-->\n"


def measurement(report="", valid=None):
    return dict(valid=not report if valid is None else valid, current=True, evidence=MEASURED, validationReport=report,
                attributionReport="")


def approved(stage, digest=None, **more):
    return dict(issue=7, stage=stage, status="settled", disposition="approved", inputHead=HEAD, settledAt=5,
                **({"assessment": digest} if digest else {}), **more)


def verdicts(scratch, state, **reports):
    """The recorded assessment for issue 7, with each named stage's report archived as its approval's evidence."""
    cfg = dict(witness=str(Path(scratch) / "head"), targets=TARGETS)
    def load(storage, digest):
        return json.dumps(reports[digest]).encode()
    return assessment.recorded(cfg, state, 7, HEAD, MEASURED, load=load)


def refusal(check, *args):
    try:
        check(*args)
    except Refused as error:
        return error
    raise AssertionError("accepted")


class VerdictTests(unittest.TestCase):
    def test_a_role_identity_names_its_harness_and_model_and_never_says_unknown(self):
        found = assessment.identity(TARGETS["conformance"])
        self.assertEqual(found, dict(id="codex-plan-reviewer-codex-gpt-6.2-astra", role="codex-plan-reviewer",
                                     harness="Codex", model="gpt-6.2-astra"))
        named = assessment.identity(dict(harness="claude", role="application-architect", model="claude-opus-5-5"))
        self.assertEqual(named["id"], "application-architect-claude-code-claude-opus-5-5")
        self.assertNotIn("unknown", assessment.identity(dict(harness="claude", role="developer"))["id"])

    def test_the_reviewer_confirms_or_raises_the_floor_with_a_one_sentence_rationale(self):
        accepted = assessment.verify_risk(EVIDENCE, dict(risk=dict(level="R2", rationale=" touches session state ")))
        self.assertEqual(accepted, dict(level="R2", rationale="touches session state"))
        self.assertEqual(assessment.verify_risk(EVIDENCE, dict(risk=dict(level="R1", rationale="logic only")))["level"], "R1")

    def test_a_missing_low_or_empty_risk_verdict_is_refused_with_the_accepted_values_and_an_example(self):
        cases = ((None, "holding only risk"), (dict(risk=dict(level="R0", rationale="x")), "below the matrix floor R1"),
                 (dict(risk=dict(level="high", rationale="x")), "not one of R1, R2, R3"),
                 (dict(risk=dict(level="R1", rationale="")), "one sentence"),
                 (dict(risk=dict(level="R1", rationale="<one sentence>")), "one sentence"),
                 (dict(risk=dict(level="R1", rationale="x"), extra=1), "holding only risk"))
        for report, reason in cases:
            with self.subTest(report=report):
                error = refusal(assessment.verify_risk, EVIDENCE, report)
                self.assertIn(reason, str(error))
                self.assertIn('{"risk":{"level":"R1"', str(error))
                self.assertEqual(error.example["risk"]["level"], "R1")

    def test_the_reviewers_brief_shows_the_floor_its_sources_the_definitions_and_the_shape(self):
        brief = assessment.risk_brief(EVIDENCE)
        for text in ("floor R1: R1 from apps/api/src/x.ts (business-logic)", "R0: localized UI", "R3: cryptography",
                     'settle approved <risk.json>', '{"risk":{"level":"R1","rationale":', "level one of R1, R2, R3",
                     "risk-evidence.json"):
            self.assertIn(text, brief)
        self.assertIn("no risk rule matches", assessment.risk_brief(dict(floor="R0", rules=[])))

    def test_the_analyst_states_a_confidence_level_and_anything_else_is_refused_with_an_example(self):
        self.assertEqual(assessment.verify_confidence(dict(confidence=dict(level="C3"))), "C3")
        for report in ({}, dict(confidence="C3"), dict(confidence=dict(level="C9")),
                       dict(confidence=dict(level="C3", why="x"))):
            with self.subTest(report=report):
                error = refusal(assessment.verify_confidence, report)
                self.assertIn("one of C0, C1, C2, C3, C4", str(error))
                self.assertEqual(error.example, dict(confidence=dict(level="C3")))
        for text in ("C0: not verified", "C4: C3, plus", '{"level":"C3"}', "caps it at the ceiling"):
            self.assertIn(text, assessment.confidence_brief())


class RecordedTests(unittest.TestCase):
    def test_recorded_verdicts_become_the_assessed_fields_under_the_roles_that_approved(self):
        with tempfile.TemporaryDirectory() as scratch:
            state = dict(actions=dict(
                old=dict(approved("conformance", "stale"), settledAt=1),
                c=approved("conformance", "risk", assignedAgent=dict(harness="codex"), coachingRole="codex-plan-reviewer"),
                q=approved("qa", "qa", assignedAgent=dict(harness="claude", model="claude-opus-5-5"),
                           coachingRole="qa-analyst"),
                other=dict(approved("conformance", "stale"), inputHead="b" * 40)))
            assess, notes = verdicts(scratch, state, risk=dict(risk=dict(level="R2", rationale="changes auth")),
                                     qa=dict(confidence=dict(level="C2")), stale=dict(risk=dict(level="R3", rationale="old")))
        self.assertEqual(notes, [])
        self.assertEqual(assess["risk"], dict(level="R2", rationale="changes auth",
                                              assessor=assessment.identity(TARGETS["conformance"])))
        self.assertEqual(assess["confidence"]["level"], "C2")
        self.assertEqual(assess["confidence"]["assessor"]["id"], "qa-analyst-claude-code-claude-opus-5-5")

    def test_a_verdict_that_predates_its_field_takes_the_matrix_floor_and_the_ceiling(self):
        with tempfile.TemporaryDirectory() as scratch:
            state = dict(actions=dict(c=approved("conformance"), q=approved("qa", "qa")))
            assess, notes = verdicts(scratch, state, qa=dict(report="table"))
            adopted, _ = verdicts(scratch, dict(actions=dict(q=approved("qa", "qa"))), qa=dict(report="table"))
            reviewed, _ = verdicts(scratch, dict(actions=dict(c=approved("conformance"))))
            bare = verdicts(scratch, dict(actions={}))
        self.assertEqual(assess["risk"]["level"], "R1")
        self.assertEqual(assess["risk"]["rationale"], "matrix floor; reviewer verdict predates the risk field")
        self.assertEqual(assess["confidence"]["level"], "C3")
        self.assertEqual(notes, ["risk from the matrix floor R1", "confidence from the ceiling C3"])
        # Work adopted without a conformance turn was approved by its QA turn.
        self.assertEqual(adopted["risk"]["assessor"]["role"], "codex-qa-analyst")
        self.assertEqual(reviewed["confidence"]["assessor"]["role"], "codex-plan-reviewer")
        # A head no role approved here is never attributed to one.
        self.assertEqual(bare, ({}, ["no approval is recorded on this head"]))

    def test_a_recorded_level_below_the_floor_is_raised_and_an_unknown_ceiling_gives_c0(self):
        with tempfile.TemporaryDirectory() as scratch:
            cfg = dict(witness=str(Path(scratch) / "head"), targets=TARGETS)
            state = dict(actions=dict(c=approved("conformance", "risk")))
            load = lambda storage, digest: json.dumps(dict(risk=dict(level="R0", rationale="copy only"))).encode()
            assess, notes = assessment.recorded(cfg, state, 7, HEAD, dict(risk=dict(floor="R2"),
                                                                           confidence=dict(ceiling="unknown")), load=load)
        self.assertEqual((assess["risk"]["level"], assess["confidence"]["level"]), ("R2", "C0"))
        self.assertEqual(notes, ["confidence from the ceiling C0"])


APPROVED = dict(actions=dict(c=approved("conformance"), q=approved("qa")))


def assess_task(hosted, measured, state, write):
    lines = []
    cfg = dict(witness="/nowhere/head", targets=TARGETS)
    done = assessment.assess_task(cfg, state, 7, dict(root="/r"), 12, HEAD, measured, hosted, Mock(), write=write,
                                  log=lines.append)
    return done, lines


class PublicationTests(unittest.TestCase):
    unassessed = '- assessments.risk.level is "unknown", not one of R0, R1, R2, R3'

    def test_an_unassessed_block_is_written_once_from_the_floor_and_logged_in_one_line(self):
        write = Mock(side_effect=lambda binding, pr, head, assess, write=True: "new description")
        done, lines = assess_task(body(), measurement(self.unassessed), APPROVED, write)
        self.assertTrue(done)
        self.assertEqual([call.kwargs.get("write", True) for call in write.call_args_list], [False, True])
        self.assertEqual(write.call_args.args[3]["risk"]["rationale"], assessment.PREDATES_RISK)
        self.assertEqual(lines, ["PR #12 metadata written from the recorded verdicts: risk from the matrix floor R1; "
                                 "confidence from the ceiling C3"])

    def test_nothing_is_written_when_the_block_is_valid_or_the_writer_has_nothing_to_change(self):
        write = Mock(return_value=body())
        self.assertEqual(assess_task(body("human:@owner", "human:@owner", "why"), measurement(), APPROVED, write),
                         (False, []))
        self.assertEqual(assess_task(body("architect", "architect", "why"), measurement(), APPROVED, write),
                         (False, []))
        self.assertEqual(assess_task(body("architect", "architect", "why"), measurement(), dict(actions={}), write),
                         (False, []))
        write.assert_not_called()
        # What the writer cannot change is left to the correction path, with no description written.
        self.assertEqual(assess_task(body(), measurement(self.unassessed), APPROVED, write), (False, []))
        self.assertEqual([call.kwargs for call in write.call_args_list], [dict(write=False)])

    def test_a_failed_write_is_logged_and_left_to_the_correction_path(self):
        write = Mock(side_effect=Refused("PR metadata could not be written (exit 3): gh"))
        done, lines = assess_task(body(), measurement(self.unassessed), APPROVED, write)
        self.assertFalse(done)
        self.assertEqual(lines, ["PR #12 metadata not written from the recorded verdicts: PR metadata could not be "
                                 "written (exit 3): gh"])

    def test_a_reviewer_verdict_replaces_another_agents_assessment_but_never_a_persons(self):
        recorded = dict(risk=dict(assessor=dict(id="reviewer"), rationale="why"), confidence=dict(assessor=dict(id="qa")))
        needs = lambda hosted, notes=(): assessment.needs_writing(measurement(), recorded, hosted, notes)
        self.assertTrue(needs(body("architect", "qa", "why")))
        self.assertTrue(needs(body("reviewer", "architect", "why")))
        self.assertFalse(needs(body("reviewer", "qa", "why")))
        self.assertFalse(needs(body("human:@owner", "human:@owner", "mine")))
        self.assertFalse(needs(body("architect", "architect", "x"), ["risk from the matrix floor R0",
                                                                    "confidence from the ceiling C1"]))
        self.assertFalse(needs("no block"))
        self.assertFalse(assessment.needs_writing(measurement(), {}, body("architect", "qa", "why")))
        lane = "- Refused: PR #12's lane Standard is below High, which risk R2 requires."
        self.assertTrue(assessment.needs_writing(measurement(lane), recorded, body("reviewer", "qa", "why")))


def repair(measured, after=None, hosted="old", wanted="new", write=None, state=APPROVED):
    lines = []
    reads = iter([measured, after or measured])
    write = write or Mock(side_effect=lambda binding, pr, head, assess, write=True: wanted)
    cfg = dict(witness="/nowhere/head", targets=TARGETS)
    outcome = assessment.repair_pull(cfg, state, dict(root="/r", slug="o/n"), 12, HEAD, 7,
                                     measure=lambda *a: next(reads), write=write, log=lines.append,
                                     body=lambda binding, pr: hosted)
    return outcome, lines, write


class SweepTests(unittest.TestCase):
    reason = "- assessments.confidence.assessor \"unknown\" is neither an agents[].id nor human:@<handle>"

    def test_an_invalid_block_is_repaired_through_the_writer_and_named_in_the_log(self):
        outcome, lines, write = repair(measurement(self.reason), measurement())
        self.assertEqual(outcome, "repaired")
        self.assertEqual(lines, ["PR #12 metadata repaired: " + self.reason[2:]])
        self.assertEqual(len(write.call_args_list), 2)
        self.assertEqual(write.call_args.args[3]["risk"]["assessor"]["role"], "codex-plan-reviewer")
        self.assertEqual(repair(measurement())[:2], ("valid", []))
        # With no approval recorded the writer still gives the matrix level, and no role is named.
        outcome, lines, write = repair(measurement(self.reason), measurement(self.reason), state=dict(actions={}))
        self.assertEqual((outcome, write.call_args.args[3]), ("invalid", {}))

    def test_a_block_the_writer_cannot_repair_is_logged_with_its_first_reason(self):
        gate = "- assessments.risk.level R2 needs a completed security review; securityReview is not-performed"
        outcome, lines, write = repair(measurement(gate), hosted="same\r\n", wanted="same\n")
        self.assertEqual((outcome, lines), ("invalid", ["PR #12 metadata invalid: " + gate[2:]]))
        self.assertEqual([call.kwargs for call in write.call_args_list], [dict(write=False)])
        outcome, lines, _ = repair(measurement(self.reason), measurement(gate))
        self.assertEqual((outcome, lines), ("invalid", ["PR #12 metadata repaired: %s; still invalid: %s"
                                                        % (self.reason[2:], gate[2:])]))
        malformed = dict(measurement("- the pr-metadata block isn't JSON"), malformed=True)
        self.assertEqual(repair(malformed)[:2], ("invalid", ["PR #12 metadata invalid: the pr-metadata block isn't JSON"]))

    def test_an_existing_pr_whose_head_still_owes_a_review_waits_instead_of_taking_a_stand_in_or_a_repair_loop(self):
        gate = "- assessments.risk.level R3 needs a completed security review; securityReview is not-performed"
        owed = dict(next="resume-existing-pr", pr=12, head=HEAD)
        # nobody approved this head: no block naming "unknown" is written, and the PR is said to wait
        outcome, lines, write = repair(measurement(self.reason), state=dict(actions={}, migrationInventory={"7": owed}))
        self.assertEqual((outcome, write.call_count), ("pending", 0))
        self.assertEqual(lines, ["PR #12 metadata waits: no role has approved aaaaaaaaaaaa yet; its block names its assessor "
                                 "when QA approves this head"])
        # QA approved it and the security review has not run: the block is written once and the PR waits for the review
        state = dict(APPROVED, migrationInventory={"7": owed})
        waits = ["PR #12 metadata waits: %s; its team dispatches the security review of aaaaaaaaaaaa after QA" % gate[2:]]
        outcome, lines, write = repair(measurement(self.reason), measurement(gate), state=state)
        self.assertEqual((outcome, lines, write.call_args.args[3]["confidence"]["assessor"]["role"]), ("pending", waits, "codex-qa-analyst"))
        outcome, lines, write = repair(measurement(gate), hosted="same", wanted="same", state=state)
        self.assertEqual((outcome, lines, [call.kwargs for call in write.call_args_list]), ("pending", waits, [dict(write=False)]))
        # measured complete at this head it is a delivered pull request again, and an invalid block is called invalid
        done = dict(state, migrationInventory={"7": dict(owed, completionCheck=dict(next="complete", head=HEAD))})
        self.assertEqual(repair(measurement(gate), hosted="same", wanted="same", state=done)[:2],
                         ("invalid", ["PR #12 metadata invalid: " + gate[2:]]))

    def test_open_task_and_train_pull_requests_are_found_and_others_left_alone(self):
        rows = [dict(number=1, headRefOid="h1", headRefName="train/2026", baseRefName="main", closingIssuesReferences=[]),
                dict(number=2, headRefOid="h2", headRefName="issue-7", baseRefName="main", closingIssuesReferences=[]),
                dict(number=3, headRefOid="h3", headRefName="issue-9", baseRefName="main",
                     closingIssuesReferences=[dict(number=9)]),
                dict(number=4, headRefOid="h4", headRefName="dependabot/x", baseRefName="main", closingIssuesReferences=[]),
                dict(number=5, headRefOid="h5", headRefName="issue-8", baseRefName="release",
                     closingIssuesReferences=[dict(number=8)])]
        binding = dict(slug="o/n", branch="main", project=dict(train=dict(branchPrefix="train/")))
        state = dict(tasks={"7": dict(publication=dict(pr=2, head="h2")), "8": dict(publication=None)})
        found = assessment.open_pulls(binding, state, read=Mock(return_value=rows))
        self.assertEqual(found, [(1, "h1", None, True), (2, "h2", 7, False), (3, "h3", 9, False)])

    def test_a_task_still_being_delivered_is_left_to_its_own_publication(self):
        rows = [dict(number=n, headRefOid="h%d" % n, headRefName="issue-%d" % n, baseRefName="main",
                     closingIssuesReferences=[dict(number=n)]) for n in (2, 3, 4, 5)]
        state = dict(tasks={"2": dict(stage="publish-task-pr", publication=dict(pr=2, head="h2")),
                            "3": dict(stage="development", publication=dict(pr=3, head="h3")),
                            "4": dict(stage="verify-task-completion", publication=None),
                            "5": dict(stage="complete", publication=dict(pr=5, head="h5"))})
        found = assessment.open_pulls(dict(slug="o/n", branch="main"), state, read=Mock(return_value=rows))
        self.assertEqual(found, [(5, "h5", 5, False)])

    def test_a_pull_request_whose_head_has_a_newly_recorded_verdict_is_read_in_that_cycle_ahead_of_the_rest(self):
        # As it stood for #440: its review on the new base passed, and its block said not-performed for half an hour.
        now = [0]
        sweep = assessment.MetadataSweep(dict(), None, lambda: True, clock=lambda: now[0], every=1800, batch=1)
        pulls = lambda binding, state: [(2, "h2", 7, False), (3, "h3", 9, False), (4, "h4", None, True)]
        state = dict(actions={}, migrationInventory={"9": dict(pr=3, head="h3")})
        task = Mock(return_value="valid")
        run = lambda: sweep.run(dict(root="/r"), state, pulls=pulls, checkout=lambda binding: _Checkout(binding),
                                measure=Mock(), task=task, train=Mock(return_value="valid"))
        found = []
        for now[0] in (0, 61, 122, 183):
            found += run()
        self.assertEqual(found, [(2, "valid"), (3, "valid"), (4, "valid")])
        # The turn settles: read at once. The process then publishes its verdict: read again. Neither is repeated.
        state["actions"]["s"] = dict(id="s", issue=9, stage="security", status="settled", head="h3")
        state["actions"]["other"] = dict(id="other", issue=9, stage="security", status="settled", head="earlier")
        now[0] = 244
        self.assertEqual(run(), [(3, "valid")])
        state["migrationInventory"]["9"]["securityReview"] = dict(head="h3", review=5, verdict="pass", base="b")
        now[0] = 305
        self.assertEqual(run(), [(3, "valid")])
        now[0] = 366
        self.assertEqual(run(), [])

    def test_each_cycle_checks_a_few_pull_requests_and_returns_to_one_only_after_its_interval(self):
        now = [0]
        sweep = assessment.MetadataSweep(dict(), None, lambda: True, clock=lambda: now[0], every=1800, batch=2)
        pulls = lambda binding, state: [(1, "h1", None, True), (2, "h2", 7, False), (3, "h3", 9, False)]
        checkout = lambda binding: _Checkout(binding)
        task = Mock(return_value="valid")
        train = Mock(return_value="repaired")
        run = lambda: sweep.run(dict(root="/r"), dict(), pulls=pulls, checkout=checkout, measure=Mock(), task=task,
                                train=train)
        self.assertEqual(run(), [(1, "repaired"), (2, "valid")])
        self.assertEqual(run(), [])
        now[0] = 61
        self.assertEqual(run(), [(3, "valid")])
        now[0] = 200
        self.assertEqual(run(), [])
        now[0] = 1900
        task.side_effect = Refused("gh unavailable")
        self.assertEqual(run(), [(1, "repaired"), (2, "invalid")])
        # A validator that could not read its evidence found nothing wrong: the pull request is read again after five
        # minutes, not a full interval, and the line says so.
        now[0] = 1961
        task.side_effect = Refused("pr-metadata --validate unavailable (exit 2): pr-metadata: authenticated principal evidence "
                                   "unavailable or invalid: GitHub failed three reads of the project journal (x)")
        with patch.object(assessment, "announce") as said:
            self.assertEqual(run(), [(3, "unread")])
        self.assertIn("PR #3 metadata not read, tried again in 5 minutes: pr-metadata --validate unavailable", said.call_args[0][0])
        now[0] = 1961 + 299
        self.assertEqual(run(), [])
        now[0] = 1961 + 360
        task.side_effect = None
        self.assertEqual(run(), [(3, "valid")])
        task.side_effect = Refused("gh unavailable")
        # A host that cannot list the pull requests is asked again only after a full interval.
        failing = Mock(side_effect=Refused("GitHub unavailable"))
        now[0] = 2500
        with self.assertRaises(Refused):
            sweep.run(dict(root="/r"), dict(), pulls=failing)
        now[0] = 3500
        self.assertEqual(sweep.run(dict(root="/r"), dict(), pulls=failing), [])
        failing.assert_called_once()
        idle = assessment.MetadataSweep(dict(), None, lambda: False)
        self.assertEqual(idle.run(dict(), dict(), pulls=pulls), [])

    def test_a_train_block_is_rewritten_from_its_members_when_it_differs(self):
        wanted = dict(schemaVersion=1, agents=[dict(id="developer-claude-code-m", role="developer", harness="Claude Code",
                                                    model="m")])
        def run(argv, **options):
            return Mock(returncode=0, stdout=json.dumps(wanted), stderr="")
        hosted = lambda block: Mock(return_value=dict(body="<!-- train-metadata:\n" + json.dumps(block) + "\n-->"))
        binding = dict(root="/r", slug="o/n")
        lines = []
        self.assertEqual(assessment.repair_train(binding, 5, HEAD, run=run, log=lines.append, read=hosted(wanted)), "valid")
        self.assertEqual(assessment.repair_train(binding, 5, HEAD, run=run, log=lines.append, read=hosted({})), "repaired")
        self.assertEqual(lines, ["PR #5 metadata repaired: train block rewritten from its members"])
        # The promotion published the principal review's results into the block: the members' own figures are
        # unchanged, so the block is current and the review is not stripped from it.
        reviewed = dict(wanted, prs=[dict(pr=9, head=HEAD, security=dict(assessor="a", verdict="pass", findings=[], dropped=False))])
        measured = dict(wanted, prs=[dict(pr=9, head=HEAD)])
        calls = []
        def notes(argv, **options):
            calls.append(argv[-1])
            return Mock(returncode=0, stdout=json.dumps(measured), stderr="")
        self.assertEqual(assessment.repair_train(binding, 5, HEAD, run=notes, log=lines.append, read=hosted(reviewed)), "valid")
        # A reviewed block that differs otherwise is the promotion's to rewrite with its findings; the sweep leaves it.
        stale = dict(reviewed, agents=[dict(id="x", role="qa", harness="h", model="m")])
        self.assertEqual(assessment.repair_train(binding, 5, HEAD, run=notes, log=lines.append, read=hosted(stale)), "invalid")
        self.assertEqual(calls, ["--json", "--json"])
        self.assertIn("carries the principal review", lines[-1])
        failed = lambda argv, **options: Mock(returncode=1, stdout="", stderr="pr-metadata: #9 has no pr-metadata block")
        self.assertEqual(assessment.repair_train(binding, 5, HEAD, run=failed, log=lines.append, read=hosted({})), "invalid")
        self.assertEqual(lines[-1], "PR #5 metadata invalid: pr-metadata: #9 has no pr-metadata block")


class _Checkout:
    def __init__(self, binding):
        self.binding = binding

    def __enter__(self):
        return self.binding

    def __exit__(self, *error):
        return False


if __name__ == "__main__":
    unittest.main()
