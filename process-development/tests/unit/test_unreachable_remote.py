import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import defects, director_channel, journal, pull_review, scope_intake, tracker, train_source
from kit.runtime.dispatch import Refused

REFUSED = "fatal: unable to access 'https://github.com/o/r/': Failed to connect to github.com port 443 after 32 ms: Couldn't connect to server"


def reply(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class JournalRemoteTests(unittest.TestCase):
    def journal(self, replies):
        book = journal.Journal.__new__(journal.Journal)
        book.remote, book._run = "https://github.com/o/r", Mock(side_effect=replies)
        return book

    def test_a_remote_that_could_not_be_reached_is_asked_again_until_it_answers(self):
        book = self.journal([reply(128, err=REFUSED), reply(128, err=REFUSED), reply(0, out="a" * 40 + "\trefs/heads/process-state\n")])
        pauses = []
        self.assertEqual(book._remote("ls-remote", pause=pauses.append).stdout[:40], "a" * 40)
        self.assertEqual(pauses, [0.25, 0.5])
        with patch.object(journal.time, "sleep"):
            self.assertEqual(self.journal([reply(128, err=REFUSED), reply(0, out="b" * 40 + "\tref\n")]).head(), "b" * 40)

    def test_any_other_failure_is_returned_at_once_and_an_unreachable_remote_ends_after_its_tries(self):
        book = self.journal([reply(1, err="! [rejected] (stale info)")])
        self.assertEqual(book._remote("push", pause=Mock(side_effect=AssertionError)).returncode, 1)
        down = self.journal([reply(128, err=REFUSED)] * journal.REMOTE_TRIES)
        self.assertEqual(down._remote("ls-remote", pause=lambda _: None).returncode, 128)
        self.assertEqual(down._run.call_count, journal.REMOTE_TRIES)
        no_ref = self.journal([reply(2)])
        self.assertIsNone(no_ref.head())

    def test_project_git_reads_and_the_review_clone_are_repeated_the_same_way(self):
        answers = [reply(128, err=REFUSED), reply(0, out="sha\tref\n")]
        with patch.object(train_source.subprocess, "run", Mock(side_effect=answers)) as run:
            self.assertEqual(train_source.git("/r", "ls-remote", "origin", pause=lambda _: None), "sha\tref")
        self.assertEqual(run.call_count, 2)
        with patch.object(train_source.subprocess, "run", Mock(return_value=reply(128, err="fatal: bad object"))) as run:
            with self.assertRaises(Refused):
                train_source.git("/r", "show", "x")
        self.assertEqual(run.call_count, 1)
        cloned = Mock(side_effect=[SimpleNamespace(returncode=128, stderr=REFUSED.encode()), SimpleNamespace(returncode=0, stderr=b"")])
        done = pull_review.clone_default(["git"], "main", "https://github.com/o/r", "/nowhere/clone", run=cloned, pause=lambda _: None)
        self.assertEqual((done.returncode, cloned.call_count), (0, 2))


class SelectionTests(unittest.TestCase):
    def test_a_failed_launch_is_worded_like_a_refusal_for_the_next_task(self):
        self.assertEqual(director_channel.seat_failure(Refused("the Task waits for a slot")), "the Task waits for a slot")
        self.assertEqual(director_channel.seat_failure(RuntimeError("journal remote unavailable")),
                         "its team could not be launched: RuntimeError journal remote unavailable")
        self.assertEqual(director_channel.seat_failure(RuntimeError()), "its team could not be launched: RuntimeError")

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
                answers.append(step.failed("Refused matrix could not measure the train (exit 2, log %064x)" % number))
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
