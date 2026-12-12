"""Tests for ../cleanup-processes.sh. Every test but the shell ones calls cleanup_processes.main in this process with
a FakeSystem: a synthetic `ps` table and `lsof` listing, and a kill, sleep and load average that only record, so no
test sends a signal to a real process. The shell tests run cleanup-processes.sh --dry-run with fake `ps` and `lsof`
first on PATH; their PIDs (900001 and up) can't exist on macOS, whose PIDs stop at 99998. Each TestCase class covers
one rule of cleanup_processes.py, named in its docstring.

Usage: python3 -I -B run_cleanup_processes.py [path/to/cleanup-processes.sh]   (default: ../cleanup-processes.sh)
"""
import contextlib
import importlib.util
import io
import os
import re
import signal
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as cleanup-processes.sh's -B

script = os.path.join(here, "..", "cleanup-processes.sh")
USAGE = ("usage: cleanup-processes.sh [--dry-run]\n"
         "Agents must stop their own background servers: once their agent exits they're orphaned, and after 60 "
         "minutes they're stopped.")
TERM, KILL = signal.SIGTERM, signal.SIGKILL
OLD, EDGE, YOUNG, DAYS = "02:00:00", "01:00:00", "59:59", "03-04:05:06"
LOAD_BEFORE, LOAD_AFTER = "Load before: 1.00 2.00 3.00", "Load after: 0.50 0.60 0.70"
DRY_RUN = "Dry run: nothing stopped or removed"
_loaded = []


def module():
    """cleanup_processes.py from the folder of the script under test."""
    if not _loaded:
        path = os.path.join(os.path.dirname(os.path.abspath(script)), "cleanup_processes.py")
        spec = importlib.util.spec_from_file_location("cleanup_processes", path)
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        _loaded.append(loaded)
    return _loaded[0]


def row(pid, ppid, command, etime=OLD, cpu=0.0, pgid=None):
    """One `ps -axo pid=,ppid=,pgid=,etime=,pcpu=,command=` line; the process leads its own group by default."""
    return "%6d %6d %6d %12s %5.1f %s" % (pid, ppid, pid if pgid is None else pgid, etime, cpu, command)


LAUNCHD = row(1, 0, "/sbin/launchd", DAYS)
HERDR = row(50, 1, "/Applications/Herdr.app/Contents/MacOS/herdr-app", DAYS)
AGENT_SHELL = row(51, 50, "/bin/zsh -i", DAYS)
CLAUDE = row(52, 51, "claude --session-id s", DAYS)
AGENT = [LAUNCHD, HERDR, AGENT_SHELL, CLAUDE]
TERMINAL = row(60, 1, "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal", DAYS)
LOGIN = row(61, 60, "login -pf joshua", DAYS)
LOGIN_SHELL = row(62, 61, "-zsh", DAYS)
USER_SHELL = row(70, 50, "/bin/zsh -i", DAYS)


def stop(pid, kind, command):
    return "Stop PID %d %s with SIGTERM, then SIGKILL after 5 seconds: %s" % (pid, kind, command)


ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))  # the checkout the scripts are in
PROJECTS = os.path.dirname(ROOT)
MAIN_WORKTREE = "worktree %s\nHEAD 80d3f481\nbranch refs/heads/main\n" % ROOT
SCRATCH = "/private/tmp/claude-501/-Users-x-projects-multipli/0d1e-session/scratchpad/w1"
NOW = 1800000000.0
IDLE = 2 * 60 * 60


def worktree(path, *lines):
    """One `git worktree list --porcelain` entry."""
    return "\n".join(["worktree " + path, "HEAD 1234abcd", "branch refs/heads/issue-1-x"] + list(lines)) + "\n"


class Repository:
    """A fake worktree's git answers and its newest change, IDLE seconds ago by default; an age of None means the
    worktree vanished before its newest change was read."""

    def __init__(self, status=(0, ""), unpushed=(0, "0\n"), age=IDLE, remove=0):
        self.status, self.unpushed, self.age, self.remove = status, unpushed, age, remove


class FakeSystem:
    """The snapshot readers and the signal, sleep, load, git and file-time calls cleanup_processes.main makes, all
    recorded in `events`. `process(pid)`, the re-read before each signal, answers the snapshot row, or the row in
    `before_signal`; after SIGTERM it answers only for a PID in `alive`, with the row in `after_term` if given. A PID
    in `refuse` raises PermissionError on any signal, and one in `gone` raises ProcessLookupError on any signal.
    `rows` of None makes `ps` fail. `worktrees` maps each extra worktree's porcelain entry to its Repository;
    `listing` and `prune` are the exit codes of `git worktree list` and `git worktree prune`."""

    def __init__(self, rows, cwds=None, alive=(), refuse=(), lsof=None, gone=(), worktrees=None, listing=0,
                 prune=0, before_signal=None, after_term=None):
        self.ps_text = None if rows is None else "\n".join(rows) + "\n"
        self.rows = {int(r.split()[0]): r for r in rows or () if r.split()[0].isdigit()}
        self.before_signal, self.after_term = before_signal or {}, after_term or {}
        cwds = dict.fromkeys(self.rows, ROOT) if cwds is None else cwds
        self.cwds = cwds
        self.lsof_text = lsof if lsof is not None else "".join(
            "p%d\nfcwd\nn%s\n" % (pid, path) for pid, path in cwds.items())
        self.alive, self.refuse, self.gone = set(alive), set(refuse), set(gone)
        self.loads = ["1.00 2.00 3.00", "0.50 0.60 0.70"]
        worktrees = worktrees or {}
        self.listing = (listing, "\n".join([MAIN_WORKTREE] + list(worktrees)))
        self.repositories = {entry.split("\n")[0][len("worktree "):]: repo for entry, repo in worktrees.items()}
        self.prune = prune
        self.events = []

    def git(self, args, cwd):
        self.events.append(("git", cwd) + tuple(args))
        if cwd == ROOT and args == ["worktree", "list", "--porcelain"]:
            return self.listing
        if cwd == ROOT and args == ["worktree", "prune"]:
            return self.prune, ""
        if cwd == ROOT and args[:2] == ["worktree", "remove"] and len(args) == 3:
            remove = self.repositories[args[2]].remove  # an exit code, or (exit code, git's stderr)
            return remove if isinstance(remove, tuple) else (remove, "")
        if args == ["status", "--porcelain"]:
            return self.repositories[cwd].status
        if args == ["rev-list", "--count", "HEAD", "--not", "--remotes=origin"]:
            return self.repositories[cwd].unpushed
        raise AssertionError("an unexpected git call: %r in %s" % (args, cwd))

    def newest_change(self, path):
        self.events.append(("newest_change", path))
        if self.repositories[path].age is None:
            raise FileNotFoundError(2, "No such file or directory", path)
        return NOW - self.repositories[path].age

    def process(self, pid):
        self.events.append(("process", pid))
        if ("kill", pid, TERM) in self.events:
            return self.after_term.get(pid, self.rows[pid]) + "\n" if pid in self.alive else ""
        return self.before_signal.get(pid, self.rows.get(pid, "")) + "\n"

    def now(self):
        return NOW

    def ps(self):
        self.events.append(("ps",))
        if self.ps_text is None:
            raise module().SnapshotError("ps exited 1")
        return self.ps_text

    def lsof(self):
        self.events.append(("lsof",))
        return self.lsof_text

    def cwd(self, pid):
        return self.cwds.get(pid)

    def kill(self, pid, sig):
        self.events.append(("kill", pid, sig))
        if pid in self.refuse:
            raise PermissionError(1, "Operation not permitted")
        if pid in self.gone or (sig == 0 and pid not in self.alive):
            raise ProcessLookupError(3, "No such process")

    def sleep(self, seconds):
        self.events.append(("sleep", seconds))

    def load(self):
        self.events.append(("load",))
        return self.loads.pop(0)


