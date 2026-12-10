import contextlib
import io
import os
from pathlib import Path
import runpy
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import settings


class StateCase(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.plans = self.root / ".plans"
        self.state_file = self.plans / "STATE.md"
        self.log = self.plans / "state-events.log"
        env = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CLAUDE_PROJECT_DIR", "STATE_EVENT_LOG", "STATE_TASKS_DIR", "PROCESS_SCRATCH_DIR",
                     "CLAUDE_CODE_SESSION_ID", "PROCESS_SESSION_ID"):
            os.environ.pop(name, None)
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.state = runpy.run_path(str(scripts / "state.py"))
        self.scripts = scripts

    def run_main(self, *args, stdin=b""):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        err = io.StringIO()
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin))), patch.object(sys, "stdout", out), \
                contextlib.redirect_stderr(err):
            code = self.state["main"](list(args))
        out.flush()
        return code, out.buffer.getvalue().decode("utf-8"), err.getvalue()

    def text(self):
        return self.state_file.read_text(encoding="utf-8")

    def log_lines(self):
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []


class CommandTests(StateCase):
    def test_show_prints_the_file_and_warns_when_an_earlier_session_wrote_session_start(self):
        code, out, err = self.run_main("show")
        self.assertEqual(code, 3)
        self.assertIn("no state file at", err)
        self.assertEqual(self.run_main("set-section", "session", "-", stdin=b"abcdefgh-1 started\n")[0], 0)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "abcdefgh-zzz"
        code, out, _ = self.run_main("show")
        self.assertEqual((code, out), (0, self.text()))
        os.environ["PROCESS_SESSION_ID"] = "otherses-1"
        code, out, _ = self.run_main("show")
        self.assertEqual((code, out), (0, self.state["STALE_SESSION"] + "\n" + self.text()))

    def test_agent_rows_start_stop_and_retire_with_the_overflow_going_to_the_event_log(self):
        self.assertEqual(self.run_main("agent-start", "a1", "reviewer", "task one")[0], 0)
        code, _, err = self.run_main("agent-start", "a1", "reviewer", "again")
        self.assertEqual((code, err), (2, "Refused: a1 is already running; stop it first with agent-stop\n"))
        code, _, err = self.run_main("agent-start", "a2", "reviewer", "t", "10:00")
        self.assertEqual((code, err), (0, "state: time argument ignored\n"))
        self.assertEqual(self.run_main("agent-start", "a3", "x", "t", "a|b")[0], 1)
        for number in range(7):
            self.run_main("agent-start", "r%d" % number, "worker", "t")
            self.assertEqual(self.run_main("agent-stop", "r%d" % number)[0], 0)
        code, _, err = self.run_main("agent-stop", "nobody", "09:00")
        self.assertEqual((code, err), (2, "Refused: nobody isn't a running agent\n"))
        text = self.text()
        self.assertIn("| a1 | reviewer | task one |", text)
        self.assertNotIn("| r0 |", text)
        self.assertIn("| r6 | worker | t |", text)
        self.assertEqual(len([line for line in self.log_lines() if "retired agent row moved" in line]), 2)
        self.assertRegex(self.log_lines()[0], r"^\d\d:\d\d:\d\d \S+ state\.sh: retired agent row moved from STATE\.md: \| r0 \| worker \| t \| ")

    def test_developer_roles_need_a_task_and_a_started_task_sets_status_before_the_row(self):
        code, _, err = self.run_main("agent-start", "d1", "csharp-developer", "t")
        self.assertEqual((code, self.state_file.exists()), (2, False))
        self.assertIn("-developer role; start it with --task <N>", err)
        calls = []
        def fake(command, **kwargs):
            calls.append((command[-2:], kwargs["cwd"]))
            return subprocess.CompletedProcess(command, fake.code)
        errors = {}
        for code_in, expected, row in ((0, 0, True), (2, 2, False), (4, 3, False)):
            fake.code = code_in
            self.state_file.unlink(missing_ok=True)
            with patch.object(subprocess, "run", fake):
                code, _, err = self.run_main("agent-start", "d1", "csharp-developer", "t", "--task", "17")
            self.assertEqual((code, self.state_file.exists()), (expected, row), err)
            errors[expected] = err
        self.assertEqual(calls[0], (["--start-task", "17"], str(self.root)))
        self.assertIn("#17 wasn't started; no Running agents row was added", errors[2])
        self.assertIn("start-task failed for #17 (exit 4)", errors[3])
        self.assertEqual(self.run_main("agent-start", "d1", "r", "t", "--task", "0")[0], 1)
        self.assertEqual(self.run_main("agent-start", "--task", "5", "r")[0], 1)
        self.assertEqual(self.run_main("agent-start", "d1", "r", "t", "--task")[0], 1)
        self.assertEqual(self.run_main("agent-stop", "d1", "--task", "3")[0], 1)

    def test_queue_and_section_commands_edit_tables_and_refuse_bad_values(self):
        args = ("queue-add", "q1", "Decide?", "yes", "go", "boss")
        self.assertEqual(self.run_main(*args)[0], 0)
        self.assertIn("is already queued", self.run_main(*args)[2])
        self.assertEqual(self.run_main("queue-remove", "q1")[0], 0)
        code, _, err = self.run_main("queue-remove", "q1")
        self.assertEqual((code, err), (2, "Refused: q1 isn't queued\n"))
        self.assertEqual(self.run_main("queue-add", "q2", "a\nb", "d", "i", "w")[0], 1)
        self.assertEqual(self.run_main("set-section", "next", "-", stdin=b"\n\nDo it\n\n")[0], 0)
        self.assertIn("## Next step\nDo it\n", self.text())
        code, _, err = self.run_main("set-section", "next", "-", stdin=b"# heading\n")
        self.assertEqual(code, 1)
        self.assertIn("a section body can't hold a heading line", err)
        self.assertIn("can't read", self.run_main("set-section", "next", str(self.root / "missing"))[2])
        self.assertIn("can't read -", self.run_main("set-section", "next", "-", stdin=b"\xff\xfe")[2])
        source = self.root / "body.txt"
        source.write_text("From file\n")
        self.assertEqual(self.run_main("set-section", "pointers", str(source))[0], 0)
        self.assertIn("From file", self.text())
        code, _, err = self.run_main("set-section", "next", "-", stdin=b"x\n" * 80)
        self.assertEqual(code, 2)
        self.assertIn("the cap is 60", err)
        self.assertIn("From file", self.text())

    def test_main_rejects_unknown_commands_and_wrong_argument_counts_with_usage(self):
        for args in ((), ("bogus",), ("show", "x"), ("set-section", "nope", "-"), ("queue-add", "a"), ("stalled", "x"),
                     ("received",), ("report", "a", "0"), ("verdict", "0"), ("verdict", "x")):
            with self.subTest(args=args):
                code, out, err = self.run_main(*args)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith("usage: state.sh show"), err)

    def test_broken_state_files_are_failures_not_overwritten(self):
        self.plans.mkdir()
        for content in ("junk", self.state["TITLE"] + "\n\n## Session start\n"):
            self.state_file.write_text(content)
            code, _, err = self.run_main("queue-add", "q", "d", "d", "i", "w")
            self.assertEqual((code, self.text()), (3, content))
            self.assertIn("doesn't have the fixed title and sections", err)
        self.state_file.write_bytes(b"\xff")
        self.assertEqual(self.run_main("show")[0], 3)
        self.state_file.write_text(self.state["render"]({s: (["not a table"] if s == "queue" else []) for s, _ in self.state["SECTIONS"]}))
        self.assertIn("isn't a table this script wrote", self.run_main("queue-add", "q", "d", "d", "i", "w")[2])


