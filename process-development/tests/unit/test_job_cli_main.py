import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import job_cli
from kit.runtime.dispatch import Refused

BINDING = dict(slug="o/r", root="/r", branch="main", project=dict(train=dict(readyStatus="Ready")))


def run(argv, via=None, **patches):
    out, err = io.StringIO(), io.StringIO()
    names = dict(project_binding=Mock(return_value=dict(BINDING)))
    names.update(patches)
    stack = contextlib.ExitStack()
    for name, value in names.items():
        stack.enter_context(patch.object(job_cli, name, value))
    with stack, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            full = [argv[0], "--project", "/p", *argv[1:]]
            if via is None:
                job_cli.main(full)
            else:
                parser = job_cli.build_parser()
                via(parser, parser.parse_args(full), dict(BINDING))
            code = 0
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue()


class JobCliOperationTests(unittest.TestCase):
    def test_due_reports_slots_for_an_instant_or_for_everything_missed_since(self):
        plan = dict(jobs=[])
        due = Mock(return_value=[("train-build", "o/r/train-build/x")])
        latest = Mock(return_value=[("progress", "o/r/progress/y")])
        patches = dict(schedules=Mock(return_value=plan), due=due, latest_due=latest)
        code, out, _ = run(["due", "--at", "2026-12-02T01:30:00-05:00", "--train-enabled"], **patches)
        self.assertEqual((code, json.loads(out)), (0, [dict(job="train-build", slot="o/r/train-build/x")]))
        self.assertEqual(due.call_args.kwargs, dict(schedules=plan, train_enabled=True, session_timers=False))
        code, out, _ = run(["due", "--at", "2026-12-02T01:30:00-05:00", "--since", "2026-12-01T00:00:00+00:00",
                            "--session-timers"], **patches)
        self.assertEqual(json.loads(out), [dict(job="progress", slot="o/r/progress/y")])
        self.assertEqual(latest.call_args.args[0], "o/r")
        self.assertTrue(latest.call_args.kwargs["session_timers"])
        code, _, err = run(["due", "--at", "not-a-time"], **patches)
        self.assertEqual(code, 2)
        self.assertIn("Invalid isoformat", err)

    def test_queue_and_pull_inspections_print_only_what_their_reader_returns(self):
        ready = Mock(return_value=dict(items=[1]))
        reviews = Mock(return_value=dict(items=[2]))
        code, out, _ = run(["queue", "--job", "train-build"], train_inventory=ready)
        self.assertEqual((code, json.loads(out)), (0, dict(items=[1])))
        ready.assert_called_once_with(BINDING, "Ready")
        code, out, _ = run(["queue", "--job", "completed-work-review"], review_inventory=reviews)
        self.assertEqual(json.loads(out), dict(items=[2]))
        for operation, name in (("review", "inspect_pull"), ("metadata", "review_metadata"),
                                ("inspect-merge", "inspect_manual_merge")):
            reader = Mock(return_value=dict(operation=operation))
            code, out, _ = run([operation, "--pr", "4", "--head", "h"], **{name: reader})
            self.assertEqual((code, json.loads(out)), (0, dict(operation=operation)))
            reader.assert_called_once_with(BINDING, 4, "h")
        packet = Mock(return_value=dict(packet=True))
        run(["review-packet", "--issue", "3", "--pr", "4", "--head", "h", "--previous-head", "p"], review_packet=packet)
        self.assertEqual(packet.call_args.args[:5], (BINDING, 3, 4, "h", "p"))
        self.assertIsNone(packet.call_args.args[5])
        with tempfile.TemporaryDirectory() as tmp:
            saved = Mock(return_value="digest")
            archived = []
            packet = Mock(side_effect=lambda *a: archived.append(a[5](b"data")) or dict(packet=True))
            code, out, _ = run(["review-packet", "--issue", "3", "--pr", "4", "--head", "h", "--evidence-dir", tmp],
                               review_packet=packet, save_bytes=saved)
            self.assertEqual((json.loads(out), archived), (dict(packet=True), ["digest"]))
            saved.assert_called_once_with(Path(tmp), b"data")

    def test_misused_options_and_runtime_failures_exit_with_a_message(self):
        cases = [
            (["due"], "due requires a timestamp"),
            (["due", "--at", "2026-12-02T00:00:00+00:00", "--job", "train-build"], "due requires"),
            (["due", "--at", "2026-12-02T00:00:00+00:00", "--pr", "1"], "belong to review"),
            (["due", "--at", "2026-12-02T00:00:00+00:00", "--issue", "1"], "belong to review-packet"),
            (["due", "--at", "2026-12-02T00:00:00+00:00", "--base", "b"], "unexpected verification options"),
            (["queue"], "queue requires a job"),
            (["queue", "--job", "train-build", "--at", "x"], "queue requires a job"),
            (["queue", "--job", "train-build", "--since", "x"], "--since belongs to due"),
            (["review", "--pr", "4"], "review requires"),
            (["metadata", "--head", "h", "--pr", "4", "--at", "x"], "review requires"),
            (["review-packet", "--pr", "4", "--head", "h"], "review-packet requires"),
            (["review-packet", "--issue", "1", "--pr", "4", "--head", "h", "--job", "train-build"], "review-packet requires"),
            (["verify-build", "--base", "b"], "verify-build requires"),
            (["verify-matrix", "--pr", "1", "--base", "b"], "verify-matrix requires"),
            (["bogus"], "invalid choice"),
        ]
        for argv, message in cases:
            with self.subTest(argv):
                code, out, err = run(argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
        for error in (OSError("disk"), KeyError("k"), RuntimeError("boom")):
            code, _, err = run(["queue", "--job", "train-build"], train_inventory=Mock(side_effect=error))
            self.assertEqual(code, 2)
            self.assertIn(str(error), err)
        code, _, err = run(["review", "--pr", "1", "--head", "h"], inspect_pull=Mock(side_effect=Refused("not allowed")))
        self.assertEqual(code, 2)
        self.assertIn("not allowed", err)


class JobCliVerificationTests(unittest.TestCase):
    def test_build_verification_prints_its_result_and_fails_the_command_when_it_did_not_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            verify = Mock(return_value=dict(passed=True, log="x"))
            argv = ["verify-build", "--base", "b", "--head", "h", "--image", "img", "--evidence-dir", tmp]
            code, out, _ = run(argv, via=job_cli.verify_build_command, verify_build=verify)
            self.assertEqual((code, json.loads(out)["passed"]), (0, True))
            self.assertEqual(verify.call_args.args, (BINDING, "b", "h", "img"))
            saved = Mock()
            archiving = Mock(side_effect=lambda *a, archive: archive(b"log") and dict(passed=True))
            run(argv, via=job_cli.verify_build_command, verify_build=archiving, save_bytes=saved)
            saved.assert_called_once_with(Path(tmp), b"log")
            code, out, _ = run(argv, via=job_cli.verify_build_command, verify_build=Mock(return_value=dict(passed=False)))
            self.assertEqual((code, json.loads(out)), (1, dict(passed=False)))

    def test_matrix_verification_pins_the_registered_executor_and_the_train_refs(self):
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["verify-matrix", "--pr", "9", "--base", "b", "--head", "h", "--image", "img", "--evidence-dir", tmp]
            policy = json.dumps(dict(matrix=[dict(id="a"), dict(id="b")])).encode()
            snapshot = Mock(return_value=dict(exit=3, rows=2))
            confirm = Mock()
            seen = {}

            def source(path, project, train):
                seen["project"] = dict(project)
                return path / "src"
            common = dict(broker_config=Mock(return_value=Path(tmp) / "missing.json"), train_source=source,
                          snapshot_matrix=snapshot, confirm_train_refs=confirm)
            with patch.object(job_cli.subprocess, "check_output", return_value=policy) as shown:
                code, out, _ = run(argv, via=job_cli.verify_matrix_command, **common)
                self.assertEqual((code, json.loads(out)), (3, dict(exit=3, rows=2)))
                self.assertEqual(snapshot.call_args.args[3:5], ("img", ["a", "b"]))
                self.assertEqual(shown.call_args.args[0][-1], "b:.process/project.json")
                self.assertNotIn("matrixExecutor", seen["project"])
                confirm.assert_called_once()

    def test_a_registered_matrix_pins_the_image_and_supplies_the_executor_for_its_own_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            registered = Path(tmp) / "registered.json"
            project = dict(slug="o/r")
            with patch.object(job_cli, "broker_config", return_value=Path(tmp) / "missing.json"):
                job_cli.register_matrix_executor(project, "img")
            self.assertNotIn("matrixExecutor", project)
            registered.write_text("{}")
            plain = Mock(return_value=dict(project="o/r"))
            shown = [Mock(return_value=dict(project="o/r", matrixExecutor="exec")), plain, Mock(return_value=dict(project="x/y"))]
            for private, image, message in ((shown[0], "img", None), (plain, "img", None),
                                            (shown[0], "other", "registered native matrix image"),
                                            (shown[2], "img", "another project")):
                with self.subTest(message), patch.object(job_cli, "broker_config", return_value=registered), \
                        patch.object(job_cli, "private_configuration", private), \
                        patch.object(job_cli, "matrix_image", Mock(return_value="img")):
                    project = dict(slug="o/r")
                    if message:
                        with self.assertRaisesRegex(Refused, message):
                            job_cli.register_matrix_executor(project, image)
                    else:
                        job_cli.register_matrix_executor(project, image)
                        self.assertEqual(project.get("matrixExecutor"), "exec" if private is shown[0] else None)


if __name__ == "__main__":
    unittest.main()