def run(system, args=()):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = module().main(list(args), system)
    return code, out.getvalue().splitlines(), err.getvalue()


def signals(system):
    """The signals sent (not the signal-0 probes) and the sleeps, in order."""
    return [e[1:] if e[0] == "kill" else e for e in system.events
            if (e[0] == "kill" and e[2] != 0) or e[0] == "sleep"]


class CleanupCase(unittest.TestCase):
    def assertRun(self, system, out, sent, args=(), code=0):
        result, lines, err = run(system, args)
        self.assertEqual(code, result, err)
        self.assertEqual(out, lines)
        self.assertEqual(sent, signals(system))
        return err


class SnapshotTests(CleanupCase):
    """main: one ps and one lsof snapshot, then the plan, then action; --dry-run prints the plan and signals
    nothing; an unreadable snapshot exits 3 before any signal."""

    def test_one_ps_lsof_and_worktree_snapshot_come_before_any_signal(self):
        system = FakeSystem([LAUNCHD, row(101, 1, "next-server (v16.0.1)"), row(102, 1, "yes")])
        run(system)
        listing = ("git", ROOT, "worktree", "list", "--porcelain")
        self.assertEqual([("load",), ("ps",), ("lsof",), listing], system.events[:4])
        self.assertEqual(1, system.events.count(("ps",)))
        self.assertEqual(1, system.events.count(("lsof",)))
        self.assertEqual(1, system.events.count(listing))
        self.assertEqual([(101, TERM), (102, TERM), ("sleep", 5)], signals(system))

    def test_dry_run_prints_the_plan_and_sends_no_signal(self):
        system = FakeSystem([LAUNCHD, row(101, 1, "next-server (v16.0.1)"), row(102, 1, "pnpm dev", YOUNG)])
        self.assertRun(system, [LOAD_BEFORE, stop(101, "next-server", "next-server (v16.0.1)"),
                                "Kept 1 pnpm: younger than 60 minutes", DRY_RUN, LOAD_AFTER], [], ["--dry-run"])
        self.assertEqual([], [e for e in system.events if e[0] == "kill"])

    def test_an_unreadable_snapshot_exits_3_and_sends_no_signal(self):
        rows = {"ps fails": FakeSystem(None),
                "a ps line without a command": FakeSystem([LAUNCHD, "   101      1    101     02:00:00   0.0"]),
                "a bad elapsed time": FakeSystem([LAUNCHD, row(101, 1, "yes", "1:02:00:00")]),
                "a bad PID": FakeSystem([LAUNCHD, "  10x      1    101     02:00:00   0.0 yes"]),
                "an empty lsof listing": FakeSystem([LAUNCHD, row(101, 1, "yes")], lsof=""),
                "a failed worktree list": FakeSystem([LAUNCHD, row(101, 1, "yes")], listing=128)}
        for name, system in rows.items():
            with self.subTest(row=name):
                err = self.assertRun(system, [], [], code=3)
                self.assertTrue(err.startswith("cleanup-processes: "), err)
                self.assertEqual(1, len(err.splitlines()), err)

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        for args in (["--dry"], ["x"], ["--dry-run", "--dry-run"], [""], ["--DRY-RUN"]):
            with self.subTest(args=args):
                system = FakeSystem([LAUNCHD])
                result, lines, err = run(system, args)
                self.assertEqual(1, result)
                self.assertEqual(USAGE, err.strip())
                self.assertEqual([], system.events)