class EventLogTests(StateCase):
    def test_received_and_log_append_stamped_lines_without_touching_state(self):
        self.plans.mkdir()
        code, out, _ = self.run_main("received", "build done")
        self.assertEqual(code, 0)
        stamp = out.strip()
        self.assertEqual(self.log_lines(), ["%s build done (received by %s)" % (stamp, stamp)])
        self.assertEqual(self.run_main("log", "a note")[:2], (0, ""))
        self.assertTrue(self.log_lines()[1].endswith(" a note"))
        self.assertFalse(self.state_file.exists())
        self.assertEqual(self.run_main("log", "a|b")[0], 1)
        os.environ["STATE_EVENT_LOG"] = "sub/other.log"
        code, _, err = self.run_main("log", "x")
        self.assertEqual(code, 3)
        self.assertIn("can't append to the event log", err)
        self.assertIn("STATE.md is unchanged", err)

    def test_stalled_lists_quiet_and_missing_output_files_only(self):
        for agent in ("old", "fresh", "none", "link"):
            self.run_main("agent-start", agent, "worker", "t")
        tasks = self.root / "tasks"
        tasks.mkdir()
        for name, age in (("old", 25 * 60), ("fresh", 60)):
            path = tasks / (name + ".output")
            path.write_text("x")
            os.utime(path, (time.time() - age, time.time() - age))
        (tasks / "link.output").symlink_to(tasks / "old.output")
        self.assertEqual(self.run_main("stalled")[0], 2)
        os.environ["STATE_TASKS_DIR"] = "tasks"
        code, out, _ = self.run_main("stalled")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["old worker t 25m", "none worker t no output file", "link worker t 25m"])
        (tasks / "old.output").unlink()
        (tasks / "link.output").unlink()
        (tasks / "link.output").symlink_to(tasks / "old.output")
        out = self.run_main("stalled")[1]
        self.assertIn("link worker t no output file", out)
        os.environ["STATE_TASKS_DIR"] = "tasks/old.output/x"
        code, _, err = self.run_main("stalled")
        self.assertEqual(code, 0, err)
        with patch.object(os, "stat", side_effect=PermissionError("denied")):
            code, _, err = self.run_main("stalled")
        self.assertEqual(code, 3)
        self.assertIn("can't read the output file", err)

    def test_age_and_now_format_whole_units(self):
        age = self.state["age"]
        self.assertEqual([age(s) for s in (30, 300, 3600 * 2 + 300, 86400 + 3600 * 3)],
                         ["under a minute", "5 min", "2 h 5 min", "1 d 3 h"])
        self.assertRegex(self.state["now"](), r"^\d\d:\d\d:\d\d \S+$")


