import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
OWNERS = ["product-owner", "project-manager", "business-analyst", "application-architect", "codex-reviewer"]


def tracker(**changes):
    value = {"kind": "github-project", "owner": "example", "number": 7, "statusField": "Status",
             "statuses": [{"name": "Todo", "setBy": ["application-architect"]},
                          {"name": "Planned", "setBy": ["application-architect"]},
                          {"name": "In Progress", "setBy": ["application-architect"]},
                          {"name": "Complete", "setBy": ["application-architect"]},
                          {"name": "Ready", "setBy": ["codex-reviewer"]},
                          {"name": "Parked", "setBy": ["codex-reviewer"], "refusal": "Reviewers only."},
                          {"name": "Done", "setBy": ["product-owner"]},
                          {"name": "Asked", "setBy": ["application-architect"]}],
             "scriptSetBy": ["application-architect"],
             "completion": {"status": "Complete", "finished": ["Complete", "Ready", "Done"]},
             "questions": {"type": "Question", "statuses": ["Asked"]}}
    value.update(changes)
    return value


def project(**changes):
    value = {"repository": {"slug": "example/project"}, "owners": dict.fromkeys(OWNERS, []),
             "labels": {"question": "question"}, "review": {"codeReviewer": "copilot"}, "tracker": tracker()}
    value.update(changes)
    return {key: item for key, item in value.items() if item is not None}


def load(data):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    (root / ".process").mkdir()
    (root / ".process/project.json").write_text(data if isinstance(data, str) else json.dumps(data))
    isfile = os.path.isfile
    # The file is read as written: no shared-release defaults are merged over it.
    with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(root)), \
            patch("os.path.isfile", lambda path: False if str(path).endswith("config.json") else isfile(path)):
        script = runpy.run_path(str(SCRIPTS / "set_status.py"))
    tmp.cleanup()
    return script