class OrphanTests(unittest.TestCase):
    """orphaned: a process is orphaned when no ancestor up to PID 1 is claude, codex, a Playwright runner,
    Terminal.app, login or sshd."""

    OWNERS = {"claude": "claude --session-id s",
              "copilot": "copilot --interactive",
              "herdr-app": "/Applications/Herdr.app/Contents/MacOS/herdr-app",
              "hc": "/usr/local/bin/hc",
              "codex": "/Users/x/.codex/packages/bin/codex app-server --listen unix://",
              "a Playwright runner": "node /x/web/node_modules/@playwright/test/cli.js test --project=chromium",
              "pnpm exec playwright test": "pnpm exec playwright test",
              "Terminal.app": "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal",
              "login": "login -pf joshua",
              "sshd": "sshd: joshua@ttys001",
              "sshd-session": "/usr/libexec/sshd-session: joshua@ttys001"}
    NOT_OWNERS = {"Claude.app": "/Applications/Claude.app/Contents/MacOS/Claude",
                  "claude-helper": "/x/bin/claude-helper",
                  "codex-code-mode-host": "/Users/x/.codex/bin/codex-code-mode-host",
                  "loginwindow": "/System/Library/CoreServices/loginwindow.app/Contents/MacOS/loginwindow console",
                  "sshd-keygen-wrapper": "/usr/libexec/sshd-keygen-wrapper",
                  "Playwright install": "node /x/node_modules/playwright/cli.js install chromium",
                  "a test file naming playwright": "node /x/a.js b.js /x/playwright.config.ts test",
                  "test before playwright": "npx test playwright install",
                  "another Terminal.app": "/Applications/MyTerminal.app/Contents/MacOS/Terminal"}

    def orphaned(self, *rows, pid=12):
        table = module().processes("\n".join(rows) + "\n")
        return module().orphaned(table[pid], table)

    def test_a_process_with_no_owner_ancestor_is_orphaned(self):
        self.assertIs(True, self.orphaned(LAUNCHD, row(11, 1, "/bin/bash -c make"), row(12, 11, "yes")))
        self.assertIs(True, self.orphaned(LAUNCHD, row(12, 999, "yes")), "a parent missing from the table")
        self.assertIs(True, self.orphaned(row(10, 11, "a"), row(11, 10, "b"), row(12, 10, "yes")), "a cycle")
        for name, command in self.NOT_OWNERS.items():
            with self.subTest(not_owner=name):
                self.assertIs(True, self.orphaned(LAUNCHD, row(10, 1, command), row(11, 10, "bash"),
                                                  row(12, 11, "yes")))

    def test_each_owner_ancestor_makes_a_process_not_orphaned(self):
        for name, command in self.OWNERS.items():
            with self.subTest(owner=name, depth="grandparent"):
                self.assertIs(False, self.orphaned(LAUNCHD, row(10, 1, command), row(11, 10, "bash"),
                                                   row(12, 11, "yes")))
            with self.subTest(owner=name, depth="parent"):
                self.assertIs(False, self.orphaned(LAUNCHD, row(11, 1, command), row(12, 11, "yes")))


class StopTests(CleanupCase):
    """plan and act: orphaned servers, busy loops, orphaned dotnet test processes and orphaned idle build servers
    older than 60 minutes get SIGTERM, then SIGKILL 5 seconds later when still alive."""

    def test_orphaned_servers_and_playwright_helpers_get_sigterm_then_sigkill_when_still_alive(self):
        commands = {101: "next-server (v16.0.1)", 102: "node /opt/homebrew/lib/node_modules/pnpm/bin/pnpm.cjs dev",
                    103: "/opt/homebrew/bin/pnpm exec next start", 104: "sh -c pnpm exec next start --port 3100",
                    105: "/bin/sh -c next dev"}
        near_misses = [row(106, 1, "sh -c pnpm exec next start", pgid=104), row(107, 1, "sh -c echo next-server"),
                       row(108, 1, "sh -c nextcloud sync"), row(109, 1, "/bin/bash -c pnpm dev"),
                       row(110, 1, "node /x/pnpm-lock.js"), row(111, 1, "/usr/bin/time pnpm dev"),
                       row(112, 1, "sh /x/run.sh next")]
        system = FakeSystem([LAUNCHD] + [row(pid, 1, c) for pid, c in commands.items()] + near_misses,
                            alive={101, 102, 104})
        self.assertRun(system, [LOAD_BEFORE, stop(101, "next-server", commands[101]), stop(102, "pnpm", commands[102]),
                                stop(103, "pnpm", commands[103]), stop(104, "Playwright sh helper", commands[104]),
                                stop(105, "Playwright sh helper", commands[105]), "Stopped 2 Playwright sh helper",
                                "Stopped 1 next-server", "Stopped 2 pnpm", LOAD_AFTER],
                       [(101, TERM), (102, TERM), (103, TERM), (104, TERM), (105, TERM), ("sleep", 5),
                        (101, KILL), (102, KILL), (104, KILL)])

    def test_busy_loops_older_than_60_minutes_are_stopped_even_when_owned(self):
        commands = {101: "yes", 102: "python3 -c while True: pass", 103: "python3.14 -c 'while True: pass'",
                    104: "/opt/homebrew/Frameworks/Python.app/Contents/MacOS/Python -I -c while True:  pass"}
        near_misses = [row(105, 52, "python3 -c while True: pass; print(1)"), row(106, 52, "yesterday"),
                       row(107, 52, "python3 /x/loop.py while True: pass"),
                       row(108, 52, "notpython -c while True: pass"), row(109, 52, "python3 -c while True: passed"),
                       row(110, 52, "python3 -c while True: pass;")]
        system = FakeSystem(AGENT + [row(pid, 52, c) for pid, c in commands.items()] + near_misses, alive={102})
        self.assertRun(system, [LOAD_BEFORE] + [stop(pid, "busy loop", c) for pid, c in commands.items()]
                       + ["Stopped 4 busy loop", LOAD_AFTER],
                       [(101, TERM), (102, TERM), (103, TERM), (104, TERM), ("sleep", 5), (102, KILL)])

    def test_orphaned_dotnet_test_processes_older_than_60_minutes_are_stopped(self):
        commands = {101: "dotnet test api/Api.sln -m:1",
                    102: "/usr/local/share/dotnet/dotnet exec /usr/local/share/dotnet/sdk/10.0.403/vstest.console.dll",
                    103: "/usr/local/share/dotnet/dotnet exec --runtimeconfig /x/T.runtimeconfig.json /x/testhost.dll",
                    106: "/x/bin/Debug/net10.0/testhost --port 1"}
        # QA rows 230 and 235: a file named after a test process doesn't make its editor or pager one.
        near_misses = [row(104, 1, "dotnet build shared/Shared.sln"), row(105, 1, "dotnet watch test"),
                       row(230, 1, "vim /x/testhost-notes.md"), row(235, 1, "less /x/vstest.console.log"),
                       row(236, 1, "dotnet exec /x/app.dll /x/testhost.dll")]
        system = FakeSystem([LAUNCHD] + [row(pid, 1, c, cpu=99.5) for pid, c in commands.items()] + near_misses,
                            alive={103})
        self.assertRun(system, [LOAD_BEFORE, stop(101, "dotnet test", commands[101]),
                                stop(102, "vstest.console", commands[102]), stop(103, "testhost", commands[103]),
                                stop(106, "testhost", commands[106]), "Stopped 1 dotnet test", "Stopped 2 testhost",
                                "Stopped 1 vstest.console", LOAD_AFTER],
                       [(101, TERM), (102, TERM), (103, TERM), (106, TERM), ("sleep", 5), (103, KILL)])

    def test_orphaned_build_servers_older_than_60_minutes_are_stopped_only_when_idle(self):
        commands = {101: "/usr/local/share/dotnet/sdk/10.0.403/Roslyn/bincore/VBCSCompiler -pipename:x",
                    102: "dotnet /x/bincore/VBCSCompiler.dll -pipename:y",
                    103: "/usr/local/share/dotnet/dotnet /x/MSBuild.dll /nologo /nodemode:1 /nodeReuse:true",
                    104: "dotnet /x/MSBuild.dll -nodeMode:1"}
        # QA probe_r2 rows 301-303: a file named after a build server doesn't make its pager, editor or grep one.
        others = [row(105, 1, commands[101], cpu=0.1), row(106, 1, "dotnet /x/MSBuild.dll build.proj"),
                  row(301, 1, "less /usr/local/share/dotnet/sdk/10.0.100/Roslyn/bincore/VBCSCompiler.dll"),
                  row(302, 1, "vim /x/VBCSCompiler"), row(303, 1, "grep -r /nodemode: /x/MSBuild.dll"),
                  row(304, 1, "dotnet exec /x/app.dll /x/MSBuild.dll /nodemode:1")]
        system = FakeSystem([LAUNCHD] + [row(pid, 1, c) for pid, c in commands.items()] + others)
        self.assertRun(system, [LOAD_BEFORE, stop(101, "VBCSCompiler", commands[101]),
                                stop(102, "VBCSCompiler", commands[102]), stop(103, "MSBuild node", commands[103]),
                                stop(104, "MSBuild node", commands[104]), "Kept 1 VBCSCompiler: using CPU",
                                "Stopped 2 MSBuild node", "Stopped 2 VBCSCompiler", LOAD_AFTER],
                       [(101, TERM), (102, TERM), (103, TERM), (104, TERM), ("sleep", 5)])

    def test_interactive_shells_survive_regardless_of_age(self):
        near_misses = [TERMINAL, row(61, 60, "/bin/zsh -i"), row(71, 50, "/bin/zsh -il"), row(72, 50, "/bin/bash -i"),
                       row(73, 50, "/bin/zsh -i /x/script.zsh")]
        system = FakeSystem([LAUNCHD, HERDR, row(70, 50, "/bin/zsh -i")] + near_misses, alive={70})
        self.assertRun(system, [LOAD_BEFORE, "nothing to clean", LOAD_AFTER], [])