class ReportTests(StateCase):
    def setUp(self):
        super().setUp()
        self.run_main("agent-start", "agent-1", "worker", "t")

    def test_report_saves_the_bytes_privately_and_points_to_them_once_per_agent(self):
        code, out, err = self.run_main("report", "agent-1", "3", stdin=b"first report\n")
        self.assertEqual(code, 0, err)
        path, digest = out.splitlines()
        self.assertRegex(Path(path).name, r"^agent-1-turn3-\d{8}T\d{6}Z-[0-9a-f]{8}\.md$")
        self.assertEqual((Path(path).read_bytes(), stat.S_IMODE(Path(path).stat().st_mode)), (b"first report\n", 0o600))
        self.assertEqual(stat.S_IMODE(Path(path).parent.stat().st_mode), 0o700)
        self.assertEqual(digest[:7], "sha256 ")
        self.assertIn("- Report of agent-1: %s (%s)" % (path, digest), self.text())
        self.assertTrue(self.log_lines()[-1].endswith("report agent-1 turn 3 %s %s" % (path, digest)))
        code, out2, _ = self.run_main("report", "agent-1", "4", stdin=b"second\n")
        self.assertEqual(self.text().count("- Report of agent-1:"), 1)
        self.assertIn(out2.splitlines()[0], self.text())
        self.assertNotIn(path, self.text())

    def test_report_refuses_unknown_agents_bad_scratch_and_a_failed_log_leaves_state_unchanged(self):
        before = self.text()
        code, _, err = self.run_main("report", "ghost", "1", stdin=b"x")
        self.assertEqual((code, err), (2, "Refused: report refused: ghost is not in the registry\n"))
        self.assertEqual(self.run_main("report", "a|b", "1", stdin=b"x")[0], 1)
        os.environ["PROCESS_SCRATCH_DIR"] = str(self.root / "no-such")
        code, _, err = self.run_main("report", "agent-1", "1", stdin=b"x")
        self.assertEqual(code, 2)
        self.assertIn("isn't an existing folder", err)
        scratch = self.root / "scratch"
        scratch.mkdir()
        os.environ["PROCESS_SCRATCH_DIR"] = str(scratch)
        os.environ["STATE_EVENT_LOG"] = "missing-folder/e.log"
        code, _, err = self.run_main("report", "agent-1", "1", stdin=b"x")
        self.assertEqual(code, 3)
        self.assertEqual((self.text(), list((scratch / "reports").iterdir())), (before, []))
        del os.environ["STATE_EVENT_LOG"]
        self.assertEqual(self.run_main("report", "agent-1", "1", stdin=b"x")[0], 0)
        self.assertEqual(len(list((scratch / "reports").iterdir())), 1)

    def test_verdict_replaces_its_pointer_and_keeps_reports_and_evicted_lines_apart(self):
        self.run_main("set-section", "pointers", "-", stdin=b"- Report of gone: /x (sha256 0)\n- other\n")
        code, out, err = self.run_main("verdict", "12", stdin=b"v1")
        self.assertEqual(code, 0, err)
        self.assertRegex(Path(out.splitlines()[0]).name, r"^verdict-12-")
        self.run_main("verdict", "12", stdin=b"v2")
        text = self.text()
        self.assertEqual(text.count("- Verdict comment of #12:"), 1)
        self.assertIn("- Report of gone:", text, "verdict leaves report lines alone")
        self.run_main("report", "agent-1", "1", stdin=b"r")
        text = self.text()
        self.assertNotIn("- Report of gone:", text)
        self.assertIn("- other", text)
        self.assertIn("- Verdict comment of #12:", text)

    def test_stdin_and_stdout_problems_are_reported_not_swallowed(self):
        with patch.object(sys, "stdin", None):
            self.assertIn("stdin is closed", self._main_without_stdin("report", "agent-1", "1"))
        class Broken:
            @property
            def buffer(self):
                raise OSError("boom")
        with patch.object(sys, "stdin", Broken()), self.assertRaises(self.state["UsageError"]):
            self.state["read_report"]()
        class Failing:
            def read(self):
                raise OSError("EIO")
        stdin = type("S", (), {"buffer": Failing()})()
        with patch.object(sys, "stdin", stdin), self.assertRaises(self.state["UsageError"]):
            self.state["read_report"]()
        with patch.object(sys, "stdout", None), self.assertRaises(self.state["Failure"]):
            self.state["write_stdout"]("x")
        devnull = open(os.devnull, "wb")
        closed = type("O", (), {"buffer": type("B", (), {"write": lambda s, b: (_ for _ in ()).throw(OSError("full")),
                                                          "flush": lambda s: None})(),
                                "fileno": lambda s: devnull.fileno()})()
        with patch.object(sys, "stdout", closed), patch.object(os, "dup2") as dup, \
                self.assertRaisesRegex(self.state["Failure"], "can't write to stdout: full"):
            self.state["write_stdout"]("x")
        dup.assert_called_once()
        devnull.close()

    def _main_without_stdin(self, *args):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.state["main"](list(args))
        return err.getvalue()

    def test_create_report_retries_taken_names_and_cleans_up_failures(self):
        create = self.state["create_report"]
        folder = self.root / "reports"
        names = iter(["aa", "aa", "bb"])
        with patch.object(self.state["secrets"], "token_hex", lambda n: next(names)), \
                patch.object(self.state["time"], "strftime", lambda f, t=None: "T"):
            first = create(str(folder), "stem", b"1")
            with self.assertRaisesRegex(self.state["Failure"], "5 names in a row already exist"):
                names = iter(["aa"] * 10)
                with patch.object(self.state["secrets"], "token_hex", lambda n: next(names)):
                    create(str(folder), "stem", b"2")
        self.assertEqual(Path(first).name, "stem-T-aa.md")
        with patch.object(os, "fchmod", side_effect=OSError("no chmod")), \
                self.assertRaisesRegex(self.state["Failure"], "can't save the report"):
            create(str(folder), "other", b"3")
        self.assertEqual([p.name for p in folder.iterdir()], ["stem-T-aa.md"])
        with patch.object(os, "fstat", return_value=os.stat_result((0o100644,) + (0,) * 9)), \
                self.assertRaisesRegex(self.state["Failure"], "mode isn't 0600"):
            create(str(folder), "mode", b"4")
        with self.assertRaisesRegex(self.state["Failure"], "can't save the report"):
            create(str(first), "x", b"")


