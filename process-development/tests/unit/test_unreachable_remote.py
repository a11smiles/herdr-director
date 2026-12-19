import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import defects, director_channel, scope_intake, tracker
from kit.runtime.dispatch import Refused

REFUSED = "fatal: unable to access 'https://github.com/o/r/': Failed to connect to github.com port 443 after 32 ms: Couldn't connect to server"


def reply(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class SelectionTests(unittest.TestCase):
    def test_a_failed_readiness_check_is_named_by_its_conditions_and_an_open_question_in_words(self):
        root, said = "/checkout", tracker.unready_words
        self.addCleanup(tracker.MEASURED.clear)
        tracker.MEASURED[(root, 123)] = ["Condition 5 failed: blockers not merged or in the change the branch starts from: #456."]
        tracker.MEASURED[(root, 456)] = ["Condition 2 failed: open Questions: #789, #790.", "Condition 6 failed: no lane."]
        self.assertEqual(said(root, 123), "its readiness check failed: Condition 5 failed: blockers not merged or in the change "
                                          "the branch starts from: #456")
        self.assertEqual(said(root, 456), "it waits on the owner's answer to open Question #789, #790; its readiness check failed: "
                                          "Condition 2 failed: open Questions: #789, #790; Condition 6 failed: no lane")
        # a check that was not the project's own, or that named nothing, says so and is never silent
        self.assertEqual(said(root, 789), "its readiness check failed and named no condition")

    def test_a_failed_launch_is_worded_like_a_refusal_for_the_next_task(self):
        self.assertEqual(director_channel.seat_failure(Refused("the Task waits for a slot")), "the Task waits for a slot")
        try:
            raise RuntimeError("journal remote unavailable")
        except RuntimeError as raised:
            self.assertRegex(director_channel.seat_failure(raised),
                             r"^its team could not be launched: RuntimeError at test_unreachable_remote\.py:\d+ in \w+ journal remote unavailable$")
        # One that was never raised has no place to name.
        self.assertEqual(director_channel.seat_failure(RuntimeError()), "its team could not be launched: RuntimeError at an unknown place")

    def test_a_ready_task_selection_never_reached_says_what_selection_did_instead(self):
        self.assertEqual(tracker.unreached(451, dict(next="resume-existing-pr")),
                         "ready by its own check; selection took #451 (resume-existing-pr) before reaching it")
        self.assertEqual(tracker.unreached(None, dict(next="await-requirement-review")),
                         "ready by its own check; selection ended with await-requirement-review before reaching it")
        earlier = [dict(iteration="i", title="MVP1", tasks=[dict(issue=339, status="Todo"), dict(issue=361, status="Planned")])]
        lines = tracker.open_iteration_report(earlier, 451, set(), lambda issue: [], waits={361: "its readiness check failed"},
                                              result=dict(next="resume-existing-pr"))
        self.assertEqual(lines, ["Iteration MVP1 still open: #339 ready by its own check; selection took #451 "
                                 "(resume-existing-pr) before reaching it; #361 its readiness check failed"])

    def test_the_reasons_of_the_last_own_selection_are_kept_for_the_report(self):
        ctx = SimpleNamespace(queue=dict(issues=[], iteration="i"), refresh_pr=None, binding=dict(slug="o/kept"),
                              passed=[(361, "its readiness check failed")])
        scope_intake.selection_log(ctx, dict(next="no-eligible-task"), emit=lambda _: None)
        self.assertEqual(scope_intake.passed_over(dict(slug="o/kept")), {361: "its readiness check failed"})
        self.assertEqual(scope_intake.passed_over(dict(slug="o/other")), {})


class DefectTests(unittest.TestCase):
    def test_a_failure_that_repeats_is_said_once_paced_and_raised_as_a_defect(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg, said, now = dict(witness=tmp + "/head"), [], [1000.0]
            step = defects.Repeated(cfg, "train-reconciliation", "train reconciliation", clock=lambda: now[0], out=said.append)
            answers = []
            for number in range(12):
                now[0] += 60
                answers.append(step.failed("Refused matrix could not measure the train (exit 2, log %064x): qa-matrix: 3.%02d GiB "
                                           "free memory is below the 8 GiB full matrix floor" % (number, number)))
            self.assertEqual([fresh for fresh, _ in answers], [True] + [False] * 11)
            self.assertEqual([pace for _, pace in answers], [60, 60, 60, 60, 60, 120, 240, 480, 480, 480, 480, 480])
            self.assertEqual(len(said), 1)
            self.assertIn("Process defect: train reconciliation has failed 10 passes in a row over 9 minutes: Refused matrix", said[0])
            self.assertEqual([row["passes"] for row in defects.open_defects(cfg)], [12])
            self.assertEqual(step.failed("Refused another cause"), (True, 60))
            step.passed()
            self.assertEqual(said[-1], "Process defect ended: train reconciliation works again after 1 failed passes")
            self.assertEqual(defects.open_defects(cfg), [])

    def test_no_defect_is_on_record_when_none_was_raised(self):
        self.assertEqual(defects.open_defects(dict(witness="/nowhere/at/all/head")), [])
        step = defects.Repeated(dict(witness="/nowhere/at/all/head"), "k", "a step", out=Mock(side_effect=AssertionError))
        self.assertEqual(step.failed("x"), (True, 60))
        step.passed()
        self.assertEqual(step.count, 0)


if __name__ == "__main__":
    unittest.main()
