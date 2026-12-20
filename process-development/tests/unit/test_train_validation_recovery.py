import io
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch

from kit.runtime import promotion_record as pr


TRAIN = dict(pr=17, base="b" * 40, head="a" * 40, body="c" * 64)
CHANGED = "2026-12-04T17:00:00Z"
RUN = dict(event="pull_request_target", path=".github/workflows/trusted-train.yml", display_title="trusted-train-17",
           head_repository=dict(full_name="o/r"), run_number=3, run_attempt=1, created_at="2026-12-04T17:00:05Z",
           status="completed", conclusion="failure", id=70)
AT = 1796403600  # 2026-12-04T17:00:00Z


class TrainValidationRecoveryTests(unittest.TestCase):
    def recover(self, runs, now=AT + 30):
        write = Mock()
        reason = pr.recover_train_validation("o/r", TRAIN, CHANGED, read=lambda args: dict(workflow_runs=runs),
                                             write=write, now=now)
        return reason, write

    def test_a_failed_hosted_validation_is_run_again_and_rejects_the_train_only_after_its_reruns(self):
        for conclusion in ("failure", "cancelled", "timed_out"):
            reason, write = self.recover([dict(RUN, conclusion=conclusion)])
            write.assert_called_once_with("repos/o/r/actions/runs/70/rerun")
            self.assertIn(conclusion + "; running it again (re-run 1 of 3)", reason)
        reason, write = self.recover([dict(RUN, run_attempt=3)])
        self.assertIn("re-run 3 of 3", reason)
        with self.assertRaisesRegex(pr.TrainRejected, "hosted train validation failure after 3 re-runs"):
            self.recover([dict(RUN, run_attempt=4)])

    def test_a_running_passed_or_missing_validation_is_named_without_a_rerun(self):
        cases = (([dict(RUN, status="in_progress", conclusion=None)], "is running"),
                 ([dict(RUN, conclusion="success")], "earlier description"),
                 ([], "has not started yet"),
                 ([dict(RUN, conclusion="skipped")], "has not started yet"),
                 ([dict(RUN, display_title="trusted-train-18")], "has not started yet"))
        for runs, text in cases:
            reason, write = self.recover(runs)
            self.assertIn(text, reason)
            write.assert_not_called()
        self.assertEqual(self.recover([], now=AT + pr.VALIDATION_GRACE)[0], "untriggered")
        self.assertEqual(self.recover([dict(RUN, conclusion="skipped")], now=AT + pr.VALIDATION_GRACE + 1)[0], "untriggered")

    def test_a_refused_rerun_names_what_github_said(self):
        pr.rerun_hosted("repos/o/r/actions/runs/70/rerun", run=Mock(return_value=Mock(returncode=0, stderr="")))
        with self.assertRaisesRegex(pr.Refused, "could not be run again: gone"):
            pr.rerun_hosted("repos/o/r/actions/runs/70/rerun", run=Mock(return_value=Mock(returncode=1, stderr="gone\n")))


class MergeWaitTests(unittest.TestCase):
    def test_a_wait_is_said_once_for_each_reason_and_again_after_five_minutes(self):
        out, now = io.StringIO(), [1000.0]
        pr._waits.clear()
        for step, reason in ((0, "one"), (10, "one"), (20, "two"), (30, "two"), (400, "two")):
            now[0] = 1000.0 + step
            self.assertIsNone(pr.waiting(reason, clock=lambda: now[0], out=out))
        self.assertEqual(out.getvalue().splitlines(),
                         ["Train merge pending one", "Train merge pending two", "Train merge pending two"])

    def test_the_trains_own_validation_run_never_rejects_it_from_the_check_list(self):
        binding = dict(slug="o/r", project=dict(matrix=[]))
        def checks(rows):
            run = Mock(return_value=Mock(returncode=0, stdout=json.dumps(rows)))
            result = pr.current_train_checks(binding, dict(pr=4, head="a" * 40), run)
            self.assertEqual(run.call_args.args[0][-1], "name,bucket,workflow,link")
            return result
        verify = dict(name="verify", bucket="pass", workflow="ci")
        self.assertTrue(checks([verify, dict(name="validate", bucket="fail", workflow="trusted-train")]))
        self.assertFalse(checks([dict(name="validate", bucket="fail", workflow="trusted-train")]))
        with self.assertRaisesRegex(pr.TrainRejected, "failed hosted checks: verify"):
            checks([dict(verify, bucket="fail")])


class HostedValidatorTests(unittest.TestCase):
    KIT = Path(__file__).resolve().parents[2]/"kit"

    def test_an_unreadable_journal_is_read_again_before_the_validator_refuses(self):
        tool = runpy.run_path(str(self.KIT/"scripts/pr-metadata.py"))
        verify, bad = tool["verify_hosted_principal"], tool["BadInput"]
        once = Mock(side_effect=[bad("authenticated principal evidence unavailable or invalid"), True])
        with patch.dict(verify.__globals__, hosted_principal_matches=once), patch("time.sleep") as sleep:
            verify("o/r", {}, "main", {}, {})
        self.assertEqual((once.call_count, sleep.call_count), (2, 1))
        for answers, text in (([bad("unavailable")] * 5, "unavailable"), ([False] * 5, "does not match")):
            with patch.dict(verify.__globals__, hosted_principal_matches=Mock(side_effect=answers)), patch("time.sleep"):
                with self.assertRaisesRegex(bad, text):
                    verify("o/r", {}, "main", {}, {})

    def test_the_hosted_workflow_prints_why_the_validator_refused(self):
        text = (self.KIT/"templates/trusted-train.yml").read_text()
        self.assertIn('raise SystemExit("train metadata validation failed: " + "; ".join(messages))', text)


class TrainLogTests(unittest.TestCase):
    def test_a_train_build_failure_names_its_words_and_where_it_was_raised(self):
        from kit.runtime.assembly_service import failure_words
        class Refused(Exception):
            """A script's own refusal: the same name as the process's, another class."""
        for error, words in ((Refused("no  train\nmembers"), ["Refused", "no train members"]), (Refused(), ["Refused"])):
            try:
                raise error
            except Refused as caught:
                said = failure_words(caught)
            self.assertEqual(said[:-1], words)
            self.assertRegex(said[-1], r"^at test_train_validation_recovery\.py:\d+$")
        self.assertEqual(failure_words(ValueError("x" * 500)), ["ValueError", "x" * 400])

    def test_the_draft_sweep_runs_every_half_hour_and_a_failure_only_says_so(self):
        from kit.runtime import promotion
        service = promotion.PromotionService.__new__(promotion.PromotionService)
        service.cfg = dict(worktree="/project")
        state = dict(project="o/r")
        with patch.object(promotion, "project_binding", return_value=dict(slug="o/r")), \
                patch("kit.runtime.train_cleanup.close_superseded_trains", return_value=[502]) as close, \
                patch("sys.stderr", new=io.StringIO()) as log:
            service.sweep_drafts(state)
            service.sweep_drafts(state)
            close.assert_called_once()
            self.assertIn("Superseded draft train closed 502", log.getvalue())
            service.sweep_at = 0
            close.side_effect = pr.Refused("GitHub said no")
            service.sweep_drafts(state)
            self.assertIn("Superseded train sweep pending Refused GitHub said no", log.getvalue())
        with patch.object(promotion, "project_binding", return_value=dict(slug="other/r")), \
                patch("kit.runtime.train_cleanup.close_superseded_trains") as close:
            service.sweep_at = 0
            service.sweep_drafts(state)
            close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