class StackTests(StateCase):
    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.email=t@e", "-c", "user.name=t", *args], cwd=cwd or self.root,
                              check=True, capture_output=True, text=True).stdout

    def fake_gh(self, body):
        folder = self.root / "bin"
        folder.mkdir(exist_ok=True)
        gh = folder / "gh"
        gh.write_text("#!/bin/sh\n" + body)
        gh.chmod(0o755)
        return folder

    def test_stack_refresh_falls_back_to_git_head_and_names_detached_heads_and_failures(self):
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"}):
            code, _, err = self.run_main("stack-refresh")
            self.assertEqual(code, 3)
            self.assertIn("gh stack view failed and git can't read HEAD in %s" % self.root, err)
            self.git("init", "-q", "-b", "main")
            self.git("commit", "-q", "--allow-empty", "-m", "one")
            with patch.dict(os.environ, {"PATH": str(self.root / "nogh") + ":/usr/bin:/bin:/opt/homebrew/bin"}):
                code, _, err = self.run_main("stack-refresh")
            self.assertEqual(code, 0, err)
            head = self.git("rev-parse", "--short=7", "HEAD").strip()
            self.assertIn("| main | %s | - |" % head, self.text())
            self.git("checkout", "-q", "--detach")
            self.run_main("stack-refresh", str(self.root))
            self.assertIn("| (detached) | %s | - |" % head, self.text())

    def test_stack_refresh_lists_open_branches_top_first_with_pr_numbers_and_trimmed_depth(self):
        import json
        branches = [{"name": "merged", "isMerged": True, "head": "f" * 40}]
        branches += [{"name": "b%d" % n, "isMerged": False, "head": "%07d" % n + "a" * 33, "pr": {"number": 100 + n} if n % 2 else None}
                     for n in range(1, 9)]
        branches.append({"name": "nohead", "isMerged": False})
        self.git("init", "-q", "-b", "nohead")
        self.git("commit", "-q", "--allow-empty", "-m", "one")
        folder = self.fake_gh("echo '%s'\n" % json.dumps({"branches": branches}))
        with patch.dict(os.environ, {"PATH": "%s:%s" % (folder, os.environ["PATH"])}):
            code, _, err = self.run_main("stack-refresh")
        self.assertEqual(code, 0, err)
        rows = [line for line in self.text().splitlines() if line.startswith("| ") and "Branch" not in line]
        self.assertEqual(len(rows), 7)
        self.assertTrue(rows[0].startswith("| nohead | "))
        self.assertEqual(rows[1], "| b8 | 0000008 | - |")
        self.assertEqual(rows[2], "| b7 | 0000007 | #107 |")
        self.assertEqual(rows[5], "| (3 more) | - | - |")
        self.assertEqual(rows[6], "| b1 | 0000001 | #101 |")
        self.assertEqual(self.state["trim_stack"]([[str(i)] for i in range(7)]), [[str(i)] for i in range(7)])

    def test_stack_rows_rejects_unexpected_gh_output_and_unknown_heads_are_dashes(self):
        for body in ("echo 'not json'", "echo '{\"branches\":[{\"name\":\"a\"}]}'", "echo '[1]'",
                     "echo '{\"branches\":[{\"name\":\"a|b\",\"isMerged\":false,\"head\":\"abcdefg1\"}]}'"):
            folder = self.fake_gh(body + "\n")
            with patch.dict(self.state["run"].__globals__["os"].environ, {"PATH": "%s:%s" % (folder, os.environ["PATH"])}):
                with self.assertRaisesRegex(self.state["Failure"], "unexpected output"):
                    self.state["stack_rows"](None)
        folder = self.fake_gh("exit 1\n")
        with patch.dict(os.environ, {"PATH": "%s:%s" % (folder, os.environ["PATH"])}):
            self.assertIsNone(self.state["stack_rows"](None))
        self.git("init", "-q")
        self.assertEqual(self.state["branch_sha"]({"name": "nothing"}, str(self.root)), "-")
        self.assertEqual(self.state["branch_sha"]({"name": "n", "head": "1234567890"}, None), "1234567")

    def test_stack_refresh_refuses_trees_git_and_gh_cannot_use(self):
        self.git("init", "-q")
        (self.root / "file").write_text("x")
        link = self.root / "dangling"
        link.symlink_to(self.root / "gone")
        locked = self.root / "locked"
        locked.mkdir()
        locked.chmod(0o600)
        self.addCleanup(locked.chmod, 0o700)
        plain = self.root.parent / (self.root.name + "-plain")
        plain.mkdir()
        self.addCleanup(plain.rmdir)
        cases = {self.root / "nope": "doesn't exist", link: "is a broken link", self.root / "file": "isn't a folder",
                 plain: "isn't a git worktree", self.root / "\u2028x": "doesn't exist"}
        if os.geteuid() != 0:
            cases[locked] = "can't be opened"
        for tree, reason in cases.items():
            with self.subTest(tree=str(tree)):
                code, _, err = self.run_main("stack-refresh", str(tree))
                self.assertEqual(code, 2)
                self.assertIn(reason, err)
        self.assertIn(repr(str(self.root / "\u2028x")), self.run_main("stack-refresh", str(self.root / "\u2028x"))[2])