class NeverTests(CleanupCase):
    """kept: anything younger than 60 minutes, under another project, the user's own dev servers, Docker or
    Virtualization processes and owned dotnet processes. Each kept count names its
    reason."""

    def test_anything_younger_than_60_minutes_is_kept(self):
        young = [row(101, 1, "next-server (v16.0.1)", YOUNG), row(102, 1, "yes", YOUNG),
                 row(103, 50, "/bin/zsh -i", YOUNG), row(104, 1, "dotnet test", YOUNG),
                 row(105, 1, "VBCSCompiler -pipename:x", YOUNG)]
        system = FakeSystem([LAUNCHD, HERDR] + young + [row(106, 1, "next-server (v16.0.1)", EDGE),
                                                       row(107, 1, "next-server (v16.0.1)", "01-00:00:30")])
        self.assertRun(system, [LOAD_BEFORE, stop(106, "next-server", "next-server (v16.0.1)"),
                                stop(107, "next-server", "next-server (v16.0.1)"),
                                "Kept 1 VBCSCompiler: younger than 60 minutes",
                                "Kept 1 busy loop: younger than 60 minutes",
                                "Kept 1 dotnet test: younger than 60 minutes",
                                "Kept 1 next-server: younger than 60 minutes", "Stopped 2 next-server", LOAD_AFTER],
                       [(106, TERM), (107, TERM), ("sleep", 5)])

    def test_processes_under_another_project_are_kept(self):
        rows = [LAUNCHD, row(101, 1, "next-server (v16.0.1)"),
                row(102, 1, "node %s/other/node_modules/pnpm/bin/pnpm.cjs dev" % PROJECTS),
                row(103, 1, "yes"), row(104, 1, "next-server --dir=%s/other/web" % PROJECTS),
                row(105, 1, "next-server (v16.0.1)"), row(106, 1, "yes %s/x" % ROOT),
                row(107, 1, "next-server (v16.0.1)")]
        cwds = {1: "/", 101: PROJECTS + "/other", 102: ROOT, 103: ROOT + "-old/web",
                104: ROOT, 105: SCRATCH + "/web", 106: ROOT}
        self.assertRun(FakeSystem(rows, cwds, worktrees={worktree(SCRATCH): Repository()}), [
            LOAD_BEFORE, stop(105, "next-server", "next-server (v16.0.1)"),
            stop(106, "busy loop", "yes %s/x" % ROOT),
            "Kept 1 busy loop: outside verified project worktrees",
            "Kept 2 next-server: outside verified project worktrees", "Kept 1 next-server: under another project",
            "Kept 1 pnpm: under another project", "Kept 1 worktree: a process works in it",
            "Stopped 1 busy loop", "Stopped 1 next-server", LOAD_AFTER],
            [(105, TERM), (106, TERM), ("sleep", 5)])

    def test_the_users_own_dev_servers_are_kept_and_an_agents_are_not_orphaned(self):
        rows = [LAUNCHD, HERDR, USER_SHELL, row(71, 70, "pnpm dev"), row(72, 71, "next-server (v16.0.1)"),
                TERMINAL, LOGIN, LOGIN_SHELL, row(63, 62, "pnpm dev"), row(64, 61, "-bash"),
                row(65, 64, "pnpm dev")] + AGENT[2:] + [row(81, 52, "pnpm dev")]
        # Login shells (-l, -il, --login) outside and inside Herdr belong to the user.
        rows += [row(170, 1, "/Applications/Other.app/Contents/MacOS/Other"), row(171, 170, "/bin/zsh -l"),
                 row(172, 171, "pnpm dev"), row(175, 50, "/bin/zsh -il"), row(176, 175, "pnpm dev"),
                 row(177, 1, "/bin/bash --login"), row(178, 177, "pnpm dev")]
        # Not interactive or login shells: a -c command shell, and -l after the script name, under login.
        rows += [row(66, 61, "/bin/zsh -c make"), row(67, 66, "pnpm dev"), row(68, 61, "/bin/zsh /x/s.zsh -l"),
                 row(69, 68, "pnpm dev"), row(73, 61, "/bin/bash --noprofile -c make"), row(74, 73, "pnpm dev"),
                 row(75, 61, "python3 -i"), row(76, 75, "pnpm dev")]
        self.assertRun(FakeSystem(rows), [LOAD_BEFORE,
                                          "Kept 1 next-server: the user's own dev server",
                                          "Kept 5 pnpm: not orphaned", "Kept 6 pnpm: the user's own dev server",
                                          "nothing to clean", LOAD_AFTER], [])

    def test_docker_and_virtualization_processes_are_kept(self):
        rows = [LAUNCHD, row(80, 1, "/Applications/Docker.app/Contents/MacOS/com.docker.backend"),
                row(81, 80, "sh -c pnpm exec next start"), row(82, 1, "pnpm run docker:up"),
                row(83, 1, "/System/Library/Frameworks/Virtualization.framework/XPCServices/"
                           "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/VirtualMachine"),
                row(84, 83, "yes")]
        self.assertRun(FakeSystem(rows), [LOAD_BEFORE, "Kept 1 Playwright sh helper: Docker or Virtualization",
                                          "Kept 1 busy loop: Docker or Virtualization",
                                          "Kept 1 pnpm: Docker or Virtualization", "nothing to clean", LOAD_AFTER],
                       [])

    def test_owned_dotnet_processes_are_kept(self):
        rows = AGENT + [row(101, 52, "dotnet test api/Api.sln"), USER_SHELL,
                        row(102, 70, "dotnet exec /x/testhost.dll"), TERMINAL, LOGIN,
                        row(103, 61, "VBCSCompiler -pipename:x"), row(104, 52, "dotnet /x/MSBuild.dll /nodemode:1")]
        self.assertRun(FakeSystem(rows), [LOAD_BEFORE, "Kept 1 MSBuild node: owned dotnet process",
                                          "Kept 1 VBCSCompiler: owned dotnet process",
                                          "Kept 1 dotnet test: owned dotnet process",
                                          "Kept 1 testhost: owned dotnet process", "nothing to clean", LOAD_AFTER],
                       [])

    def test_active_editor_and_idle_terminal_are_preserved(self):
        rows = [LAUNCHD, HERDR, row(70, 50, "/bin/zsh -i"), row(71, 70, "vim notes.md"), row(73, 50, "/bin/zsh -i")]
        self.assertRun(FakeSystem(rows), [LOAD_BEFORE, "nothing to clean", LOAD_AFTER], [])


