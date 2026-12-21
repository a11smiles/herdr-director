"""Every failed delivery gate of a published Task has an owner; a failed hosted check returns it to development."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kit.runtime import gate_findings as gates
from kit.runtime import task_publication as tp
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan
from kit.runtime.task_completion import failed_completion_gates

from test_broker_cli_destination import Fixture

HEAD = "a" * 40
JEST = "\n".join((
    "verify\tUnit tests\t2026-12-18T07:10:00.1Z packages/domain test: PASS src/errors.test.ts",
    "verify\tUnit tests\t2026-12-18T07:10:00.2Z packages/domain test:   errors.ts | 100 | 100 |",
    "verify\tUnit tests\t2026-12-18T07:10:01.0Z apps/mobile test: FAIL src/appEntry.test.tsx (22.9 s)",
    "verify\tUnit tests\t2026-12-18T07:10:01.1Z apps/mobile test:   ● Console",
    "verify\tUnit tests\t2026-12-18T07:10:01.2Z apps/mobile test:     console.error act warning",
    "verify\tUnit tests\t2026-12-18T07:10:02.0Z apps/mobile test:   ● app entry › records a navigation span",
    "verify\tUnit tests\t2026-12-18T07:10:02.1Z apps/mobile test:     \x1b[31mUnable to find an element\x1b[39m with role: button",
    "verify\tUnit tests\t2026-12-18T07:10:03.0Z apps/mobile test: Tests:       1 failed, 242 passed, 243 total",
    "verify\tUnit tests\t2026-12-18T07:10:03.1Z  ELIFECYCLE  Test failed. See above for more details.",
    "verify\tUnit tests\t2026-12-18T07:10:03.2Z ##[error]Process completed with exit code 1."))
INFRA = "\n".join(("verify\tSet up job\t2026-12-18T07:10:00.1Z Waiting for a runner",
                   "verify\tSet up job\t2026-12-18T07:10:03.2Z ##[error]Process completed with exit code 143."))


def check(name="verify", conclusion="failure", real=True, run=50, attempt=1, failing=("FAIL src/appEntry.test.tsx",)):
    return dict(name=name, conclusion=conclusion, url="https://host/job/1", run=run, attempt=attempt,
                step="Unit tests", failing=list(failing) if real else [], excerpt="FAIL src/appEntry.test.tsx" if real else "",
                real=real)


def state_of(**task):
    held = dict(stage="verify-task-completion", active=None, correction=None, artifact="dev", resolved=[],
                publication=dict(pr=587, head=HEAD), prReceipt="pr1", approvedPlan="plan",
                ownerTurns=dict(development=1))
    held.update(task)
    return dict(tasks={"159": held}, actions=dict(dev=dict(head=HEAD)))


def routed(state, storage, failed=("checks",), rows=(), threads=(), reran=None, evidence=None,
           files=("apps/mobile/src/appEntry.test.tsx", "apps/mobile/App.tsx"), reopen=None, now=None, member=False):
    rerun = Mock()
    result = dict(next="resolve-task-gates", head=HEAD, failed=list(failed), **({"evidence": evidence} if evidence else {}))
    changes = gates.route(dict(slug="o/n", branch="main"), state, 159, storage, result, measure=Mock(return_value=list(rows)),
                          rerun=rerun, comments=Mock(return_value=list(threads)), reran=reran,
                          files=Mock(return_value=list(files)), reopen=reopen or Mock(), now=now, member=member)
    return changes, rerun


class ExcerptTests(unittest.TestCase):
    def test_the_failing_test_and_its_assertion_are_named_first_without_colour_or_noise(self):
        names, text = gates.excerpt(JEST)
        self.assertEqual(names, ["apps/mobile test: FAIL src/appEntry.test.tsx (22.9 s)",
                                 "apps/mobile test:   ● app entry › records a navigation span"])
        lines = text.splitlines()
        self.assertEqual(lines[0], "apps/mobile test: FAIL src/appEntry.test.tsx (22.9 s)")
        self.assertIn("apps/mobile test:     Unable to find an element with role: button", lines)
        self.assertLess(lines.index("apps/mobile test:     Unable to find an element with role: button"),
                        lines.index("apps/mobile test:     console.error act warning"))
        for absent in ("PASS", "errors.ts", "Process completed", "2026-12-18", "\x1b"):
            self.assertNotIn(absent, text)

    def test_a_log_with_no_failure_line_reads_as_an_infrastructure_failure_and_a_long_one_is_bounded(self):
        self.assertEqual(gates.excerpt(INFRA), ([], ""))
        long_log = "\n".join("job\tstep\t2026-12-18T07:10:00.1Z FAIL test %d %s" % (n, "x" * 400) for n in range(400))
        names, text = gates.excerpt(long_log)
        self.assertEqual(len(names), 20)
        self.assertLessEqual(len(text), gates.EXCERPT_BYTES + 400)
        self.assertTrue(text.endswith("[excerpt cut here; the full log is at the check's link]"))


class FailedCheckTests(unittest.TestCase):
    def test_the_newest_run_of_each_check_is_read_with_its_log_and_an_empty_log_is_not_a_reason(self):
        runs = [dict(id=1, name="verify", status="completed", conclusion="failure", app=dict(slug="github-actions")),
                dict(id=5, name="verify", status="completed", conclusion="failure", html_url="u5", app=dict(slug="github-actions")),
                dict(id=6, name="build", status="completed", conclusion="failure", app=dict(slug="github-actions")),
                dict(id=7, name="lint", status="completed", conclusion="success", app=dict(slug="github-actions")),
                dict(id=8, name="deploy", status="in_progress", conclusion=None, app=dict(slug="github-actions")),
                dict(id=9, name="scan", status="completed", conclusion="cancelled", app=dict(slug="other"))]
        def read(argv):
            if "check-runs" in argv[-1]:
                return [dict(check_runs=runs)]
            job = int(argv[-1].rsplit("/", 1)[1])
            return dict(run_id=job * 10, run_attempt=2, steps=[dict(name="Unit tests", conclusion="failure")])
        log = Mock(side_effect=lambda slug, job: JEST if job == 5 else INFRA)
        found = {row["name"]: row for row in gates.failed_checks(dict(slug="o/n"), HEAD, read=read, log=log)}
        self.assertEqual(sorted(found), ["build", "scan", "verify"])
        verify = found["verify"]
        self.assertEqual((verify["real"], verify["run"], verify["attempt"], verify["step"], verify["url"]),
                         (True, 50, 2, "Unit tests", "u5"))
        self.assertIn("Unable to find an element", verify["excerpt"])
        self.assertEqual((found["build"]["real"], found["build"]["excerpt"]), (False, ""))
        self.assertEqual((found["scan"]["real"], found["scan"]["run"]), (False, None))


class RerunFallbackTests(unittest.TestCase):
    @staticmethod
    def host(refuse, suite="789"):
        """A `run` that answers each gh request: the paths in `refuse` are refused for good, the rest succeed."""
        calls = []
        def run(command, **_):
            path = command[4] if command[3] == "POST" else command[2]
            calls.append(path)
            if command[3] != "POST":
                return SimpleNamespace(returncode=0, stdout=suite + "\n", stderr="")
            bad = any(path.endswith(tail) for tail in refuse)
            return SimpleNamespace(returncode=1 if bad else 0, stdout="",
                                   stderr="gh: This workflow run cannot be retried (HTTP 403)" if bad else "")
        return run, calls

    def test_a_run_that_cannot_be_retried_is_run_again_by_the_next_means_in_order(self):
        run, calls = self.host(["/rerun-failed-jobs"])
        gates.rerun_failed("o/n", 50, run=run)
        self.assertEqual(calls,
                         ["repos/o/n/actions/runs/50/rerun-failed-jobs", "repos/o/n/actions/runs/50",
                          "repos/o/n/check-suites/789/rerequest"])
        run, calls = self.host(["/rerun-failed-jobs", "/rerequest"])
        gates.rerun_failed("o/n", 50, run=run)
        self.assertEqual(calls[-1], "repos/o/n/actions/runs/50/rerun")

    def test_a_run_no_means_can_start_again_is_unretriable_and_a_host_that_did_not_answer_is_not(self):
        run, _ = self.host(["/rerun-failed-jobs", "/rerequest", "/rerun"])
        with self.assertRaises(gates.Unretriable):
            gates.rerun_failed("o/n", 50, run=run)
        down = Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="gh: HTTP 503"))
        with self.assertRaises(Refused) as caught:
            gates.rerun_failed("o/n", 50, run=down)
        self.assertNotIsInstance(caught.exception, gates.Unretriable)
        down.assert_called_once()


class RouteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Path(directory.name) / "head.pr-evidence"

    def test_a_check_that_failed_for_a_reason_returns_the_task_to_development_with_the_finding(self):
        state = state_of()
        changes, rerun = routed(state, self.storage, rows=[check()])
        rerun.assert_not_called()
        digest = changes["correction"]
        self.assertEqual({key: changes[key] for key in ("stage", "gateCorrection", "gateFindings", "publicationError")},
                         dict(stage="development", gateCorrection=dict(head=HEAD, digest=digest), gateFindings=[digest],
                              publicationError=None))
        self.assertEqual(changes["ownerTurns"], dict(development=2, conformance=1, qa=1, completion=1))
        packet = json.loads(read_plan(self.storage, digest))
        self.assertEqual((packet["gate"], packet["pr"], packet["head"], packet["checks"][0]["failing"]),
                         ("checks", 587, HEAD, ["FAIL src/appEntry.test.tsx"]))
        self.assertIn("verify (step Unit tests): FAIL src/appEntry.test.tsx", packet["instruction"])
        self.assertNotIn("run", packet["checks"][0])

    def test_a_check_that_failed_without_a_reason_is_run_again_twice_before_it_is_a_finding(self):
        reran = set()
        flaky = check(real=False, conclusion="cancelled")
        changes, rerun = routed(state_of(), self.storage, rows=[flaky, dict(flaky, name="other")], reran=reran)
        rerun.assert_called_once_with("o/n", 50)
        self.assertEqual(changes, dict(completionCheck=dict(next="await-task-checks", head=HEAD, pr=587,
                                                            checks=["other", "verify"], rerun=[50], failed=["checks"],
                                                            evidence=None, outside=[])))
        again, rerun = routed(state_of(), self.storage, rows=[flaky], reran=reran)
        rerun.assert_not_called()
        self.assertEqual(again["completionCheck"]["next"], "await-task-checks")
        second, rerun = routed(state_of(), self.storage, rows=[dict(flaky, attempt=2)], reran=reran)
        rerun.assert_called_once_with("o/n", 50)
        spent, rerun = routed(state_of(), self.storage, rows=[dict(flaky, attempt=3)], reran=reran)
        rerun.assert_not_called()
        # Re-runs spent and no text anywhere: no developer is sent; the process opens the pull request again.
        self.assertEqual((spent["checksReopened"]["head"], spent["completionCheck"]["next"]), (HEAD, "await-task-checks"))
        # A real failure beside a flaky one is a finding at once: nothing is run again.
        mixed, rerun = routed(state_of(), self.storage, rows=[flaky, check(name="unit")])
        rerun.assert_not_called()
        self.assertEqual(mixed["stage"], "development")

    def test_a_check_github_will_not_run_again_goes_to_development_instead_of_waiting(self):
        flaky = check(real=False, conclusion="failure", run=50)
        reran = set()
        state = state_of()
        rerun = Mock(side_effect=gates.Unretriable("the hosted check could not be run again by any means"))
        result = dict(next="resolve-task-gates", head=HEAD, failed=["checks"])
        reopen = Mock()
        with contextlib.redirect_stderr(io.StringIO()):
            changes = gates.route(dict(slug="o/n", branch="main"), state, 159, self.storage, result,
                                  measure=Mock(return_value=[flaky]), rerun=rerun, comments=Mock(), reran=reran,
                                  files=Mock(return_value=[]), reopen=reopen, now=1000)
        rerun.assert_called_once_with("o/n", 50)
        # GitHub's refusal is no finding for a developer when no log says what failed: the process starts the checks afresh.
        reopen.assert_called_once_with("o/n", 587)
        self.assertEqual(changes["checksReopened"], dict(head=HEAD, at=1000))
        self.assertEqual(changes["completionCheck"]["next"], "await-task-checks")
        self.assertIn(("refused", 50), reran)
        # The next pass, before the new runs report, waits and opens nothing again.
        state2 = state_of(checksReopened=changes["checksReopened"])
        again = Mock()
        with contextlib.redirect_stderr(io.StringIO()):
            second = gates.route(dict(slug="o/n", branch="main"), state2, 159, self.storage, result,
                                 measure=Mock(return_value=[flaky]), rerun=again, comments=Mock(), reran=reran,
                                 files=Mock(return_value=[]), reopen=reopen, now=1100)
        again.assert_not_called()
        reopen.assert_called_once()
        self.assertEqual(second["completionCheck"]["next"], "await-task-checks")

    def test_checks_that_fail_again_with_no_text_after_the_pull_request_was_opened_again_go_to_the_decision(self):
        silent = check(real=False, conclusion="failure", run=50, attempt=3)
        state = state_of(checksReopened=dict(head=HEAD, at=1000))
        reopen = Mock()
        changes, _ = routed(state, self.storage, rows=[silent], reopen=reopen, now=1000 + gates.REOPEN_WAIT)
        reopen.assert_not_called()
        self.assertEqual(changes["stage"], "adjudicate-delivery-gate")
        self.assertNotIn("correction", changes)
        self.assertEqual((changes["gateDecision"]["gate"], changes["gateDecision"]["head"]), ("checks", HEAD))
        self.assertIn("no failure text", changes["gateDecision"]["reason"])

    def test_a_pull_request_a_train_carries_is_never_closed_to_start_its_checks_again(self):
        silent = check(real=False, conclusion="failure", run=50, attempt=3)
        reopen = Mock()
        changes, _ = routed(state_of(), self.storage, rows=[silent], reopen=reopen, now=1000, member=True)
        reopen.assert_not_called()
        self.assertEqual(changes["stage"], "adjudicate-delivery-gate")
        self.assertIn("carried by a train", changes["gateDecision"]["reason"])

    def test_a_mixed_failure_names_the_one_way_to_finish_and_says_the_silent_check_is_the_process_own(self):
        silent = check(name="validate", real=False, conclusion="failure", run=51, attempt=3)
        changes, _ = routed(state_of(), self.storage, rows=[check(), silent])
        packet = json.loads(read_plan(self.storage, changes["correction"]))
        self.assertIn("validate failed with no failure text on GitHub", packet["instruction"])
        self.assertIn("There is one way to finish this: a new commit", packet["instruction"])
        self.assertNotIn("merge the current", packet["instruction"])

    def test_the_pull_request_is_closed_and_opened_again_and_a_closed_one_is_not_left_closed(self):
        calls = []

        def host(fail_open):
            def run(command, **kwargs):
                calls.append(command[-1])
                return SimpleNamespace(returncode=1 if command[-1] == "state=open" and fail_open else 0, stdout="", stderr="gh: 502")
            return run
        gates.reopen_pull("o/n", 456, run=host(False))
        self.assertEqual(calls, ["state=closed", "state=open"])
        del calls[:]
        with self.assertRaisesRegex(Refused, "could not be opened again"):
            gates.reopen_pull("o/n", 456, run=host(True))
        self.assertEqual(calls, ["state=closed", "state=open", "state=open", "state=open"])

    def test_a_failing_test_outside_the_diff_is_run_again_before_the_developer_is_told_it_may_be_the_base(self):
        row = check(failing=("apps/mobile test: FAIL src/screens/SessionScreen.test.tsx (10.687 s)",))
        files = ("apps/mobile/android/build.gradle",)
        changes, rerun = routed(state_of(), self.storage, failed=("checks", "threads"), rows=[row], reran=set(),
                                files=files, evidence="e" * 64)
        rerun.assert_called_once_with("o/n", 50)
        self.assertEqual(changes, dict(completionCheck=dict(
            next="await-task-checks", head=HEAD, pr=587, checks=["verify"], rerun=[50], failed=["checks", "threads"],
            evidence="e" * 64, outside=["verify"])))
        out = io.StringIO()
        gates.announce("159", changes, self.storage, out=out)
        self.assertIn("run again (its failing test is in a file the pull request does not change): verify", out.getvalue())
        changes, rerun = routed(state_of(), self.storage, rows=[dict(row, attempt=3)], files=files)
        rerun.assert_not_called()
        packet = json.loads(read_plan(self.storage, changes["correction"]))
        self.assertEqual((changes["stage"], packet["checks"][0]["outside"]), ("development", True))
        self.assertIn("is in a file your pull request does not change", packet["instruction"])
        self.assertIn("merge the current main into your head first", packet["instruction"])
        # A test file the pull request changes, or a host that does not list the files, is a finding at once.
        for listed in (("apps/mobile/src/screens/SessionScreen.test.tsx",), None):
            self.assertFalse(gates.outside_diff(row, listed))
        self.assertFalse(gates.outside_diff(check(failing=("verify failed",)), files))
        self.assertTrue(gates.outside_diff(check(failing=("FAILED tests/test_x.py::test_a - boom",)), files))

    def test_unresolved_review_comments_are_a_finding_and_a_task_with_work_in_hand_is_left_alone(self):
        from kit.runtime.plans import save_bytes
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[dict(thread="T1", path="a.ts", line=3)]))).encode())
        thread = dict(thread="T1", path="a.ts", line=3, author="reviewer", body="Leaks the token.")
        changes, _ = routed(state_of(), self.storage, failed=("threads", "reviewed"), threads=[thread], evidence=evidence)
        packet = json.loads(read_plan(self.storage, changes["correction"]))
        self.assertEqual((packet["gate"], packet["threads"], packet["checks"], packet["numbered"]),
                         ("threads", [dict(thread, number=1)], [], True))
        for words in ("review comments nobody resolved", "Thread <number>: corrected", "Thread <number>: not an issue",
                      "A comment without its line stays open"):
            self.assertIn(words, packet["instruction"])
        for held in (dict(active="a1"), dict(correction="c"), dict(gateCorrection=dict(digest="d")),
                     dict(publication=dict(pr=587, head="b" * 40)), dict(artifact="other")):
            with self.subTest(held=held):
                self.assertEqual(routed(state_of(**held), self.storage, rows=[check()])[0], None)
        self.assertIsNone(routed(state_of(), self.storage, failed=("reviewed",))[0])
        # No hosted check of the head is failing (a rollup left stale by an outage that ended): nothing to correct, it waits
        # for the next measurement instead of becoming a correction or a stall.
        waited = routed(state_of(), self.storage, rows=[])[0]
        self.assertEqual((waited["completionCheck"]["next"], "stage" in waited), ("await-task-checks", False))

    def test_spent_corrections_go_to_the_delivery_gate_decision(self):
        changes, _ = routed(state_of(gateFindings=["a", "b", "c"]), self.storage, rows=[check()])
        decision = changes["gateDecision"]
        self.assertEqual((changes["stage"], decision["gate"], decision["head"], decision["reason"], decision["receipt"]),
                         ("adjudicate-delivery-gate", "checks", HEAD, "stage limit", "pr1"))
        self.assertTrue((self.storage / decision["digest"]).exists())


class OwnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Path(directory.name) / "head.pr-evidence"

    def test_every_gate_the_completion_check_can_fail_has_a_named_owner(self):
        packet = dict(pull=dict(checkRollup="ERROR", unresolved=["t"], mergeable="CONFLICTING", reviewedHead=False, draft=True),
                      task=dict(criterionProblems=["x"]), metadata=dict(current=False, valid=False),
                      qaGate=dict(required=True, passed=False), trunk=dict(required=True, passed=False),
                      exemptions=dict(required=True, eligible=False), provenance=dict(exit=1))
        possible = set(failed_completion_gates(packet)) | {"security", "delivery-check"}
        self.assertEqual(possible, set(gates.OWNERS))
        for name, owner in gates.OWNERS.items():
            with self.subTest(name):
                self.assertRegex(owner, r"^(development|qa|process|decision): .+\(")
        self.assertEqual({name for name, owner in gates.OWNERS.items() if "gate_findings.route" in owner},
                         set(gates.FINDING_GATES))

    def test_a_draft_with_every_other_gate_met_is_marked_ready_by_the_process_once_and_decided_only_when_refused(self):
        task = dict(stage="verify-task-completion", active=None, artifact="dev", publication=dict(pr=9, head="h"), prReceipt="r")
        state = dict(tasks={"7": task}, actions=dict(dev=dict(head="h")))
        binding, marked, done, said = dict(slug="o/r"), [], set(), io.StringIO()
        result = dict(next="resolve-task-gates", failed=["draft"], head="h")
        with contextlib.redirect_stderr(said):
            first = gates.route(binding, state, 7, self.storage, result, ready=lambda slug, pr: marked.append((slug, pr)), reran=done)
            again = gates.route(binding, state, 7, self.storage, result, ready=lambda slug, pr: marked.append((slug, pr)), reran=done)
        self.assertEqual((first, again, marked), ({}, {}, [("o/r", 9)]), "marked once, no journal change, measured again next pass")
        self.assertEqual(said.getvalue().count("the process marked it ready for review"), 1)
        seen = {}
        self.assertIsNone(gates.stalled(state, 7, self.storage, result, seen, 0))
        self.assertIsNone(gates.stalled(state, 7, self.storage, result, seen, 10 ** 6), "a draft alone is never decided")
        other = dict(result, failed=["checks", "draft"])
        self.assertFalse(gates.ready_draft(binding, 7, 9, "h", other, mark=lambda *a: marked.append(a)))
        self.assertEqual(len(marked), 1, "another failed gate comes first: nothing is marked")

        def refused(slug, pr):
            raise Refused("the pull request could not be marked ready for review: HTTP 403")
        held = dict(result)
        self.assertIsNone(gates.route(binding, state, 7, self.storage, held, ready=refused, reran=set()))
        gates.stalled(state, 7, self.storage, held, seen, 0)
        decided = gates.stalled(state, 7, self.storage, held, seen, 10 ** 6)
        self.assertEqual(decided["stage"], "adjudicate-delivery-gate")
        self.assertIn("draft (the pull request could not be marked ready for review: HTTP 403)", decided["gateDecision"]["reason"])

    def test_the_ready_write_goes_through_gh_and_names_only_the_tasks_pull_request(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=len(calls) - 1, stderr="GraphQL: no\n")
        gates.mark_ready("o/r", 9, run=run)
        self.assertEqual(calls, [["gh", "pr", "ready", "9", "--repo", "o/r"]])
        with self.assertRaisesRegex(Refused, "could not be marked ready for review: GraphQL: no"):
            gates.mark_ready("o/r", 9, run=run)

    def test_gates_no_step_resolves_go_to_a_decision_once_they_stand_unchanged(self):
        state, seen = state_of(), {}
        result = dict(next="resolve-task-gates", head=HEAD, failed=["reviewed", "criteria"], evidence="e")
        self.assertIsNone(gates.stalled(state, 159, self.storage, result, seen, 0))
        self.assertIsNone(gates.stalled(state, 159, self.storage, result, seen, gates.STALLED_SECONDS - 1))
        self.assertIsNone(gates.stalled(state, 159, self.storage, dict(result, failed=["criteria"]), seen, 5000))
        self.assertIsNone(gates.stalled(state, 159, self.storage, dict(result, failed=["criteria"]), seen, 6000))
        changes = gates.stalled(state, 159, self.storage, dict(result, failed=["criteria"]), seen, 5000 + gates.STALLED_SECONDS)
        decision = changes["gateDecision"]
        self.assertEqual((changes["stage"], decision["gate"], decision["exhausted"]), ("adjudicate-delivery-gate", "criteria", []))
        packet = json.loads(read_plan(self.storage, decision["digest"]))
        self.assertEqual((packet["failed"], packet["evidence"], list(packet["owners"])), (["criteria"], "e", ["criteria"]))
        self.assertEqual(seen, {})
        held = state_of(gateDecision=dict(gate="x"))
        self.assertIsNone(gates.stalled(held, 159, self.storage, result, {"159": (("159", HEAD, ("criteria", "reviewed")), 0)}, 9999))

    def test_the_lead_is_given_a_step_it_can_dispatch_and_the_developer_the_failing_lines(self):
        state = state_of()
        changes, _ = routed(state, self.storage, rows=[check()])
        task = dict(state["tasks"]["159"], **changes)
        cfg = dict(witness=str(self.storage.with_suffix("")))
        step = gates.lead_step(cfg, task, 159, "developer")
        self.assertEqual((step["next"], step["role"], step["gateFinding"]),
                         ("dispatch-role", "developer", dict(gate="checks", pr=587, failed="verify: FAIL src/appEntry.test.tsx")))
        self.assertIn("Dispatch development now", step["reason"])
        for other in (dict(active="dev2"), dict(stage="conformance"), dict(gateCorrection=dict(digest="base-merge"))):
            self.assertIsNone(gates.lead_step(cfg, dict(task, **other), 159, "developer"))
        out = io.StringIO()
        gates.announce(159, changes, self.storage, out)
        self.assertEqual(out.getvalue(), "Task #159 returns to development: PR #587 failed verify: FAIL src/appEntry.test.tsx\n")
        with tempfile.TemporaryDirectory() as scratch:
            fixture = Fixture("development", scratch, gateEvidence="g" * 64)
            packet = json.loads(read_plan(self.storage, changes["correction"]))
            fixture.send(read_plan=Mock(return_value=json.dumps(packet).encode()))
        self.assertIn("The hosted checks of this task's pull request failed on your head: verify", fixture.brief)
        self.assertIn("correction.json", fixture.brief)

    def test_review_comments_are_resolved_once_the_correction_is_the_published_head(self):
        from kit.runtime.plans import save_bytes
        threads = [dict(thread="T1"), dict(thread="T2"), dict(thread="T3")]
        digest = save_bytes(self.storage, json.dumps(dict(head=HEAD, threads=threads, numbered=True)).encode())
        fence, read = Mock(), Mock(return_value=dict(status="behind"))
        answers = {1: "corrected - the token is redacted", 2: "not an issue - the value is public"}
        def state(**task):
            held = state_of(gateFindings=[digest], resolved=[digest], **task)
            held["stages"] = {"159/development": ["fix"]}
            held["actions"]["fix"] = dict(gateEvidence=digest, status="settled", disposition="approved", inputHead=HEAD, head="b" * 40)
            return held
        with patch("kit.runtime.security_threads.developer_answers", return_value=answers), \
                patch("kit.runtime.security_threads.resolve_answered", return_value=["T1"]) as resolve:
            # the correction is not the published head yet
            self.assertIsNone(gates.resolve_threads(dict(slug="o/n"), state(), 159, self.storage, fence, read=read))
            resolve.assert_not_called()
            published = state(publication=dict(pr=587, head="b" * 40))
            self.assertEqual(gates.resolve_threads(dict(slug="o/n"), published, 159, self.storage, fence, read=read),
                             dict(threadsResolved=[digest]))
            # the comments go to the answer writer with the developer's lines; conformance has not confirmed the reason
            self.assertEqual((resolve.call_args.args[1:5], resolve.call_args.kwargs["confirmed"]),
                             ((587, "b" * 40, threads, answers), False))
            done = state(threadsResolved=[digest], publication=dict(pr=587, head="b" * 40))
            self.assertIsNone(gates.resolve_threads(dict(slug="o/n"), done, 159, self.storage, fence, read=read))


class PublicationTests(unittest.TestCase):
    def changes(self, result, route=None, stalled=None, error=None):
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), Mock(), lambda: True)
            self.addCleanup(service.close)
            state = state_of()
            turn = SimpleNamespace(binding=dict(slug="o/n", branch="main"), state=state, key="159", task=state["tasks"]["159"],
                                   issue=159, witness=Path(tmp) / "head", fence=Mock(),
                                   funcs=dict(complete=Mock(return_value=result)))
            with patch.object(gates, "route", return_value=route, side_effect=error) as routed_mock, \
                    patch.object(gates, "stalled", return_value=stalled) as stalled_mock, \
                    patch.object(gates, "announce") as said, patch("sys.stderr", io.StringIO()) as err:
                return service._completion_changes(turn), routed_mock, stalled_mock, said, err.getvalue()

    def test_failed_gates_are_never_left_as_the_task_s_last_word(self):
        failed = dict(next="resolve-task-gates", head=HEAD, failed=["checks"])
        moved = dict(stage="development", correction="d", gateCorrection=dict(head=HEAD, digest="d"))
        changes, route, stalled, said, _ = self.changes(failed, route=moved)
        self.assertEqual((changes["stage"], changes["completionCheck"]), ("development", failed))
        stalled.assert_not_called()
        said.assert_called_once()
        decision = dict(stage="adjudicate-delivery-gate", gateDecision=dict(gate="reviewed"))
        changes, route, stalled, _, _ = self.changes(dict(failed, failed=["reviewed"]), stalled=decision)
        self.assertEqual(changes["stage"], "adjudicate-delivery-gate")
        waiting = dict(completionCheck=dict(next="await-task-checks", head=HEAD, checks=["verify"], rerun=[50]))
        changes, _, _, _, _ = self.changes(failed, route=waiting)
        self.assertEqual(changes["completionCheck"]["next"], "await-task-checks")

    def parked(self, check, route=None, running=False, **task):
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), Mock(), lambda: True)
            self.addCleanup(service.close)
            state = state_of(**dict(dict(stage="completion", completionCheck=check), **task))
            held = state["tasks"]["159"]
            turn = SimpleNamespace(binding=dict(slug="o/n", branch="main"), state=state, key="159", task=held, issue=159,
                                   witness=Path(tmp) / "head", fence=Mock(), starting=False,
                                   parked=gates.parked(state, held), funcs=dict(publish=Mock(), complete=Mock()))
            with patch.object(gates, "route", return_value=route) as route_mock, patch.object(gates, "announce"), \
                    patch.object(gates, "stalled") as stalled, patch.object(gates, "running", return_value=running):
                changes = service._changes(turn) if turn.parked else "not parked"
            stalled.assert_not_called()
            turn.funcs["publish"].assert_not_called()
            return changes, route_mock

    def test_a_task_left_in_another_stage_with_failed_gates_recorded_is_routed_from_where_it_is(self):
        failed = dict(next="resolve-task-gates", head=HEAD, failed=["checks", "threads"], evidence="e" * 64)
        moved = dict(stage="development", correction="d", gateCorrection=dict(head=HEAD, digest="d"))
        changes, route = self.parked(failed, route=moved)
        self.assertEqual(changes, moved)
        self.assertEqual(route.call_args.args[4], failed)
        waiting = dict(failed, next="await-task-checks", rerun=[50], checks=["verify"])
        self.assertIsNone(self.parked(waiting, running=True)[0])
        changes, route = self.parked(waiting, route=moved)
        self.assertEqual((changes, route.call_args.args[4]["next"]), (moved, "resolve-task-gates"))
        # The check passed when it ran again and no comment is left: the stale check is dropped, the stage goes on.
        self.assertEqual(self.parked(waiting)[0], dict(completionCheck=None))
        self.assertIsNone(self.parked(failed)[0])

    def test_the_publication_pass_moves_a_task_parked_in_completion_without_publishing_or_completing_it(self):
        failed = dict(next="resolve-task-gates", head=HEAD, failed=["checks"])
        state = dict(state_of(stage="completion", completionCheck=failed), project="o/n", epoch=1, owner=dict(machine="m"))
        state["tasks"]["8"] = dict(stage="completion", active=None)
        moved = dict(stage="development", correction="d", gateCorrection=dict(head=HEAD, digest="d"))
        store = Mock()
        store.read.side_effect = lambda: ("tip", json.loads(json.dumps(state)))
        store.append.side_effect = lambda tip, live: state.update(live)
        publish, complete = Mock(), Mock()
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), store, lambda: True)
            self.addCleanup(service.close)
            with patch.object(tp, "project_binding", return_value=dict(slug="o/n", branch="main")), \
                    patch.object(gates, "route", return_value=moved), patch.object(gates, "announce") as said:
                service.advance(publish=publish, complete=complete)
        self.assertEqual((state["tasks"]["159"]["stage"], state["tasks"]["159"]["gateCorrection"]["digest"]), ("development", "d"))
        self.assertEqual(state["tasks"]["8"], dict(stage="completion", active=None))
        said.assert_called_once()
        publish.assert_not_called()
        complete.assert_not_called()

    def test_only_a_task_whose_published_head_still_owes_a_finding_is_taken_from_its_stage(self):
        failed = dict(next="resolve-task-gates", head=HEAD, failed=["checks"])
        for task in (dict(stage="qa"), dict(stage="conformance"), dict(stage="security")):
            self.assertNotEqual(self.parked(failed, **task)[0], "not parked", task)
        for task in (dict(active="a1"), dict(stage="development"), dict(stage="verify-task-completion"),
                     dict(stage="owner-decision"), dict(correction="c"), dict(gateCorrection=dict(digest="d")),
                     dict(publication=dict(pr=587, head="b" * 40)), dict(artifact="other"),
                     dict(publication=dict(pr=587, head=HEAD, merged=True)), dict(gateDecision=dict(gate="checks"))):
            self.assertEqual(self.parked(failed, **task)[0], "not parked", task)
        for check in (dict(failed, failed=["reviewed"]), dict(failed, next="await-task-checks"), dict(failed, next="complete")):
            self.assertEqual(self.parked(check)[0], "not parked", check)

    def test_a_check_still_running_is_told_from_one_that_finished(self):
        page = lambda *status: [dict(check_runs=[dict(name="c%d" % n, status=s) for n, s in enumerate(status)])]
        binding = dict(slug="o/n", branch="main")
        self.assertTrue(gates.running(binding, HEAD, read=Mock(return_value=page("completed", "in_progress"))))
        self.assertFalse(gates.running(binding, HEAD, read=Mock(return_value=page("completed", "completed"))))

    def test_a_host_that_cannot_be_read_is_logged_and_tried_again_and_other_results_are_untouched(self):
        failed = dict(next="resolve-task-gates", head=HEAD, failed=["checks"])
        changes, _, _, said, err = self.changes(failed, error=Refused("GitHub Project inventory unavailable"))
        self.assertEqual(changes, dict(completionCheck=failed))
        self.assertIn("Task #159 failed gates pending Refused GitHub Project inventory unavailable", err)
        said.assert_not_called()
        waiting = dict(next="await-task-checks", head=HEAD, checks=["verify"])
        changes, route, stalled, _, _ = self.changes(waiting)
        self.assertEqual(changes, dict(completionCheck=waiting))
        stalled.assert_called_once()  # a wait has no ender of its own: the gate pass bounds it (gate_findings.unended)
        changes, route, stalled, _, _ = self.changes(dict(next="complete", head=HEAD))
        route.assert_not_called()
        stalled.assert_not_called()


class FencedWrites(unittest.TestCase):
    def test_the_publication_marks_a_draft_ready_only_behind_its_fence(self):
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from kit.runtime import task_publication as tp
        order = []
        turn = SimpleNamespace(witness=Path("/w/head"), binding=dict(slug="o/r"), state={}, task={}, issue=7, key="7",
                               fence=lambda: order.append("fence"))
        service = SimpleNamespace(reruns=set(), stalled={}, held={}, _on_train=lambda state, task: False)
        def route(binding, state, issue, storage, result, *, rerun, reran, ready, reopen, member):
            ready("o/r", 9)
            return dict(stage="verify-task-completion")
        with patch.object(tp.gate_findings, "route", route), \
                patch.object(tp.gate_findings, "mark_ready", lambda slug, pr: order.append(("ready", slug, pr))):
            tp.TaskPublication._gate_findings(service, turn, dict(failed=["draft"]))
        self.assertEqual(order, ["fence", ("ready", "o/r", 9)])


if __name__ == "__main__":
    unittest.main()
