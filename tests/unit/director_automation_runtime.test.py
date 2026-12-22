"""Exercise director-automation's file, schedule, launch, archive and scheduler paths against temp profiles."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/director-automation"
REGISTER_SOURCE = PROGRAM.parents[2] / ".process"


def load(home):
    with patch.dict(os.environ, {"HERDR_APP_HOME": str(home)}):
        loader = importlib.machinery.SourceFileLoader("director_automation_under_test", str(PROGRAM))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
    return module


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                            GIT_COMMITTER_EMAIL="t@e"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.m = load(self.root / "app")


class StorageAndLockTests(Base):
    def test_json_is_replaced_atomically_and_unreadable_files_fall_back(self):
        path = self.root / "deep/er/x.json"
        self.m.write_json(str(path), {"a": 1})
        self.assertEqual(json.loads(path.read_text()), {"a": 1})
        self.assertEqual(os.listdir(path.parent), ["x.json"])
        path.write_text("{broken")
        self.assertEqual(self.m.read_json(str(path), "fallback"), "fallback")
        self.assertEqual(self.m.read_json(str(self.root / "none"), 7), 7)

    def test_lock_is_exclusive_and_a_dead_holders_stale_lock_is_taken_over(self):
        m = self.m
        with m.Lock():
            self.assertTrue(os.path.exists(m.Lock().path))
            with patch.object(m.time, "sleep"), self.assertRaisesRegex(SystemExit, "holds the lock"):
                m.Lock().__enter__()
        self.assertFalse(os.path.exists(m.Lock().path))
        os.makedirs(m.AUTO, exist_ok=True)
        Path(m.Lock().path).write_text("")
        os.utime(m.Lock().path, (1, 1))
        with m.Lock():
            self.assertTrue(os.path.exists(m.Lock().path))
        # exit tolerates a lock that was removed meanwhile
        lock = m.Lock()
        lock.__exit__(None, None, None)

    def test_commands_report_missing_tools_and_timeouts_instead_of_raising(self):
        m = self.m
        self.assertEqual(m.sh(["/nonexistent-binary-x"])[0], 127)
        code, out, _ = m.sh(["/bin/sh", "-c", "echo hi; exit 3"])
        self.assertEqual((code, out.strip()), (3, "hi"))
        self.assertEqual(m.sh(["/bin/sleep", "5"], timeout=0.05)[0], 127)
        bindir = self.root / "bin"
        bindir.mkdir()
        fake = bindir / "hc"
        fake.write_text('#!/bin/sh\necho "args:$*"\n')
        fake.chmod(0o700)
        with patch.dict(os.environ, {"PATH": str(bindir)}):
            self.assertEqual(m.hc("a", "b")[1].strip(), "args:a b")
        with patch.object(m, "which", return_value=None):
            self.assertEqual(m.hc("a")[0], 127)
        self.assertEqual(m.expand(""), "")
        self.assertEqual(m.expand("~/x"), os.path.expanduser("~/x"))


class CronTests(Base):
    def test_cron_fields_accept_lists_ranges_steps_and_refuse_bad_input(self):
        m = self.m
        self.assertEqual(m.cron_field("1,5-7,*/30", 0, 59), {1, 5, 6, 7, 0, 30})
        self.assertEqual(m.cron_field("10/20", 0, 59), {10, 30, 50})
        for bad, lo, hi in (("x", 0, 59), ("60", 0, 59), ("5-2", 0, 59), ("*/0", 0, 59)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.cron_field(bad, lo, hi)
        with self.assertRaisesRegex(ValueError, "5 fields"):
            m.cron_parse("* * *")
        self.assertEqual(m.cron_parse("0 0 * * 7")[4], {0})

    def test_day_of_month_and_weekday_combine_as_or_only_when_both_are_restricted(self):
        from datetime import datetime
        m = self.m
        sunday_first = datetime(2027, 8, 1, 3, 4)  # a Sunday, day 1
        self.assertTrue(m.cron_match(m.cron_parse("4 3 15 * 0"), sunday_first))   # weekday matches
        self.assertTrue(m.cron_match(m.cron_parse("4 3 1 * 3"), sunday_first))    # day matches
        self.assertFalse(m.cron_match(m.cron_parse("4 3 2 * 3"), sunday_first))
        self.assertFalse(m.cron_match(m.cron_parse("5 3 * * *"), sunday_first))
        self.assertTrue(m.cron_match(m.cron_parse("4 3 * 8 *"), sunday_first))

    def test_due_covers_once_cron_times_and_invalid_schedules(self):
        m = self.m
        now = 1_800_000_000_000
        with patch.object(m, "now_ms", return_value=now):
            self.assertFalse(m.due({"id": "a"}, {}))
            self.assertFalse(m.due({"id": "a", "schedule": {"cron": "bad"}}, {}))
            self.assertFalse(m.due({"id": "a", "schedule": {"cron": None}}, {}))
            once = {"id": "a", "schedule": {"once": now - 1000}}
            self.assertTrue(m.due(once, {}))
            self.assertFalse(m.due(once, {"once": {"a": now - 1000}}))
            self.assertFalse(m.due({"id": "a", "schedule": {"once": now - 90_000_000}}, {}))
            every = {"id": "a", "schedule": {"cron": "* * * * *"}}
            self.assertTrue(m.due(every, {"checked": {"a": now - 120_000}}))
            self.assertFalse(m.due(every, {"checked": {"a": now}}))
            never = {"id": "a", "schedule": {"cron": "* * * * *", "times": ["99:99"]}}
            self.assertFalse(m.due(never, {"checked": {"a": now - 600_000}}))


class LaunchAndArchiveTests(Base):
    def make_repo(self):
        clone = self.root / "clone"
        clone.mkdir()
        git("init", "-q", cwd=clone)
        (clone / "f").write_text("1")
        git("add", "f", cwd=clone)
        git("commit", "-qm", "c", cwd=clone)
        self.m.write_json(os.path.join(self.m.DIR, "config.json"), {
            "repos": [{"repo": "o/r", "identity": "who", "machines": {"": {"clone": str(clone)}}}],
            "identities": [{"key": "who", "configDir": str(self.root / "cfg")}]})
        return clone

    def test_command_builds_each_agent_form_and_the_script_form(self):
        m = self.m
        with patch.object(m, "login_shell", return_value="/bin/sh"):
            self.assertEqual(m.command({"kind": "script", "script": "x"}, None, None, None), ["/bin/sh", "-lc", "x"])
            self.assertEqual(m.command({"kind": "script"}, None, None, None)[-1], "true")
            codex = m.command({"agent": "codex", "prompt": "p"}, "s", None, None)
            self.assertEqual(codex[4:], ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "p"])
            copilot = m.command({"agent": "copilot", "prompt": "p", "bypass": False}, "s", None, None)
            self.assertEqual(copilot[4:], ["copilot", "-p", "p"])
            claude = m.command({"prompt": "p"}, "sid", "/cfg", "k")
            self.assertEqual(claude[4:9], ["env", "CLAUDE_CONFIG_DIR=/cfg", "DIRECTOR_IDENTITY=k", "claude", "-p"])
            self.assertIn("--session-id", claude)
            with patch.object(m, "WINDOWS", True):
                self.assertEqual(m.command({"kind": "script", "script": "x"}, None, None, None), ["bash", "-c", "x"])
                self.assertEqual(m.command({"agent": "codex"}, None, None, None)[0], "codex")

    def test_slug_shell_and_model_validation(self):
        m = self.m
        self.assertEqual(m.slug("Nightly Build!!"), "nightly-build")
        self.assertEqual(m.slug(None), "run")
        with patch.dict(os.environ, {"SHELL": "/bin/sh"}), patch("pwd.getpwuid", side_effect=KeyError):
            self.assertEqual(m.login_shell(), "/bin/sh")
        with patch("pwd.getpwuid", return_value=Mock(pw_shell="/usr/bin/evil")):
            self.assertEqual(m.login_shell(), "/bin/sh")
        with patch.object(m, "WINDOWS", True):
            self.assertIsNone(m.login_shell())
        for bad in ({"model": "-x"}, {"reasoning": "ULTRA-1"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.model_args("claude", bad)
        self.assertEqual(m.model_args("claude", {}), [])

    def test_start_launches_in_a_fresh_worktree_and_records_failures_and_skips(self):
        m = self.m
        clone = self.make_repo()
        auto = {"id": "a1", "name": "Nightly", "repo": "o/r", "prompt": "go"}
        window = {"terminal": "t1", "sinceMs": 1}
        calls = []
        stamps = iter(f"20270101t0000{n:02d}" for n in range(50))
        clock = patch.object(m, "datetime", Mock(now=lambda: Mock(strftime=lambda _f: next(stamps))))
        clock.start()
        self.addCleanup(clock.stop)

        def hc(*args, timeout=60):
            calls.append(args)
            return 0, json.dumps({"address": "t9"}), ""
        with patch.object(m, "hc", hc), patch.object(m, "director_window", return_value=window), \
                patch.object(m, "login_shell", return_value="/bin/sh"):
            run = m.start(auto, window, manual=True)
            self.assertEqual((run["state"], run["address"], run["manual"]), ("live", "t9", True))
            self.assertTrue(os.path.isdir(run["worktree"]))
            self.assertIn("CLAUDE_CONFIG_DIR=" + str(self.root / "cfg"), calls[0])
            self.assertEqual(calls[0][calls[0].index("--parent") + 1], "t1")
            # a live previous run turns the next request into one counted skip record
            with patch.object(m, "read_run_terminal", return_value=None):
                self.assertIsNone(m.start(auto, window))
                self.assertIsNone(m.start(auto, window))
            saved = m.load_runs("a1")
            self.assertEqual((saved[0]["state"], saved[0]["count"]), ("skipped", 2))
        with patch.object(m, "hc", return_value=(1, "", "boom")), patch.object(m, "director_window", return_value=window):
            failed = m.start(dict(auto, id="a3"), window)
            self.assertEqual((failed["state"], failed["error"]), ("failed", "hc run failed: boom"))
        with patch.object(m, "director_window", return_value=None):
            self.assertIn("stopped before launch", m.start(dict(auto, id="a4"), window)["error"])
        unknown = m.start(dict(auto, id="a5", repo="x/y"), window)
        self.assertIn("isn't set up", unknown["error"])
        self.assertTrue(clone.exists())

    def test_start_reports_unresolvable_base_and_worktree_failures(self):
        m = self.m
        self.make_repo()
        window = {"terminal": "t1", "sinceMs": 1}
        real = m.sh

        def failing(args, cwd=None, timeout=120):
            if "rev-parse" in args and "HEAD" in args and "--abbrev-ref" not in args:
                return 1, "", "bad ref"
            return real(args, cwd, timeout)
        with patch.object(m, "sh", failing):
            self.assertIn("can't find HEAD", m.start({"id": "b1", "repo": "o/r", "kind": "script"}, window)["error"])

        def no_worktree(args, cwd=None, timeout=120):
            return (1, "", "locked") if "worktree" in args else real(args, cwd, timeout)
        with patch.object(m, "sh", no_worktree):
            self.assertIn("worktree add failed: locked", m.start({"id": "b2", "repo": "o/r", "kind": "script"}, window)["error"])

    def test_worktree_and_codex_session_discovery(self):
        m = self.m
        clone = self.make_repo()
        self.assertFalse(m.worktree_changed({}))
        self.assertTrue(m.worktree_changed({"worktree": str(clone), "base": "HEAD"}) is False)
        (clone / "new").write_text("x")
        self.assertTrue(m.worktree_changed({"worktree": str(clone), "base": "HEAD"}))
        home = self.root / "home"
        sessions = home / ".codex/sessions/2027"
        sessions.mkdir(parents=True)
        (sessions / "a.jsonl").write_text(json.dumps({"payload": {"cwd": "/w", "id": "sess-1"}}) + "\n")
        (sessions / "bad.jsonl").write_text("not json\n")
        (sessions / "skip.txt").write_text("")
        (sessions / "old.jsonl").write_text(json.dumps({"payload": {"cwd": "/w", "id": "old"}}) + "\n")
        os.utime(sessions / "old.jsonl", (1, 1))
        with patch.dict(os.environ, {"HOME": str(home)}):
            self.assertEqual(m.codex_session("/w", int(time.time() * 1000) - 1000), "sess-1")
            self.assertIsNone(m.codex_session("/other", 0))

    def test_terminal_lookup_distinguishes_absent_live_and_unreadable(self):
        m = self.m
        absent = {"error": {"kind": "not_found", "message": 'no terminal "t1"'}}
        cases = [
            ((3, "", json.dumps(absent)), {"state": "absent"}),
            ((3, "", json.dumps({"error": {"kind": "other"}})), None),
            ((0, json.dumps({"address": "t1", "state": "live"}), ""), {"address": "t1", "state": "live"}),
            ((0, json.dumps({"address": "t2", "state": "live"}), ""), None),
            ((0, "[]", ""), None),
            ((0, "garbage", ""), None),
        ]
        for result, expected in cases:
            with self.subTest(result=result), patch.object(m, "hc", return_value=result):
                self.assertEqual(m.read_run_terminal("t1"), expected)

    def test_archive_removes_finished_runs_and_stops_live_runs_of_a_stopped_director(self):
        m = self.m
        clone = self.make_repo()
        git("worktree", "add", "-q", "-b", "br", str(self.root / "wt"), cwd=clone)
        labels = {"director.automation": "a1", "director.run": "r1"}
        finished = {"id": "r1", "state": "live", "address": "t1", "worktree": str(self.root / "wt"), "clone": str(clone),
                    "base": "HEAD", "agent": None, "started": 1, "repo": "o/r"}
        info = {"address": "t1", "state": "finished", "exit_code": 0, "labels": labels}
        hc = Mock(return_value=(0, "line\n", ""))
        with patch.object(m, "read_run_terminal", return_value=info), patch.object(m, "hc", hc):
            self.assertTrue(m.archive_one("a1", [finished]))
        self.assertEqual((finished["state"], finished["kept"]), ("done", False))
        self.assertFalse((self.root / "wt").exists())
        live = dict(finished, id="r1", state="live", started=5)
        with patch.object(m, "read_run_terminal", return_value=dict(info, state="live")), patch.object(m, "hc", hc):
            self.assertFalse(m.archive_one("a1", [live], windows={"o/r": {"sinceMs": 9}}))
        hc.assert_any_call("kill", "t1")
        # codex runs record the session found for the worktree
        codex = dict(finished, id="r1", state="live", agent="codex", worktree="/nowhere")
        with patch.object(m, "read_run_terminal", return_value=info), patch.object(m, "hc", hc), \
                patch.object(m, "codex_session", return_value="cs") as found:
            m.archive_one("a1", [codex])
        self.assertEqual((codex["session"], found.call_count), ("cs", 1))

    def test_prune_keeps_the_newest_runs_and_drops_branches_of_unkept_old_ones(self):
        m = self.m
        runs = [{"id": str(i), "state": "done", "branch": f"b{i}", "clone": "/c"} for i in range(m.KEEP + 2)]
        runs[-1]["kept"] = True
        with patch.object(m, "sh") as shell:
            kept = m.prune(runs)
        self.assertEqual(len(kept), m.KEEP)
        shell.assert_called_once_with(["git", "-C", "/c", "branch", "-D", f"b{m.KEEP}"])

    def test_archive_all_saves_only_runs_that_changed(self):
        m = self.m
        m.archive_all()
        m.save_runs("one", [{"id": "x"}])
        m.save_runs("two", [{"id": "y"}])
        (Path(m.RUNS) / "note.txt").write_text("")
        with patch.object(m, "archive_one", side_effect=lambda aid, runs, w=None: aid == "one") as archive:
            m.archive_all({"w": 1})
        self.assertEqual(sorted(c.args[0] for c in archive.call_args_list), ["one", "two"])
        self.assertTrue(all(c.args[2] == {"w": 1} for c in archive.call_args_list))
        self.assertEqual(m.load_runs("one"), [{"id": "x"}])


class SchedulerTests(Base):
    def test_tick_starts_due_automations_and_records_state_and_stopped_directors(self):
        m = self.m
        now = 1_800_000_000_000
        items = [
            {"id": "due", "repo": "o/r", "active": True, "schedule": {"once": now - 1000}},
            {"id": "off", "repo": "o/r", "active": False},
            {"id": "down", "repo": "o/d", "active": True},
            {"id": "broken", "repo": "o/b", "active": True},
            {"id": "nothing", "active": True, "repo": "o/r", "schedule": {}},
        ]
        m.write_json(os.path.join(m.DIR, "automations.json"), {"items": items})

        def window(repo):
            if repo == "o/b":
                raise RuntimeError("status gone")
            return {"terminal": "t1", "sinceMs": 5} if repo == "o/r" else None
        err = io.StringIO()
        with patch.object(m, "director_window", side_effect=window), patch.object(m, "now_ms", return_value=now), \
                patch.object(m, "start") as start, patch.object(m, "name_issue_tabs"), contextlib.redirect_stderr(err):
            self.assertEqual(m.tick(), 1)
        self.assertEqual([c.args[0]["id"] for c in start.call_args_list], ["due"])
        state = m.read_json(os.path.join(m.AUTO, "state.json"), {})
        self.assertEqual(state["once"], {"due": now - 1000})
        self.assertEqual(set(state["checked"]), {"due", "down", "broken", "nothing"})
        self.assertIn("o/b status gone", err.getvalue())

    def test_tick_records_a_scheduler_failure_once_for_managed_jobs(self):
        m = self.m
        repo, job = "o/r", "progress"
        aid = m.process_job_id(repo, job)
        m.write_json(os.path.join(m.DIR, "automations.json"),
                     {"items": [{"id": aid, "repo": repo, "processJob": job, "active": True}]})
        window = {"terminal": "t1", "sinceMs": 5}
        with patch.object(m, "director_window", return_value=window), patch.object(m, "name_issue_tabs"), \
                patch.object(m, "process_tick", side_effect=RuntimeError("down")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(m.tick(), 1)
            self.assertEqual(m.tick(), 1)
        runs = m.load_runs(aid)
        self.assertEqual([r["schedulerError"] for r in runs], ["down"])

    def managed(self, job="train-build"):
        m = self.m
        repo = "o/r"
        auto = {"id": m.process_job_id(repo, job), "repo": repo, "processJob": job, "active": True, "script": "exit 3"}
        m.write_json(os.path.join(m.DIR, "automations.json"), {"items": [auto]})
        return auto, f"{repo}/{job}/2026-12-07T19:17:42+00:00"

    def run_now_with(self, auto, rows):
        m = self.m
        out = io.StringIO()
        with patch.object(m, "director_window", return_value={"terminal": "t1", "sinceMs": 5}), \
                patch.object(m, "process_now", return_value=rows), patch.object(m, "start") as start, \
                patch.object(m, "sh", side_effect=AssertionError("ran a script")), contextlib.redirect_stdout(out):
            m.run_now(auto["id"])
        start.assert_not_called()
        return json.loads(out.getvalue())

    def test_run_now_of_a_managed_job_records_a_running_run_that_the_slot_then_completes(self):
        m = self.m
        auto, slot = self.managed()
        row = dict(job="train-build", slot=slot, state="reserved", manual=True, started=True,
                   summary="started: the job is running")
        answer = self.run_now_with(auto, [row])
        self.assertEqual((answer["started"], answer["run"], answer["state"]), (True, slot, "live"))
        run, = m.load_runs(auto["id"])
        self.assertEqual((run["id"], run["state"], run["manual"], run["processSlot"]), (slot, "live", True, slot))
        self.assertEqual(run["screen"], f"Run now: started: the job is running\n{slot}")
        # the tick's receipt for the same slot is no second run; the run is finished when the slot is
        with patch.object(m, "process_slot", return_value=[dict(row, state="complete", summary="nothing is eligible")]):
            self.assertTrue(m.follow_slots(auto))
        run, = m.load_runs(auto["id"])
        self.assertEqual((run["state"], run["exit"], run["screen"]), ("done", 0, f"Run now: nothing is eligible\n{slot}"))
        runs = m.load_runs(auto["id"])
        self.assertFalse(m.record_receipt(runs, auto, dict(row, state="complete"), 1))
        self.assertEqual(len(runs), 1)

    def test_a_scheduled_tick_answered_running_shows_live_and_a_later_tick_shows_it_done(self):
        m = self.m
        auto, slot = self.managed()
        running = dict(job="train-build", slot=slot, state="reserved", epoch=3, running=True)
        window = {"terminal": "t1", "sinceMs": 5}
        with patch.object(m, "director_window", return_value=window), patch.object(m, "name_issue_tabs"), \
                patch.object(m, "process_tick", return_value=[running]), \
                patch.object(m, "process_slot", return_value=[running]):
            self.assertEqual(m.tick(), 0)
        run, = m.load_runs(auto["id"])
        self.assertEqual((run["id"], run["state"]), (slot, "live"))
        done = dict(running, state="complete", result="empty-train")
        with patch.object(m, "director_window", return_value=window), patch.object(m, "name_issue_tabs"), \
                patch.object(m, "process_tick", return_value=[]), patch.object(m, "process_slot", return_value=[done]):
            self.assertEqual(m.tick(), 0)
        run, = m.load_runs(auto["id"])
        self.assertEqual((run["state"], run["exit"]), ("done", 0))

    def test_a_later_scheduled_receipt_finishes_the_run_that_follows_its_slot(self):
        m = self.m
        auto, slot = self.managed()
        runs = []
        m.record_receipt(runs, auto, dict(job="train-build", slot=slot, state="reserved"), 5)
        self.assertEqual([r["state"] for r in runs], ["live"])
        self.assertTrue(m.record_receipt(runs, auto, dict(job="train-build", slot=slot, state="complete"), 9))
        self.assertEqual([(r["id"], r["state"]) for r in runs], [(slot, "done")])

    def test_run_now_of_a_managed_job_that_cannot_start_is_recorded_and_returned_in_words(self):
        m = self.m
        auto, slot = self.managed()
        row = dict(job="train-build", slot=slot, state="reserved", manual=True, started=False,
                   reason="already running: train-build 19:17 (reserved)")
        for _ in range(2):
            answer = self.run_now_with(auto, [row])
        self.assertEqual((answer["refused"], answer["reason"]), (True, row["reason"]))
        run, = m.load_runs(auto["id"])
        self.assertEqual((run["state"], run["reason"], run["count"], run["screen"]),
                         ("refused", row["reason"], 2, "Run now: " + row["reason"]))

    def test_the_process_call_checks_every_row_it_is_given(self):
        m = self.m
        auto, slot = self.managed()
        good = dict(job="train-build", slot=slot, state="reserved")
        for rows, ok in (([good], True), ([dict(good, slot="o/other/x")], False),
                         ([dict(job="train-build", slot=None, state=None, started=False)], False),
                         ([dict(job="train-build", slot=None, state=None, started=False, reason="paused")], True)):
            with self.subTest(rows=rows), patch.object(m, "process_clone", return_value="/p"), \
                    patch.object(m, "sh", return_value=(0, json.dumps(rows), "")) as sh:
                if ok:
                    self.assertEqual(m.process_call(auto, "--now"), rows)
                    self.assertEqual(sh.call_args.args[0][-3:], ["--job", "train-build", "--now"])
                else:
                    with self.assertRaises(ValueError):
                        m.process_call(auto, "--now")

    def test_run_now_starts_a_manual_run_or_reports_a_skip(self):
        m = self.m
        auto = {"id": "a1", "repo": "o/r", "active": True}
        out = io.StringIO()
        with patch.object(m, "automations", return_value=[auto]), \
                patch.object(m, "director_window", return_value={"terminal": "t", "sinceMs": 1}), \
                patch.object(m, "start", side_effect=[{"id": "run"}, None]) as start, contextlib.redirect_stdout(out):
            m.run_now("a1")
            m.run_now("a1")
        self.assertEqual(out.getvalue().split("\n")[:2], ['{"id": "run"}', '{"skipped": true}'])
        self.assertTrue(start.call_args.kwargs["manual"])
        with patch.object(m, "automations", return_value=[]), self.assertRaisesRegex(SystemExit, "no automation"):
            m.run_now("nope")


class InstallTests(Base):
    def test_status_reports_the_scheduler_in_use_on_each_platform(self):
        m = self.m
        m.write_json(os.path.join(m.AUTO, "state.json"), {"tick": 4})
        for platform, windows, shell, expected in (
                ("darwin", False, (0, "", ""), {"installed": True, "scheduler": "launchd", "tick": 4}),
                ("win32", True, (1, "", ""), {"installed": False, "scheduler": "Task Scheduler", "tick": 4}),
                ("linux", False, (0, m.LABEL, ""), {"installed": True, "scheduler": "cron", "tick": 4})):
            with self.subTest(platform=platform), patch.object(m.sys, "platform", platform), \
                    patch.object(m, "WINDOWS", windows), patch.object(m, "sh", return_value=shell):
                self.assertEqual(m.status(), expected)

    def test_install_writes_the_launchd_plist_or_cron_line_and_surfaces_failures(self):
        import plistlib
        m = self.m
        home = self.root / "h"
        home.mkdir()
        shell = Mock(return_value=(0, "", ""))
        out = io.StringIO()
        with patch.dict(os.environ, {"HOME": str(home)}), patch.object(m.sys, "platform", "darwin"), \
                patch.object(m, "sh", shell), contextlib.redirect_stdout(out):
            m.install()
            plist = plistlib.loads((home / "Library/LaunchAgents" / (m.LABEL + ".plist")).read_bytes())
            self.assertEqual(plist["ProgramArguments"][1:], ["-B", os.path.abspath(m.__file__), "tick"])
            shell.return_value = (5, "", "denied")
            with self.assertRaisesRegex(SystemExit, "bootstrap failed: denied"):
                m.install()
        run = Mock(return_value=Mock(returncode=0, stderr=""))
        with patch.object(m.sys, "platform", "linux"), patch.object(m, "WINDOWS", False), \
                patch.object(m, "sh", return_value=(0, "keep\nold " + m.LABEL + "\n", "")), \
                patch.object(m.subprocess, "run", run), contextlib.redirect_stdout(out):
            m.install()
            table = run.call_args.kwargs["input"].splitlines()
            self.assertEqual((table[0], len(table), m.LABEL in table[1]), ("keep", 2, True))
            run.return_value = Mock(returncode=1, stderr="no crontab")
            with self.assertRaisesRegex(SystemExit, "crontab failed"):
                m.install()
        with patch.object(m.sys, "platform", "win32"), patch.object(m, "WINDOWS", True), \
                patch.object(m, "sh", return_value=(1, "", "nope")):
            with self.assertRaisesRegex(SystemExit, "schtasks failed"):
                m.install()

    def test_uninstall_removes_the_job_from_each_scheduler(self):
        m = self.m
        out = io.StringIO()
        shell = Mock(return_value=(0, "a\n" + m.LABEL + "\n", ""))
        run = Mock()
        with patch.object(m.sys, "platform", "darwin"), patch.object(m, "sh", shell), \
                patch.object(m, "plist_path", return_value=str(self.root / "p.plist")), contextlib.redirect_stdout(out):
            (self.root / "p.plist").write_text("x")
            m.uninstall()
            self.assertFalse((self.root / "p.plist").exists())
            m.uninstall()
        with patch.object(m.sys, "platform", "win32"), patch.object(m, "WINDOWS", True), patch.object(m, "sh", shell), \
                contextlib.redirect_stdout(out):
            m.uninstall()
        self.assertIn(["schtasks", "/Delete", "/F", "/TN", "Director Automations"], [c.args[0] for c in shell.call_args_list])
        with patch.object(m.sys, "platform", "linux"), patch.object(m, "WINDOWS", False), patch.object(m, "sh", shell), \
                patch.object(m.subprocess, "run", run), contextlib.redirect_stdout(out):
            m.uninstall()
        self.assertEqual(run.call_args.kwargs["input"], "a\n")


class MainTests(Base):
    def test_main_dispatches_each_command_and_refuses_unknown_ones(self):
        m = self.m
        cases = [
            (["tick"], "tick", ()), ([], "tick", ()), (["run", "x"], "run_now", ("x",)),
            (["register-process", "o/r"], "register_process", ("o/r",)),
            (["install"], "install", ()), (["uninstall"], "uninstall", ()),
        ]
        for argv, name, args in cases:
            with self.subTest(argv=argv), patch.object(m.sys, "argv", ["p", *argv]), \
                    patch.object(m, name, return_value=0) as target, patch.object(m.sys, "exit") as leave:
                m.main()
                target.assert_called_once_with(*args)
        with patch.object(m.sys, "argv", ["p", "archive"]), patch.object(m, "archive_all") as archive:
            m.main()
            archive.assert_called_once_with()
        out = io.StringIO()
        with patch.object(m.sys, "argv", ["p", "status"]), patch.object(m, "status", return_value={"s": 1}), \
                contextlib.redirect_stdout(out):
            m.main()
        self.assertEqual(out.getvalue().strip(), '{"s": 1}')
        with patch.object(m.sys, "argv", ["p", "onboard-process", "o/r", "/c"]), \
                patch.object(m, "register_process") as register, patch.object(m, "status", return_value={"installed": False}), \
                patch.object(m, "install") as install:
            m.main()
        register.assert_called_once_with("o/r", "/c")
        install.assert_called_once_with()
        with patch.object(m.sys, "argv", ["p", "bogus"]), contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit) as raised:
            m.main()
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