class SetStatusProjectTests(unittest.TestCase):
    def test_a_complete_project_file_yields_every_key_the_status_command_reads(self):
        script = load(project())
        self.assertIsNone(script["PROJECT_ERROR"])
        self.assertEqual((script["REPOSITORY"], script["OWNER"], script["PROJECT"], script["COMPLETE"]),
                         ("example/project", "example", "7", "Complete"))
        self.assertEqual(script["QUESTION_LABEL"], "question")
        self.assertEqual(script["CODE_REVIEWER"], "copilot")
        self.assertEqual(script["FINISHED"], ("Complete", "Ready", "Done"))
        self.assertEqual(script["SETTABLE"], ("Todo", "Planned", "In Progress", "Complete", "Asked"))
        self.assertTrue(script["USAGE"].endswith('<Todo|Planned|"In Progress"|Complete|Asked>'))
        self.assertEqual(script["REFUSALS"]["parked"], "Reviewers only.")
        self.assertEqual(script["REFUSALS"]["ready"], "Only Codex sets Ready.")
        self.assertIsNone(script["SKIPPED"])

    def test_every_wrong_key_is_named_in_the_project_error(self):
        def bad(path, value):
            data = project()
            target = data
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            return data
        cases = [
            ("not json", "can't read project.json"),
            ("[1]", "project.json must be an object"),
            (bad(["repository"], []), "repository must be an object"),
            (bad(["repository", "slug"], "noslash"), "repository.slug must be owner/name"),
            (bad(["repository", "slug"], ""), "repository.slug must be a non-empty string"),
            (bad(["labels", "question"], 3), "labels.question must be"),
            (bad(["review", "codeReviewer"], ""), "review.codeReviewer must be"),
            (bad(["tracker"], 5), "tracker must be an object"),
            (bad(["owners"], []), "owners must be an object"),
            (bad(["tracker", "number"], True), "tracker.number must be a positive integer"),
            (bad(["tracker", "number"], 0), "tracker.number must be a positive integer"),
            (bad(["tracker", "ownerType"], "Team"), "tracker.ownerType names Team"),
            (bad(["tracker", "statuses"], []), "tracker.statuses must be a non-empty list"),
            (bad(["tracker", "statuses"], [{"name": "A", "setBy": ["product-owner"]},
                                           {"name": "A", "setBy": ["product-owner"]}]), "repeats A"),
            (bad(["tracker", "statuses"], [{"name": "A", "setBy": ["nobody"]}]), "names nobody"),
            (bad(["tracker", "statuses"], [3]), "tracker.statuses[0] must be an object"),
            (bad(["tracker", "requirementCoverage"], "yes"), "requirementCoverage must be a boolean"),
            (bad(["tracker", "completion", "status"], "Nope"), "tracker.completion.status names Nope"),
            (bad(["tracker", "completion", "finished"], ["Todo"]), "which comes before Complete"),
            (bad(["tracker", "completion", "finished"], []), "must be a non-empty list"),
            (bad(["tracker", "scriptSetBy"], "x"), "tracker.scriptSetBy must be a non-empty list"),
        ]
        missing = project()
        del missing["tracker"]["questions"]
        cases.append((missing, "tracker.questions is required"))
        for data, expected in cases:
            with self.subTest(expected=expected):
                script = load(data)
                self.assertIn(expected, script["PROJECT_ERROR"])
                self.assertIsNone(script["TRACKER"])

    def test_a_project_without_the_pieces_the_command_needs_is_skipped_with_its_reason(self):
        other = project()
        other["tracker"]["kind"] = "other"
        for data, reason in ((project(tracker=None), "no tracker"), (project(repository=None), "no repository"),
                             (other, "tracker kind other isn't supported")):
            with self.subTest(reason=reason):
                script = load(data)
                self.assertIn(reason, script["SKIPPED"])
                self.assertEqual(script["skipped_reason"](dict(script["PROJECT_VALUES"])), script["SKIPPED"])

    def test_main_validates_arguments_before_any_board_call(self):
        other = project()
        other["tracker"]["kind"] = "other"
        for data, reason in ((project(tracker=None), "no tracker"), (other, "tracker kind other isn't supported")):
            skipped, err = load(data), io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(skipped["main"](["1", "Planned"]), 0)
            self.assertIn("set-status: skipped: " + skipped["SKIPPED"], err.getvalue())
            self.assertIn(reason, err.getvalue())
        script = load(project())
        calls = []
        with patch.dict(script["main"].__globals__, set_status=lambda *a, **k: calls.append(a) or 0):
            for args, code, message in (
                    (["abc", "Planned"], 1, "usage:"), (["0", "Planned"], 1, "usage:"), (["1"], 1, "usage:"),
                    (["1", "Bogus"], 1, "usage:"), (["1", "done"], 2, "Only the user sets Done."),
                    (["1", "Ready"], 2, "Only Codex sets Ready."), (["1", "Parked"], 2, "Reviewers only."),
                    (["--plan-if-todo", "x"], 1, "usage:")):
                with self.subTest(args=args):
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        self.assertEqual(script["main"](args), code)
                    self.assertIn(message, err.getvalue())
            self.assertEqual(calls, [])
            self.assertEqual(script["main"](["12", "Planned"]), 0)
            self.assertEqual(script["main"](["--plan-if-todo", "13"]), 0)
        self.assertEqual(calls, [(12, "Planned"), (13, "Planned")])

    def test_main_reports_a_broken_project_file_as_exit_one_and_a_gh_failure_as_exit_three(self):
        broken = load("not json")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(broken["main"](["1", "Planned"]), 1)
        self.assertIn("set-status: project.json: can't read", err.getvalue())
        script = load(project())
        for error, expected in ((script["Failure"]("gh down"), "set-status: gh down"),
                                (KeyError("x"), "unexpected gh output: KeyError('x')")):
            with self.subTest(error=expected):
                def fail(*args, **kwargs):
                    raise error
                err = io.StringIO()
                with patch.dict(script["main"].__globals__, set_status=fail), contextlib.redirect_stderr(err):
                    self.assertEqual(script["main"](["1", "Planned"]), 3)
                self.assertIn(expected, err.getvalue())

    def test_interrupt_handler_exits_with_the_signal_code_and_installation_covers_three_signals(self):
        script = load(project())
        import signal
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stop:
            script["interrupt"](signal.SIGTERM, None, "tool")
        self.assertEqual(stop.exception.code, 143)
        self.assertEqual(err.getvalue(), "tool: interrupted by SIGTERM\n")
        with patch("signal.signal") as install:
            script["install_interrupt"]("tool")
        self.assertEqual({c.args[0] for c in install.call_args_list},
                         {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
            install.call_args_list[0].args[1](signal.SIGINT, None)
        self.assertEqual(stop.exception.code, 130)

    def test_text_helpers_join_and_quote_names_for_messages(self):
        script = load(project())
        self.assertEqual([script["joined"](["A"], "or"), script["joined"](["A", "B"], "or"),
                          script["joined"](["A", "B", "C"], "and")], ["A", "A or B", "A, B and C"])
        self.assertEqual((script["quoted"]("In Progress"), script["quoted"]("Todo")), ('"In Progress"', "Todo"))