class OutputTests(CleanupCase):
    """main: the load average before and after, the plan, the kept counts with reasons and the stopped counts;
    "nothing to clean" (exit 0) when nothing is to be stopped; a signal that fails exits 3 after the rest."""

    def test_nothing_to_clean_prints_nothing_to_clean_and_exits_0(self):
        self.assertRun(FakeSystem([LAUNCHD, row(101, 1, "/usr/sbin/cfprefsd agent")]),
                       [LOAD_BEFORE, "nothing to clean", LOAD_AFTER], [])
        self.assertRun(FakeSystem([LAUNCHD, row(101, 1, "yes", YOUNG)]),
                       [LOAD_BEFORE, "Kept 1 busy loop: younger than 60 minutes", "nothing to clean", LOAD_AFTER],
                       [])

    def test_a_signal_that_fails_is_reported_and_exits_3_after_the_rest(self):
        # 104 exits between the snapshot and its SIGTERM: it's gone, so it counts as stopped.
        system = FakeSystem([LAUNCHD, row(101, 1, "next-server (v16.0.1)"), row(102, 1, "yes"),
                             row(103, 1, "pnpm dev"), row(104, 1, "yes")], alive={103}, refuse={103}, gone={104})
        err = self.assertRun(system, [LOAD_BEFORE, stop(101, "next-server", "next-server (v16.0.1)"),
                                      stop(102, "busy loop", "yes"), stop(103, "pnpm", "pnpm dev"),
                                      stop(104, "busy loop", "yes"), "Stopped 2 busy loop", "Stopped 1 next-server",
                                      LOAD_AFTER],
                             [(101, TERM), (102, TERM), (103, TERM), (104, TERM), ("sleep", 5)], code=3)
        self.assertEqual("cleanup-processes: can't signal PID 103 (pnpm): [Errno 1] Operation not permitted",
                         err.strip())

    def test_a_process_still_alive_that_refuses_sigkill_is_reported(self):
        system = FakeSystem([LAUNCHD, row(101, 1, "next-server (v16.0.1)")], alive={101})
        original = system.kill

        def kill(pid, sig):
            original(pid, sig)
            if sig == KILL:
                raise PermissionError(1, "Operation not permitted")
        system.kill = kill
        err = self.assertRun(system, [LOAD_BEFORE, stop(101, "next-server", "next-server (v16.0.1)"), LOAD_AFTER],
                             [(101, TERM), ("sleep", 5), (101, KILL)], code=3)
        self.assertEqual("cleanup-processes: can't signal PID 101 (next-server): [Errno 1] Operation not permitted",
                         err.strip())