class RunTests(StateCase):
    def test_run_reports_exit_code_and_output_and_treats_missing_programs_as_127(self):
        run = self.state["run"]
        self.assertEqual(run("sh", "-c", "echo hi; exit 3"), (3, "hi\n"))
        self.assertEqual(run("no-such-program-xyz"), (127, ""))
        self.assertEqual(run("pwd", cwd=str(self.root)), (0, str(self.root) + "\n"))
        with self.assertRaisesRegex(self.state["Failure"], "printed output that can't be decoded"):
            run("printf", "\\377")
        self.assertEqual(run("sh", "-c", "echo $0", timeout=5, cwd=str(self.root))[0], 0)

    def test_bounded_run_kills_the_whole_group_on_timeout_and_reports_missing_programs(self):
        bounded = self.state["bounded_run"]
        self.assertEqual(bounded(["no-such-program-xyz"], 5), (127, ""))
        self.assertEqual(bounded(["sh", "-c", "echo ok; exit 2"], 5), (2, "ok\n"))
        marker = self.root / "child.pid"
        started = time.monotonic()
        with self.assertRaisesRegex(self.state["Failure"], "timed out after 0.3 seconds"):
            bounded(["sh", "-c", "sleep 30 & echo $! > %s; wait" % marker], 0.3)
        self.assertLess(time.monotonic() - started, 10)
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
        with self.assertRaisesRegex(self.state["Failure"], "can't be decoded"):
            bounded(["printf", "\\377"], 5)

    def test_bounded_run_kills_the_group_when_the_wait_is_interrupted_and_tolerates_a_refused_kill(self):
        bounded = self.state["bounded_run"]
        with patch.object(subprocess.Popen, "communicate", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            bounded(["sleep", "30"], 5)
        real_killpg = os.killpg
        def refuse(pid, sig):
            real_killpg(pid, sig)
            raise PermissionError("reaped")
        with patch.object(os, "killpg", refuse), self.assertRaisesRegex(self.state["Failure"], "timed out"):
            bounded(["sleep", "30"], 0.2)


class LockedWriteTests(StateCase):
    def test_a_failed_write_leaves_state_unchanged_and_a_bad_lock_location_is_a_failure(self):
        self.run_main("queue-add", "q1", "d", "d", "i", "w")
        before = self.text()
        with patch.object(os, "replace", side_effect=OSError("disk full")):
            code, _, err = self.run_main("queue-add", "q2", "d", "d", "i", "w")
        self.assertEqual((code, self.text()), (3, before))
        self.assertIn("can't write", err)
        self.assertEqual([p.name for p in self.plans.iterdir() if p.name.startswith(".STATE")], [])
        (self.root / ".plans").rename(self.root / "moved")
        (self.root / ".plans").write_text("a file, not a folder")
        code, _, err = self.run_main("queue-add", "q3", "d", "d", "i", "w")
        self.assertEqual(code, 3)
        self.assertIn("STATE.md is unchanged", err)

    def test_project_dir_prefers_the_explicit_root_over_the_claude_project_dir(self):
        project_dir = self.state["project_dir"]
        os.environ["CLAUDE_PROJECT_DIR"] = "/claude/project"
        self.assertEqual(project_dir(), str(self.root))
        del os.environ["PROCESS_PROJECT_ROOT"]
        self.assertEqual(project_dir(), "/claude/project")
        os.environ["STATE_EVENT_LOG"] = "logs/e.log"
        self.assertEqual(self.state["event_log_path"](), "/claude/project/logs/e.log")
        self.assertEqual(self.state["state_path"](), "/claude/project/.plans/STATE.md")


if __name__ == "__main__":
    unittest.main()
