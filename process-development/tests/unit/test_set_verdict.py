"""set-verdict: arguments, configuration, checks, the comment and Status steps, and every exit code, with a scripted gh."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPT = Path(settings.__file__).resolve().parents[1] / "adapters/codex/scripts/set-verdict.py"
SLUG, OWNER, NUMBER = "example-org/example-repo", "example-owner", 3
HEAD = "0123456789abcdef0123456789abcdef01234567"
OTHER = "f" * 40
NAMES = ("Todo", "Complete", "Ready", "Not Ready", "Done")
MARKER = re.compile(r"^<!-- review-verdict head=([0-9a-f]{40}) verdict=(.+) at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ -->$")


def project(codex=True, reviewer="reviewer", tracker=True):
    statuses = [{"name": "Todo", "setBy": ["lead"]}, {"name": "Complete", "setBy": ["lead"]},
                {"name": "Ready", "setBy": [reviewer]}, {"name": "Not Ready", "setBy": [reviewer]},
                {"name": "Done", "setBy": ["boss"]}, {"name": "Asked", "setBy": ["lead"]}]
    data = {"repository": {"host": "github", "slug": SLUG, "defaultBranch": "main"},
            "owners": {name: ["x"] for name in ("lead", reviewer, "boss")}}
    if tracker:
        data["tracker"] = {"kind": "github-project", "owner": OWNER, "number": NUMBER, "title": "T",
                           "statusField": "Status", "statuses": statuses, "scriptSetBy": ["lead"],
                           "completion": {"status": "Complete", "finished": ["Complete", "Ready", "Done"]},
                           "questions": {"type": "Question", "statuses": ["Asked"]}}
    if codex:
        data["codex"] = {"role": "reviews", "reviewer": reviewer}
    return data


def read_answer(status="Complete", heads=(HEAD,), comments=(), on_project=True, total=None, board=True):
    nodes = [{"id": "decoy", "project": {"number": 99, "owner": {"login": OWNER}},
              "fieldValueByName": {"name": "Done"}}]
    if on_project:
        nodes.append({"id": "ITEM", "project": {"number": NUMBER, "owner": {"login": OWNER}},
                      "fieldValueByName": None if status is None else {"name": status}})
    prs = [{"number": 41, "state": "MERGED", "headRefOid": OTHER}]
    prs += [{"number": 50 + i, "state": "OPEN", "headRefOid": head} for i, head in enumerate(heads)]
    field = {"id": "FIELD", "name": "Status", "options": [{"id": "o-" + n, "name": n} for n in NAMES]}
    return {"data": {"repository": {"issue": {
        "projectItems": {"nodes": nodes},
        "closedByPullRequestsReferences": {"totalCount": len(prs) if total is None else total, "nodes": prs},
        "comments": {"nodes": [{"body": body} for body in comments]}}},
        "board": {"projectV2": {"id": "PROJECT", "field": field} if board else None}}}


class FakeGh:
    """Answers the four calls set-verdict makes from a scenario of values or exceptions, and records each call."""

    def __init__(self, failure, **scenario):
        self.failure, self.scenario, self.calls = failure, scenario, []

    def __call__(self, *args, parse=True):
        query = next((a[6:] for a in args if a.startswith("query=")), "")
        kind = ("comment" if args[:2] == ("issue", "comment") else "mutation" if "mutation" in query
                else "readback" if "node(id" in query else "read")
        body = None
        if "--body-file" in args:
            body = Path(args[args.index("--body-file") + 1]).read_bytes()
        self.calls.append((kind, args, body))
        answer = self.scenario[kind]
        if isinstance(answer, BaseException):
            raise answer
        return (answer if isinstance(answer, bytes) else json.dumps(answer).encode())


class SetVerdictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            cls.script = runpy.run_path(str(SCRIPT), run_name="set_verdict_under_test")

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / ".process").mkdir()
        self.write_project(project())
        environment = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root), "TMPDIR": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        self.Failure = self.script["Failure"]
        self.ticks = iter(range(10**6))
        import datetime
        clock = patch.dict(self.script["main"].__globals__, {"now": lambda: datetime.datetime(
            2026, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=next(self.ticks))})
        clock.start()
        self.addCleanup(clock.stop)

    def write_project(self, value):
        (self.root / ".process/project.json").write_text(value if isinstance(value, str) else json.dumps(value))

    def comment_file(self, text=b"Findings:\n- one\n"):
        path = self.root / "why.md"
        path.write_bytes(text)
        return str(path)

    def go(self, argv, **scenario):
        """(exit code, stdout, stderr, the FakeGh) of main(argv) with gh scripted."""
        gh = FakeGh(self.Failure, **scenario)
        out, err = io.StringIO(), io.StringIO()
        with patch.object(self.script["set_status"], "gh", gh), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = self.script["main"](argv)
        return code, out.getvalue(), err.getvalue(), gh

    def happy(self, verdict="Ready", **read):
        return dict(read=read_answer(**read), comment=b"https://example.invalid/1\n",
                    mutation={"data": {"updateProjectV2ItemFieldValue": {}}},
                    readback={"data": {"node": {"fieldValueByName": {"name": verdict}}}})

    def test_arguments_are_checked_before_any_gh_call(self):
        head = ["--head", HEAD]
        why = self.comment_file()
        table = (
            (["5", "Ready"], "--head must be 40 hex digits"), (["5", "Ready", "--head", "abc"], "--head must be"),
            (["5", "Ready", "--head"], "--head needs one value"),
            (["5", "Ready", *head, "--head", HEAD], "--head needs one value, given once"),
            (["5", "Ready", *head, "--bogus"], "unknown option --bogus"), (["5", *head], "needs an issue and a verdict"),
            (["x", "Ready", *head], "the issue must be a positive number"), (["0", "Ready", *head], "positive number"),
            (["5", "Nope", *head], "the verdict must be one of Ready, Not Ready, not Nope"),
            (["5", "Ready", *head, "--comment-file", why], "Ready takes no --comment-file"),
            (["5", "Not Ready", *head], "Not Ready needs --comment-file"),
            (["5", "Not Ready", *head, "--comment-file", str(self.root / "missing")], "can't read"),
            (["5", "Ready", *head, "--expected-pr", "0"], "--expected-pr must identify a positive PR number"),
        )
        for argv, message in table:
            with self.subTest(argv):
                code, out, err, gh = self.go(argv)
                self.assertEqual((code, gh.calls), (1, []))
                self.assertIn(message, err)
                self.assertIn('usage: set-verdict <issue> <Ready|"Not Ready">', err)
        for text, message in ((b"  \n", "is blank"), (b"x\n<!-- review-verdict head=", "already holds a review-verdict"),
                              (b"\xff\xfe", "as UTF-8")):
            with self.subTest(text=text):
                code, _, err, _ = self.go(["5", "Not Ready", *head, "--comment-file", self.comment_file(text)])
                self.assertEqual(code, 1)
                self.assertIn(message, err)
        why = self.comment_file()
        parse = self.script["parse"]
        config = self.script["read_config"](str(self.root / ".process/project.json"))
        args, as_json = parse(["7", "Not Ready", "--head", HEAD.upper(), "--comment-file", why, "--json",
                               "--expected-pr", "12"], config)
        self.assertEqual((args.issue, args.verdict, args.head, args.text, args.expected_pr, as_json),
                         (7, "Not Ready", HEAD, b"Findings:\n- one\n", 12, True))
        self.assertEqual(self.script["rerun_command"](args),
                         "set-verdict 7 'Not Ready' --head %s --expected-pr 12 --comment-file %s" % (HEAD, why))

    def test_configuration_turns_the_script_off_or_fails_when_project_data_is_wrong(self):
        for value, key in (({}, "codex.reviewer"), (project(tracker=False), "tracker"),
                           ({**project(), "repository": {}}, "repository.slug")):
            with self.subTest(key):
                self.write_project(value)
                code, out, err, gh = self.go(["5", "Ready"])
                self.assertEqual((code, err, gh.calls), (0, "", []))
                self.assertEqual(out, "set-verdict: off: project.json has no %s, so set-verdict is off\n" % key)
        for value, message in ("{", "can't read project.json"), ("[]", "project.json must be an object"), (
                {**project(), "codex": {"reviewer": ""}}, "codex.reviewer must be a non-empty string"), (
                {**project(), "codex": {"reviewer": "stranger"}}, "stranger"), (
                {**project(), "codex": []}, "codex must be an object"), (
                {**project(), "owners": {**project()["owners"], "idle": ["x"]}, "codex": {"reviewer": "idle"}},
                "no tracker.statuses entry is set by idle"):
            with self.subTest(message):
                self.write_project(value)
                code, out, err, _ = self.go(["5", "Ready"])
                self.assertEqual((code, out), (1, ""))
                self.assertIn(message, err)
        self.write_project(project())
        code, out, err, gh = self.go(["--help"])
        self.assertEqual((code, err, gh.calls), (0, "", []))
        self.assertIn("Usage: set-verdict <issue> <verdict> --head <40 hex>", out)
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": "relative"}):
            code, _, err, _ = self.go(["5", "Ready"])
        self.assertEqual(code, 1)
        self.assertIn("absolute checkout", err)

    def test_an_approving_verdict_posts_the_fixed_comment_sets_the_status_and_reads_it_back(self):
        code, out, err, gh = self.go(["5", "Ready", "--head", HEAD.upper()], **self.happy())
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([kind for kind, _, _ in gh.calls], ["read", "comment", "mutation", "readback"])
        text = gh.calls[1][2].decode().split("\n")
        self.assertEqual(text[0], "Ready at %s." % HEAD)
        self.assertRegex(text[1], MARKER)
        self.assertEqual(gh.calls[1][1][:6], ("issue", "comment", "5", "-R", SLUG, "--body-file"))
        self.assertIn("option=o-Ready", gh.calls[2][1])
        lines = out.splitlines()
        self.assertEqual(lines[:4], ["set-verdict: read: #5 Status Complete, PR #50 head " + HEAD,
                                     "set-verdict: comment: posted", "set-verdict: status: set to Ready",
                                     "set-verdict: read-back: Ready"])
        self.assertEqual(lines[4], "set-verdict: #5 Ready at " + HEAD)
        self.assertTrue(all(line.startswith("set-verdict: ") for line in lines))
        folder = Path(next(line for line in lines if line.startswith("set-verdict: run folder: ")).split(": ", 2)[2])
        self.assertEqual(json.loads((folder / "state.json").read_text())["steps"],
                         ["read", "comment file written", "comment posted", "status written", "read back"])
        self.assertIn("$ gh issue comment 5", (folder / "gh.log").read_text())
        self.assertEqual(self.script["RUN"]["state"], str(folder / "state.json"))

    def test_a_blocking_verdict_posts_the_reviewers_file_and_json_reports_the_detail(self):
        why = self.comment_file(b"Findings:\n- one")
        code, out, err, gh = self.go(["5", "Not Ready", "--head", HEAD, "--comment-file", why, "--json"],
                                     **self.happy("Not Ready"))
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertEqual((report["result"], report["read_back"], report["comment"], report["gh_calls"]),
                         ("done", "Not Ready", "posted", 4))
        self.assertEqual(report["pr"], [{"number": 50, "head": HEAD}])
        body = gh.calls[1][2].decode()
        self.assertTrue(body.startswith("Findings:\n- one\n<!-- review-verdict head=%s verdict=Not Ready at=" % HEAD))

    def test_a_rerun_resumes_from_the_marker_and_an_already_set_status_posts_nothing(self):
        marker = "<!-- review-verdict head=%s verdict=Ready at=2026-01-02T03:04:05Z -->" % HEAD
        quoted = "see `%s` mid-line" % marker
        code, out, _, gh = self.go(["5", "Ready", "--head", HEAD], **self.happy(comments=["x\n" + marker]))
        self.assertEqual(code, 0)
        self.assertEqual([kind for kind, _, _ in gh.calls], ["read", "mutation", "readback"])
        self.assertIn("comment: already posted (marker found)", out)
        code, out, _, gh = self.go(["5", "Ready", "--head", HEAD], **self.happy(comments=[quoted]))
        self.assertEqual([kind for kind, _, _ in gh.calls], ["read", "comment", "mutation", "readback"])
        code, out, _, gh = self.go(["5", "Ready", "--head", HEAD, "--json"],
                                   **self.happy(status="Ready", comments=[marker]))
        self.assertEqual((code, len(gh.calls)), (0, 1))
        self.assertEqual(json.loads(out)["result"], "already set")
        code, out, _, gh = self.go(["5", "Ready", "--head", HEAD], **self.happy(status="Ready", comments=[marker]))
        self.assertIn("#5 Ready at %s: already set" % HEAD, out)
        code, out, _, gh = self.go(["5", "Ready", "--head", HEAD], **self.happy(status="Ready"))
        self.assertEqual(code, 2)
        self.assertIn("refused: #5 has Status Ready, not Complete", out)
        self.assertEqual(len(gh.calls), 1)

    def test_a_wrong_status_pr_or_head_is_refused_with_each_value_named_and_nothing_written(self):
        table = (
            (dict(on_project=False), ["#5 isn't on project 3 of example-owner", "PR #50 head"][:1]),
            (dict(status=None), ["#5 has no Status, not Complete"]),
            (dict(status="Todo"), ["#5 has Status Todo, not Complete"]),
            (dict(heads=()), ["no open PR closes #5"]),
            (dict(heads=(HEAD, HEAD)), ["2 open PRs close #5: #50, #51"]),
            (dict(heads=(OTHER,)), ["PR #50 head is %s, not %s" % (OTHER, HEAD)]),
            (dict(status="Todo", heads=()), ["#5 has Status Todo, not Complete", "no open PR closes #5"]),
        )
        for read, expected in table:
            with self.subTest(read):
                code, out, _, gh = self.go(["5", "Ready", "--head", HEAD, "--json"], **self.happy(**read))
                self.assertEqual((code, len(gh.calls)), (2, 1))
                report = json.loads(out)
                self.assertEqual((report["result"], report["problems"]), ("refused", expected))
        code, out, _, gh = self.go(["5", "Ready", "--head", HEAD, "--expected-pr", "77"], **self.happy())
        self.assertEqual(code, 2)
        self.assertIn("refused: closing PR #50 differs from reviewed PR #77", out)
        self.assertIn("set-verdict: #5 not written: 1 wrong", out)
        code, _, _, gh = self.go(["5", "Ready", "--head", HEAD, "--expected-pr", "50"], **self.happy())
        self.assertEqual(code, 0)

    def test_gh_failures_rate_limits_and_wrong_shapes_name_the_command_that_finishes_the_run(self):
        base = self.happy()
        rerun = "set-verdict 5 Ready --head " + HEAD
        rate = self.script["RateLimited"]("API rate limit exceeded\nmore")
        for label, change, code, text in (
                ("read fails", dict(read=self.Failure("boom\nsecond")), 3, "failed: boom"),
                ("rate limited", dict(comment=rate), 75, "rate limited: API rate limit exceeded"),
                ("graphql errors", dict(mutation={"errors": [{"message": "no"}]}), 3, "failed: gh api graphql returned errors"),
                ("not json", dict(comment=b"ok", mutation=b"<html>"), 3, "failed: gh api graphql returned output"),
                ("wrong shape", dict(read={"data": {}}), 3, "failed: output of the wrong shape: KeyError"),
                ("truncated closing list", dict(read=read_answer(total=5)), 3, "gh returned 2 of 5 closing PRs"),
                ("no board", dict(read=read_answer(board=False)), 3, "wasn't found"),
                ("mismatch", dict(readback={"data": {"node": {"fieldValueByName": {"name": "Todo"}}}}), 3,
                 "status: set to Ready but read back Todo; finish with: " + rerun),
                ("mismatch without a value", dict(readback={"data": {"node": {"fieldValueByName": None}}}), 3,
                 "read back None")):
            with self.subTest(label):
                scenario = {**base, **change}
                exit_code, out, _, gh = self.go(["5", "Ready", "--head", HEAD], **scenario)
                self.assertEqual(exit_code, code, out)
                self.assertIn(text, out)
                if code != 3 or "mismatch" not in label and label != "wrong shape":
                    self.assertIn("rerun: " + rerun, out)
        exit_code, out, _, _ = self.go(["5", "Ready", "--head", HEAD, "--json"], **{**base, "comment": rate})
        self.assertEqual((exit_code, json.loads(out)["result"], json.loads(out)["rerun"]), (75, "rate limited", rerun))
        self.assertTrue(Path(json.loads(out)["state"]).exists())

    def test_output_is_limited_to_forty_short_lines_and_a_missing_option_is_a_failure(self):
        Run, args = self.script["Run"], self.script["Args"](5, "Ready", HEAD, None, None)
        run = Run(args)
        run.lines = ["set-verdict: " + "x" * 400] + ["set-verdict: line %d" % n for n in range(60)]
        run.write_state()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run.finish(0, "done", False), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 40)
        self.assertEqual(len(lines[0]), 300)
        self.assertTrue(lines[0].endswith("..."))
        self.assertRegex(lines[37], r"set-verdict: \d+ more lines not shown")
        self.assertTrue(lines[38].startswith("set-verdict: run folder: "))
        scenario = self.happy()
        scenario["read"]["data"]["board"]["projectV2"]["field"]["options"] = []
        code, out, _, gh = self.go(["5", "Ready", "--head", HEAD], **scenario)
        self.assertEqual((code, len(gh.calls)), (3, 1))
        self.assertIn("failed: the project's Status field has no option Ready (its options: ", out)

    def test_run_gh_logs_every_call_and_labels_the_step_it_finished(self):
        run = self.script["Run"](self.script["Args"](5, "Ready", HEAD, None, None))
        answers = iter([b'{"ok": 1}', b"raw", b"\xff"])
        failing = iter([None, None, self.Failure("down")])

        def fake(*args, parse=True):
            problem = next(failing)
            if problem:
                raise problem
            return next(answers)

        with patch.object(self.script["set_status"], "gh", fake):
            self.assertEqual(run.gh("api", "graphql", "-f", "query=" + self.script["QUERY"]), {"ok": 1})
            self.assertEqual(run.gh("issue", "comment", "5", parse=False), b"raw")
            with self.assertRaises(self.Failure):
                run.gh("api", "graphql", "-f", "query=" + self.script["status_write"].MUTATION)
            fake_answers = iter([b"\xff"])
            failing = iter([None])
            answers = fake_answers
            with self.assertRaises(self.Failure):
                run.gh("api", "graphql", "-f", "query=" + self.script["status_write"].READ_BACK)
        self.assertEqual(run.calls, 4)
        self.assertEqual(run.state["steps"], ["read", "comment posted", "read back"])
        log = Path(run.log).read_bytes().decode("utf-8", "replace")
        self.assertIn("! down", log)
        self.assertEqual(run.label(("api", "graphql", "-f", "query=" + self.script["status_write"].MUTATION)),
                         "status written")

    def test_a_signal_ends_the_run_with_130_after_removing_the_comment_file(self):
        interrupt, install = self.script["interrupt"], self.script["install_interrupt"]
        installed = []
        with patch.object(signal, "signal", lambda number, handler: installed.append((number, handler))):
            install()
            self.assertEqual(installed, [(signal.SIGINT, interrupt), (signal.SIGTERM, interrupt)])
            installed.clear()
            self.script["RUN"]["state"] = str(self.root / "state.json")
            (self.root / "state.json").write_text("{}")
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                interrupt(signal.SIGTERM, None)
            self.assertEqual(caught.exception.code, 130)
            self.assertEqual(err.getvalue(), "set-verdict: interrupted by SIGTERM; state: %s\n" % (self.root / "state.json"))
            self.assertEqual([handler for _, handler in installed], [signal.SIG_IGN, signal.SIG_IGN])
            self.script["RUN"]["state"] = None
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                interrupt(signal.SIGINT, None)
            self.assertEqual(err.getvalue(), "set-verdict: interrupted by SIGINT\n")
        scenario = self.happy("Not Ready")
        scenario["comment"] = SystemExit(130)
        bodies = []
        original = self.script["write_body"]

        def record(path, data):
            bodies.append(path)
            original(path, data)

        with patch.dict(self.script["main"].__globals__, {"write_body": record}):
            with self.assertRaises(SystemExit):
                self.go(["5", "Not Ready", "--head", HEAD, "--comment-file", self.comment_file()], **scenario)
        self.assertEqual(len(bodies), 1)
        self.assertFalse(os.path.exists(bodies[0]))
        self.assertEqual(self.script["marker_start"]("Ready", HEAD), "<!-- review-verdict head=%s verdict=Ready at=" % HEAD)


if __name__ == "__main__":
    unittest.main()