class RecheckTests(CleanupCase):
    """act: processes are signaled right after the process plan, before any worktree planning; before each SIGTERM,
    and SIGKILL the PID's parent, working directory, age and command are read again, and a PID whose parent or command
    differs, or that is younger than in the snapshot (a reused PID), is skipped as changed since snapshot."""

    def test_working_directory_is_rechecked_before_each_signal(self):
        for readings, expected in (([None], []), ([ROOT, ROOT + "-other"], [(101, TERM), ("sleep", 5)])):
            with self.subTest(readings=readings):
                system = FakeSystem([LAUNCHD, row(101, 1, "yes")], alive={101})
                with unittest.mock.patch.object(system, "cwd", side_effect=readings):
                    code, lines, err = run(system)
                self.assertEqual((0, ""), (code, err))
                self.assertTrue(any("changed since snapshot" in line for line in lines))
                self.assertEqual(expected, signals(system))

    def test_a_pid_that_changed_since_the_snapshot_is_not_signaled(self):
        rows = [LAUNCHD, HERDR, row(101, 1, "next-server (v16.0.1)"), row(102, 1, "yes"), row(103, 1, "pnpm dev"),
                row(104, 1, "next-server (v16.0.1)"), row(105, 1, "next-server (v16.0.1)"), row(106, 50, "/bin/zsh -i"),
                row(107, 1, "yes"), row(108, 1, "yes")]
        system = FakeSystem(rows, alive={104, 105}, before_signal={
            101: row(101, 1, "node /x/other.js"), 102: row(102, 50, "yes"), 103: row(103, 1, "pnpm dev", "00:02"),
            106: row(106, 50, "/bin/zsh -i -c ls"), 107: row(107, 1, "yes", "02:00:07", cpu=99.0),
            108: "   108      1    108          bad   0.0 yes"},  # an unreadable re-read counts as changed
            after_term={104: row(104, 1, "/usr/bin/other"), 105: row(105, 1, "next-server (v16.0.1)", "02:00:05")})
        self.assertRun(system, [
            LOAD_BEFORE, stop(101, "next-server", "next-server (v16.0.1)"), stop(102, "busy loop", "yes"),
            stop(103, "pnpm", "pnpm dev"), stop(104, "next-server", "next-server (v16.0.1)"),
            stop(105, "next-server", "next-server (v16.0.1)"), stop(107, "busy loop", "yes"),
            stop(108, "busy loop", "yes"),
            "Skipped PID 101 next-server: changed since snapshot", "Skipped PID 102 busy loop: changed since snapshot",
            "Skipped PID 103 pnpm: changed since snapshot",
            "Skipped PID 108 busy loop: changed since snapshot", "Skipped SIGKILL for PID 104 next-server: changed since snapshot",
            "Stopped 1 busy loop", "Stopped 2 next-server", LOAD_AFTER],
            [(104, TERM), (105, TERM), (107, TERM), ("sleep", 5), (105, KILL)])

    def test_processes_are_signaled_before_any_worktree_is_planned(self):
        system = FakeSystem([LAUNCHD, row(101, 1, "yes")], worktrees={worktree(SCRATCH): Repository()})
        run(system)
        signaled = system.events.index(("kill", 101, TERM))
        self.assertLess(signaled, system.events.index(("git", SCRATCH, "status", "--porcelain")))
        self.assertLess(system.events.index(("process", 101)), signaled)


class WorktreeTests(CleanupCase):
    """plan_worktrees: a worktree is removed (plain `git worktree remove`, then `git worktree prune`) only when it's
    under a session scratchpad, unlocked, with no process working in it, no uncommitted tracked changes, no untracked
    files, every commit on an origin branch, and nothing changed for 2 hours; otherwise it's kept and counted with
    its reason. A worktree that vanishes while it's planned is kept as gone."""

    REMOVE = ("git", ROOT, "worktree", "remove")
    PRUNE = ("git", ROOT, "worktree", "prune")

    def writes(self, system):
        return [e for e in system.events if e[:4] in (self.REMOVE[:4], self.PRUNE[:4])]

    def test_a_clean_pushed_idle_unused_scratch_worktree_is_removed_then_pruned(self):
        one_level = "/private/tmp/claude-501/0d1e-session/scratchpad/w2"
        system = FakeSystem([LAUNCHD], cwds={1: "/", 200: SCRATCH + "x/web"},
                            worktrees={worktree(SCRATCH): Repository(), worktree(one_level, "detached"): Repository()})
        self.assertRun(system, [LOAD_BEFORE, "Remove worktree " + SCRATCH, "Remove worktree " + one_level,
                                "Removed 2 worktree", LOAD_AFTER], [])
        self.assertEqual([self.REMOVE + (SCRATCH,), self.REMOVE + (one_level,), self.PRUNE], self.writes(system))

    def test_each_rule_keeps_a_worktree_when_only_it_fails(self):
        rows = {
            "not under a session scratchpad": [
                (worktree(PROJECTS + "/multipli/worktrees/claude-4"), Repository()),
                (worktree("/private/tmp/claude-501/a/b/scratchpad"), Repository()),
                (worktree("/private/tmp/claude-x/a/b/scratchpad/w"), Repository()),
                (worktree("/tmp/claude-501/a/b/scratchpad/w"), Repository()),
                (worktree("/private/tmp/claude-501/scratchpad/w"), Repository())],
            "locked": [(worktree(SCRATCH, "locked"), Repository()),
                       (worktree(SCRATCH + "b", "locked reason here"), Repository())],
            "a process works in it": [(worktree(SCRATCH), Repository())],
            "uncommitted tracked changes": [(worktree(SCRATCH), Repository(status=(0, " M web/a.ts\n"))),
                                            (worktree(SCRATCH + "b"), Repository(status=(0, "?? n.py\nA  web/b.ts\n")))],
            "untracked files": [(worktree(SCRATCH), Repository(status=(0, "?? new-test.py\n")))],
            "gone": [(worktree(SCRATCH), Repository(age=None))],
            "commits not on origin": [(worktree(SCRATCH), Repository(unpushed=(0, "2\n")))],
            "git failed": [(worktree(SCRATCH), Repository(status=(128, ""))),
                           (worktree(SCRATCH + "b"), Repository(unpushed=(128, "")))],
            "changed within 2 hours": [(worktree(SCRATCH), Repository(age=IDLE - 1))]}
        for reason, entries in rows.items():
            with self.subTest(reason=reason):
                cwds = {1: "/", 200: SCRATCH + "/web"} if reason == "a process works in it" else None
                system = FakeSystem([LAUNCHD], cwds=cwds, worktrees=dict(entries))
                self.assertRun(system, [LOAD_BEFORE, "Kept %d worktree: %s" % (len(entries), reason),
                                        "nothing to clean", LOAD_AFTER], [])
                self.assertEqual([], self.writes(system))

    def test_invalid_inventory_prevents_signals_and_worktree_writes(self):
        system = FakeSystem([LAUNCHD, row(101, 1, "yes")],
                            worktrees={worktree(SCRATCH + "/../../elsewhere"): Repository()})
        self.assertEqual((3, [], "cleanup-processes: invalid project worktree inventory\n"), run(system))
        self.assertEqual([], signals(system))
        self.assertEqual([], self.writes(system))

    def test_a_run_that_removes_no_worktree_does_not_prune(self):
        system = FakeSystem([LAUNCHD, row(101, 1, "yes")], worktrees={worktree(SCRATCH): Repository(age=0)})
        self.assertRun(system, [LOAD_BEFORE, stop(101, "busy loop", "yes"), "Kept 1 worktree: changed within 2 hours",
                                "Stopped 1 busy loop", LOAD_AFTER], [(101, TERM), ("sleep", 5)])
        self.assertEqual([], self.writes(system))

    def test_dry_run_lists_the_removal_and_writes_nothing(self):
        system = FakeSystem([LAUNCHD], worktrees={worktree(SCRATCH): Repository()})
        self.assertRun(system, [LOAD_BEFORE, "Remove worktree " + SCRATCH, DRY_RUN, LOAD_AFTER], [], ["--dry-run"])
        self.assertEqual([], self.writes(system))

    def test_a_removal_git_refuses_is_kept_as_untracked_files(self):
        refusal = "fatal: '%s' contains modified or untracked files, use --force to delete it\n" % SCRATCH
        system = FakeSystem([LAUNCHD], worktrees={worktree(SCRATCH): Repository(remove=(128, refusal)),
                                                  worktree(SCRATCH + "b"): Repository()})
        self.assertRun(system, [LOAD_BEFORE, "Remove worktree " + SCRATCH, "Remove worktree " + SCRATCH + "b",
                                "Kept 1 worktree: untracked files", "Removed 1 worktree", LOAD_AFTER], [])
        self.assertEqual([self.REMOVE + (SCRATCH,), self.REMOVE + (SCRATCH + "b",), self.PRUNE], self.writes(system))

    def test_an_untracked_file_survives_with_real_git(self):
        """QA's probe_force: a clean, pushed, idle worktree holding an untracked file keeps it."""
        with tempfile.TemporaryDirectory(prefix="cleanup-processes-git-") as tmp:
            tmp = os.path.realpath(tmp)

            def git(*args, cwd=tmp):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t"] + list(args), cwd=cwd,
                                      capture_output=True, text=True, timeout=60).returncode
            repo, wt = os.path.join(tmp, "repo"), os.path.join(tmp, "wt")
            git("init", "-q", "--bare", "origin.git")
            git("init", "-q", "-b", "main", "repo")
            with open(os.path.join(repo, "a.txt"), "w") as f:
                f.write("a\n")
            git("add", "a.txt", cwd=repo)
            git("commit", "-qm", "a", cwd=repo)
            git("remote", "add", "origin", os.path.join(tmp, "origin.git"), cwd=repo)
            git("push", "-q", "origin", "main", cwd=repo)
            self.assertEqual(0, git("worktree", "add", "-q", "--detach", wt, "main", cwd=repo))
            with open(os.path.join(wt, "new-test.py"), "w") as f:
                f.write("unsaved work\n")
            for folder, folders, files in os.walk(wt):
                for name in folders + files:
                    os.utime(os.path.join(folder, name), (1000, 1000), follow_symlinks=False)
            os.utime(wt, (1000, 1000))
            cleanup = module()
            with unittest.mock.patch.object(cleanup, "ROOT", repo), \
                    unittest.mock.patch.object(cleanup, "SCRATCHPAD", re.compile(re.escape(wt))):
                system = cleanup.System()
                listing = system.git(["worktree", "list", "--porcelain"], repo)[1]
                removals, kept = cleanup.plan_worktrees(listing, {1: "/"}, system)
                self.assertEqual(([], {"untracked files": 1}), (removals, dict(kept)))
                result = cleanup.remove_worktrees([wt], system)  # git itself refuses too
            self.assertEqual((0, True, 1), result)
            self.assertTrue(os.path.exists(os.path.join(wt, "new-test.py")))

    def test_a_worktree_locked_after_planning_is_a_failure_not_untracked_files(self):
        refusal = "fatal: '%s' contains modified or untracked files, use --force to delete it" % SCRATCH
        rows = {"locked": (128, "fatal: cannot remove a locked working tree;\nuse 'remove -f -f' to override\n"),
                "128 naming untracked": (128, "fatal: untracked cache is unreadable\n"),
                "the refusal text with exit 1": (1, refusal + "\n")}
        for name, (code, error) in rows.items():
            with self.subTest(row=name):
                system = FakeSystem([LAUNCHD], worktrees={worktree(SCRATCH): Repository(remove=(code, error))})
                err = self.assertRun(system, [LOAD_BEFORE, "Remove worktree " + SCRATCH, LOAD_AFTER], [], code=3)
                self.assertEqual("cleanup-processes: git worktree remove failed for %s (exit %d): %s"
                                 % (SCRATCH, code, error.splitlines()[0]), err.strip())
                self.assertEqual([self.REMOVE + (SCRATCH,)], self.writes(system))

    def test_a_failed_removal_or_prune_is_reported_and_exits_3(self):
        system = FakeSystem([LAUNCHD], worktrees={worktree(SCRATCH): Repository(remove=1),
                                                  worktree(SCRATCH + "b"): Repository()})
        err = self.assertRun(system, [LOAD_BEFORE, "Remove worktree " + SCRATCH, "Remove worktree " + SCRATCH + "b",
                                      "Removed 1 worktree", LOAD_AFTER], [], code=3)
        self.assertEqual("cleanup-processes: git worktree remove failed for %s (exit 1)" % SCRATCH, err.strip())
        self.assertEqual([self.REMOVE + (SCRATCH,), self.REMOVE + (SCRATCH + "b",), self.PRUNE], self.writes(system))
        system = FakeSystem([LAUNCHD], worktrees={worktree(SCRATCH): Repository()}, prune=1)
        err = self.assertRun(system, [LOAD_BEFORE, "Remove worktree " + SCRATCH, "Removed 1 worktree", LOAD_AFTER],
                             [], code=3)
        self.assertEqual("cleanup-processes: git worktree prune failed (exit 1)", err.strip())

    def test_newest_change_is_the_latest_time_of_anything_in_the_tree_without_following_links(self):
        with tempfile.TemporaryDirectory(prefix="cleanup-processes-tree-") as tmp:
            tree, outside = os.path.join(tmp, "w"), os.path.join(tmp, "outside")
            os.makedirs(os.path.join(tree, "a", "b"))
            os.makedirs(outside)
            for path, stamp in ((os.path.join(tree, "top.txt"), 1000), (os.path.join(tree, "a", "b", "deep.txt"), 3000),
                                (os.path.join(outside, "new.txt"), 9000)):
                open(path, "w").close()
                os.utime(path, (stamp, stamp))
            os.symlink(outside, os.path.join(tree, "link"))
            os.utime(os.path.join(tree, "link"), (2000, 2000), follow_symlinks=False)
            for folder in (os.path.join(tree, "a", "b"), os.path.join(tree, "a"), tree, outside):
                os.utime(folder, (500, 500))
            self.assertEqual(3000, module().System().newest_change(tree))
            os.utime(os.path.join(tree, "a"), (4000, 4000))
            self.assertEqual(4000, module().System().newest_change(tree))
            real_lstat = os.lstat

            def vanished(path, *args, **kwargs):  # deep.txt is removed while the tree is walked
                if str(path).endswith("deep.txt"):
                    raise FileNotFoundError(2, "No such file or directory", path)
                return real_lstat(path, *args, **kwargs)
            os.utime(os.path.join(tree, "a"), (500, 500))
            with unittest.mock.patch("os.lstat", vanished):
                self.assertEqual(2000, module().System().newest_change(tree))
            os.utime(tree, (5000, 5000))
            self.assertEqual(5000, module().System().newest_change(tree))


class ShellTests(unittest.TestCase):
    """cleanup-processes.sh: execs cleanup_processes.py, which reads the real `ps` and `lsof` on PATH."""

    ROWS = [row(900001, 1, "next-server (v16.0.1)"), row(900002, 1, "yes", YOUNG),
            row(900003, 1, "next-server (v16.0.1)")]

    @staticmethod
    def shell(tools):
        """Run cleanup-processes.sh --dry-run with fake tools ({name: (output, exit code)}) first on PATH.
        Returns (the result, each tool call's arguments)."""
        with tempfile.TemporaryDirectory(prefix="cleanup-processes-bin-") as tmp:
            open(os.path.join(tmp, "calls"), "w").close()
            for name, (text, code) in tools.items():
                with open(os.path.join(tmp, name + ".txt"), "w") as f:
                    f.write(text)
                with open(os.path.join(tmp, name), "w") as f:
                    f.write("#!/bin/sh\necho \"$* [$GIT_OPTIONAL_LOCKS]\" >> '%s/calls'\ncat '%s/%s.txt'\nexit %d\n"
                            % (tmp, tmp, name, code))
                os.chmod(os.path.join(tmp, name), 0o755)
            os.symlink(sys.executable, os.path.join(tmp, "python3"))
            result = subprocess.run(["bash", os.path.abspath(script), "--dry-run"], capture_output=True, text=True,
                                    env={"PATH": tmp + ":/usr/bin:/bin", "HOME": os.path.expanduser("~")})
            with open(os.path.join(tmp, "calls")) as f:
                return result, f.read().splitlines()

    def test_a_failing_ps_exits_3(self):
        result, calls = self.shell({"ps": ("", 1), "lsof": ("p1\nfcwd\nn/\n", 0), "git": (MAIN_WORKTREE, 0)})
        self.assertEqual(3, result.returncode, result.stderr)
        self.assertEqual("", result.stdout)
        self.assertEqual("cleanup-processes: ps exited 1:", result.stderr.strip())

    def test_the_shell_script_plans_from_ps_and_lsof_on_path(self):
        # lsof exits 1 when it can't read some processes; it still lists the rest.
        listing = "p900001\nfcwd\nn%s\np900003\nfcwd\nn%s/other\n" % (ROOT, PROJECTS)
        result, calls = self.shell({"ps": ("\n".join(self.ROWS) + "\n", 0), "lsof": (listing, 1),
                                    "git": (MAIN_WORKTREE, 0)})
        self.assertEqual(0, result.returncode, result.stderr)
        lines = result.stdout.splitlines()
        self.assertRegex("".join(lines[:1]), r"^Load before: [0-9]+\.[0-9]{2} [0-9]+\.[0-9]{2} [0-9]+\.[0-9]{2}$")
        self.assertEqual([stop(900001, "next-server", "next-server (v16.0.1)"),
                          "Kept 1 busy loop: younger than 60 minutes", "Kept 1 next-server: outside verified project worktrees",
                          DRY_RUN], lines[1:-1])
        self.assertRegex("".join(lines[-1:]), r"^Load after: [0-9]+\.[0-9]{2} [0-9]+\.[0-9]{2} [0-9]+\.[0-9]{2}$")
        # git runs with GIT_OPTIONAL_LOCKS=0, so planning never refreshes another worktree's index.
        self.assertEqual(["-axo pid=,ppid=,pgid=,etime=,pcpu=,command= []", "-a -d cwd -Fpn []",
                          "-C %s worktree list --porcelain [0]" % ROOT], calls)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
