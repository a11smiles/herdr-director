"""Tests for ../preflight.sh. Each test runs the script in a temporary folder whose PATH holds the fakes in
fake-tools/ (docker, brew, git, xcrun, dotnet and a copy of jscpd) first, then python3 and /usr/bin and /bin, so no test
reads the real Docker, Homebrew, git or jscpd, and no test fetches, makes a real worktree, runs a real runner or runs
the real dotnet test. The project folder (CLAUDE_PROJECT_DIR) is an empty folder and TMPDIR another, in the same
temporary folder; the fake git's worktree of origin/main is a copy of a third, which holds stub runners that log how
they were run and the certificate test's project file. Each TestCase class covers one rule of preflight.py, named in
its docstring.

Usage: python3 -I -B run_preflight.py [path/to/preflight.sh]   (default: ../preflight.sh)
"""
import collections
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as preflight.sh's -B
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
import run_plan_review as plans  # noqa: E402  (the plan fixtures: Worktree, install_issue_gh and forged_version)
fake_dir = os.path.join(here, "fake-tools")
script = os.path.join(here, "..", "preflight.sh")
gate_source = os.path.join(here, "..", "gh_gate.py")
DOCKER_PASS = "PASS docker: the Docker daemon answered docker info"
# The approved SQL servers, from issue #396 and ADR-0007, in the order their lines print.
WORKER, REPOSITORY = "multipli-72-sql-295922e6", "multipli-149-sql-1a"
SQL_PASS = "".join("PASS sql %s: the container is running\n" % name for name in (WORKER, REPOSITORY))
PS = "docker ps -a --format {{.Names}} {{.State}}"
# origin/main as the fake git resolves it, and the short form the runner lines name.
SHA, SHORT = "0123456789abcdef0123456789abcdef01234567", "0123456"
GIT = "git -c core.fsmonitor=false"
REV_PARSE = GIT + " rev-parse --verify --quiet refs/remotes/origin/main^{commit}"
# The main check's calls (#399; ruling R1): the one fetch first, then the commits of main and origin/main.
FETCH = GIT + " fetch --quiet origin main"
MAIN_CALLS = [FETCH, GIT + " rev-parse --verify --quiet refs/heads/main^{commit}", REV_PARSE]
MAIN_PASS = "PASS main: main and origin/main are both %s\n" % SHORT
# The stack-top check (#400; ruling Q9, S1 as revised): one gh call lists the merged PRs; the last PR merged into main
# gives the merge commit, and the last PR merged in it is the stack top, whose head is compared with origin/main.
GH_CALL = ("gh pr list --repo DiscipledChurch/multipli --state merged --limit 100 --json "
           "number,baseRefName,headRefOid,mergedAt,mergeCommit")
TOP, TOP_SHORT = "abcdef0123456789abcdef0123456789abcdef01", "abcdef0"
BOTTOM, MIDDLE, OLD = "1" * 40, "2" * 40, "3" * 40  # the other heads
MERGE, MERGE_SHORT, OLD_MERGE, SIDE_MERGE = "9876543210" * 4, "9876543", "4" * 40, "5" * 40


def pr(number, base, head, merged, merge):
    """One row as gh pr list prints it."""
    return {"number": number, "baseRefName": base, "headRefOid": head, "mergedAt": merged,
            "mergeCommit": {"oid": merge}}


# Today's shape (#409 to #414): one merge commit for a stack whose bottom PR (#9) is the only one into main, an older
# merge into main, and a PR merged into another branch later than all of them, under its own merge commit; the top
# (#11) is neither first nor last.
STACK = [pr(12, "issue-2-a", "6" * 40, "2026-11-04T03:40:00Z", SIDE_MERGE),
         pr(10, "issue-1-a", MIDDLE, "2026-11-04T03:37:57Z", MERGE),
         pr(8, "main", OLD, "2026-11-03T07:00:30Z", OLD_MERGE),
         pr(11, "issue-1-b", TOP, "2026-11-04T03:38:01Z", MERGE),
         pr(9, "main", BOTTOM, "2026-11-04T03:37:55Z", MERGE)]
TOP_READ = GIT + " rev-parse --verify --quiet %s^{commit}" % TOP
STACK_DIFF = GIT + " diff --quiet %s refs/remotes/origin/main" % TOP
STACK_CALLS = [REV_PARSE, GH_CALL, TOP_READ, STACK_DIFF]
STACK_PASS = "PASS stack top: origin/main matches #11's head %s\n" % TOP_SHORT
# The plan check (#2321), after the stack top: a worktree that is no task's (the default run's) needs no plan record.
PLAN_PASS = "PASS plan: no task in this worktree\n"
TESTS = os.path.join(".claude", "scripts", "tests")
# The calls log names the worktree <worktree> and the test's temporary folder <tmp>; the real git is xcrun's.
REAL_GIT, PATH_GIT = "<tmp>/xcode/bin/git", "<tmp>/bin/git"


def runner_call(name, git=PATH_GIT):
    """The line a stub runner logs: the file run (in the worktree), the git first on its PATH, -I and -B."""
    return "runner <worktree>/%s/%s git=%s flags=11" % (TESTS, name, git)


# The certificate test's project in origin/main's worktree (ruling N4, #398), and the one dotnet call that runs it.
CERT_PROJECT = os.path.join("api", "test", "Api.Common.Tests", "Api.Common.Tests.csproj")
CERT_CALL = ("dotnet test -m:1 <worktree>/%s --filter FullyQualifiedName~Api.Common.Tests.Services."
             "LocalDevelopmentHttpTests. -- RunConfiguration.TreatNoTestsAsError=true" % CERT_PROJECT)
# The runner calls of a run whose runners all pass, from rev-parse to the worktree's removal: run_githooks.py first,
# then the certificate test.
RUNNER_CALLS = [REV_PARSE, GIT + " worktree add --detach <worktree> " + SHA, "xcrun --find git",
                runner_call("run_githooks.py", REAL_GIT), runner_call("run_check_mirrors.py"),
                runner_call("run_state.py"), CERT_CALL, GIT + " worktree remove --force <worktree>"]
# The calls after the jscpd check's when the main check passes: the main check's, the stack top's, then the runners'.
LATER_CALLS = MAIN_CALLS + STACK_CALLS + RUNNER_CALLS
# Every call a run that reaches `brew --prefix` makes, in order: only reads and the fetch, and jscpd is never run.
CALLS = ["docker info", PS, PS, "brew --prefix"] + LATER_CALLS


def runner_line(name, detail="exited 0", outcome="PASS"):
    return "%s runner %s: %s on origin/main %s\n" % (outcome, name, detail, SHORT)


def cert_line(detail="LocalDevelopmentHttpTests passed", outcome="PASS"):
    return "%s certificate test: %s on origin/main %s\n" % (outcome, detail, SHORT)


CERT_PASS = cert_line()
# The lines from origin/main's worktree when everything there passes: the runners', then the certificate test's.
RUNNERS_PASS = (runner_line("run_githooks.py") + runner_line("run_check_mirrors.py") + runner_line("run_state.py")
                + CERT_PASS)
# The gh gate line when the installed copy matches (#1138).
GATE_PASS = "PASS gh gate: ~/.local/bin/gh matches .claude/scripts/gh_gate.py\n"
# The lines after the jscpd line when the gh gate and main checks pass: those two, the stack top's, then the runners'.
LATER_PASS = GATE_PASS + MAIN_PASS + STACK_PASS + PLAN_PASS + RUNNERS_PASS
# The real `docker ps -a --format '{{.Names}} {{.State}}'` shape, with other stopped containers that are never started.
STATES = "%s running\n%s running\nsqlserver exited\nminikube exited\n" % (REPOSITORY, WORKER)
# A stub runner: it logs how it was run, prints to stdout and stderr (which the preflight discards), then `ending`.
STUB = ("import os, shutil, sys\n"
        "with open(os.environ['FAKE_TOOLS_LOG'], 'a') as f:\n"
        "    f.write('runner %s git=%s flags=%d%d\\n' % (os.path.abspath(__file__), shutil.which('git'),\n"
        "                                                sys.flags.isolated, sys.flags.dont_write_bytecode))\n"
        "print('runner out')\n"
        "print('runner err', file=sys.stderr)\n")
Result = collections.namedtuple("Result", "code out err calls left gate hung")
Layout = collections.namedtuple("Layout", "tmp bin homebrew jscpd project env states tree")


def put_runner(layout, relative, ending="sys.exit(0)\n", root=None):
    """Put a stub runner at `relative` in the folder `root` (default: the fake git's origin/main tree); it ends with
    `ending`."""
    path = os.path.join(root or layout.tree, relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(STUB + ending)
    return path


def worktree_names(layout, text):
    """`text` with each worktree folder in TMPDIR, by its resolved path (dotnet's restore loses project references
    through a linked path), named <worktree>."""
    return re.sub(re.escape(os.path.join(os.path.realpath(tmpdir_of(layout)), "multipli-preflight-")) + r"[^/\s]+",
                  "<worktree>", text)


def tmpdir_of(layout):
    """The run's TMPDIR, or <tmp>/tmpdir when a row sets none, or one that isn't absolute."""
    tmpdir = layout.env.get("TMPDIR") or ""
    return tmpdir if os.path.isabs(tmpdir) else os.path.join(layout.tmp, "tmpdir")


def link_tmpdir(layout):
    """Make TMPDIR <tmp>/linked-tmpdir, a link to the folder <tmp>/real-tmpdir."""
    os.makedirs(os.path.join(layout.tmp, "real-tmpdir"))
    layout.env["TMPDIR"] = os.path.join(layout.tmp, "linked-tmpdir")
    os.symlink(os.path.join(layout.tmp, "real-tmpdir"), layout.env["TMPDIR"])


def jscpd_pass(layout):
    return "PASS jscpd: %s is the Homebrew jscpd and no bundled jscpd is present" % layout.jscpd


def before_main(layout):
    """The lines before the main line when the docker, sql, jscpd and gh gate checks pass."""
    return DOCKER_PASS + "\n" + SQL_PASS + jscpd_pass(layout) + "\n" + GATE_PASS


def checks_pass(layout):
    """The lines before the runner lines when the docker, sql, jscpd, gh gate, main, stack-top and plan checks pass."""
    return before_main(layout) + MAIN_PASS + STACK_PASS + PLAN_PASS


def all_pass(layout):
    """The output when every check passes."""
    return checks_pass(layout) + RUNNERS_PASS


def sql_fail(detail):
    """The two SQL lines when both fail with `detail`."""
    return "".join("FAIL sql %s: %s\n" % (name, detail) for name in (WORKER, REPOSITORY))


def installed_gate(layout):
    """Where a run's HOME holds the installed gate."""
    return os.path.join(layout.tmp, ".local", "bin", "gh")


def installed_bytes(layout):
    """The installed gate's bytes; None when it isn't a readable file."""
    path = installed_gate(layout)
    if not (os.path.isfile(path) and os.access(path, os.R_OK)):
        return None
    with open(path, "rb") as f:
        return f.read()


# The git of the runs: the fake git (fake-tools/git, FAKE_GIT_FAKE) answers every call but the plan check's and the
# gate's, which it never logs (so the calls the other tests expect are unchanged). With PLAN_REAL_GIT set, those go to
# the real git, in the project folder, which a plan test makes a real repository; without it, the worktree is no task's:
# its branch is PLAN_BRANCH, nothing differs from origin/main and nothing is untracked.
GIT_WRAPPER = """#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
prefixed = args[:2] == ["-c", "core.fsmonitor=false"]
rest = args[2:] if prefixed else args
planned = (not prefixed or rest[:2] == ["branch", "--show-current"] or rest[:1] in (["merge-base"], ["ls-files"])
           or rest[:2] == ["diff", "--name-status"])
if not planned:
    os.execv(os.environ["FAKE_GIT_FAKE"], [os.environ["FAKE_GIT_FAKE"]] + args)
real = os.environ.get("PLAN_REAL_GIT")
if real:
    os.execv(real, [real] + args)
if rest[:2] == ["branch", "--show-current"]:
    print(os.environ["PLAN_BRANCH"])
elif rest[:1] == ["merge-base"]:
    print(os.environ["FAKE_GIT_SHA"])
"""


def install_git(folder):
    """Put the git of GIT_WRAPPER in the folder."""
    path = os.path.join(folder, "git")
    with open(path, "w") as f:
        f.write(GIT_WRAPPER)
    os.chmod(path, 0o755)


def default_sigint():
    """Run in the script's child before exec (TD-2, #459): give SIGINT its default disposition, as a foreground run
    has, since a runner started as a background shell job passes SIGINT on ignored, and the SIGINT tests send it."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def run(setup=None, docker="up", args=(), command=None, stdin=subprocess.DEVNULL, deadline=60):
    """Run the script (or `command`, a path) with `stdin` (default /dev/null) and the fakes, stopping it after
    `deadline` seconds. By default the fake docker
    answers as `docker` says and lists the containers in STATES, `brew --prefix` prints <tmp>/homebrew, jscpd is
    <tmp>/homebrew/bin/jscpd, the project folder has no bundled jscpd and <tmp>/.local/bin/gh, under HOME, is a copy of
    gh_gate.py; the fake git's fetch passes, it resolves main and origin/main to SHA and its worktree holds the stub
    runners run_check_mirrors.py, run_githooks.py and
    run_state.py, which pass, and the empty file CERT_PROJECT, whose test the fake dotnet passes, and `xcrun --find
    git` prints <tmp>/xcode/bin/git. `setup(layout)` changes that before the run. Returns the Result, whose calls and
    out name each worktree folder in TMPDIR <worktree> (and calls name <tmp> so too), whose left lists what remains in
    TMPDIR (None when it isn't a folder), whose gate is installed_bytes after the run and whose hung lists the PIDs
    fake-tools/hang wrote, and the Layout."""
    with tempfile.TemporaryDirectory(prefix="preflight-tests-") as linked_tmp:
        # Resolved, so only a row that links TMPDIR runs through a link, wherever the system's temporary folder is.
        tmp = os.path.realpath(linked_tmp)
        layout = Layout(tmp, os.path.join(tmp, "bin"), os.path.join(tmp, "homebrew"),
                        os.path.join(tmp, "homebrew", "bin", "jscpd"), os.path.join(tmp, "project"), {},
                        os.path.join(tmp, "states"), os.path.join(tmp, "origin-main"))
        for folder in (layout.bin, os.path.dirname(layout.jscpd), layout.project, os.path.join(tmp, "tmpdir"),
                       os.path.join(tmp, "xcode", "bin")):
            os.makedirs(folder)
        with open(layout.states, "w") as f:
            f.write(STATES)
        os.symlink(sys.executable, os.path.join(layout.bin, "python3"))
        for tool in ("docker", "brew", "xcrun", "dotnet"):
            os.symlink(os.path.join(fake_dir, tool), os.path.join(layout.bin, tool))
        install_git(layout.bin)
        plans.install_issue_gh(layout.bin)
        os.symlink(os.path.join(fake_dir, "git"), os.path.join(tmp, "xcode", "bin", "git"))
        shutil.copy2(os.path.join(fake_dir, "jscpd"), layout.jscpd)
        os.makedirs(os.path.dirname(installed_gate(layout)))
        shutil.copy2(gate_source, installed_gate(layout))
        for name in ("run_check_mirrors.py", "run_githooks.py", "run_state.py"):
            put_runner(layout, os.path.join(TESTS, name))
        os.makedirs(os.path.dirname(os.path.join(layout.tree, CERT_PROJECT)))
        open(os.path.join(layout.tree, CERT_PROJECT), "w").close()
        log_path = os.path.join(tmp, "calls.log")
        open(log_path, "w").close()
        layout.env.update({"PATH": os.pathsep.join([layout.bin, os.path.dirname(layout.jscpd), "/usr/bin", "/bin"]),
                           "HOME": tmp, "FAKE_TOOLS_LOG": log_path, "FAKE_DOCKER": docker,
                           "FAKE_BREW_PREFIX": layout.homebrew, "CLAUDE_PROJECT_DIR": layout.project,
                           "FAKE_DOCKER_STATES": layout.states, "TMPDIR": os.path.join(tmp, "tmpdir"),
                           "FAKE_GIT_SHA": SHA, "FAKE_GIT_MAIN_SHA": SHA, "FAKE_GIT_TREE": layout.tree,
                           "FAKE_XCRUN_GIT": os.path.join(tmp, "xcode", "bin", "git"),
                           "FAKE_GH_PRS": json.dumps(STACK), "FAKE_GIT_TOP": TOP,
                           "FAKE_GIT_FAKE": os.path.join(fake_dir, "git"), "FAKE_GH_REAL": os.path.join(fake_dir, "gh"),
                           "PLAN_ISSUE": os.path.join(tmp, "issue.json"), "PLAN_BRANCH": "trunk",
                           "FAKE_HANG_SCRIPT": os.path.join(fake_dir, "hang"),
                           "FAKE_HANG_PIDS": os.path.join(tmp, "hung.pids")})
        if setup:
            setup(layout)
        done = subprocess.run([command or script] + list(args), text=True, capture_output=True, env=layout.env,
                              cwd=tmp, stdin=stdin, timeout=deadline, preexec_fn=default_sigint)
        with open(log_path) as f:
            calls = [worktree_names(layout, line).replace(tmp, "<tmp>") for line in f.read().splitlines()]
        hung = []
        if os.path.exists(layout.env["FAKE_HANG_PIDS"]):
            with open(layout.env["FAKE_HANG_PIDS"]) as f:
                hung = [int(line) for line in f.read().split()]
        tmpdir = tmpdir_of(layout)
        left = sorted(os.listdir(tmpdir)) if os.path.isdir(tmpdir) and os.access(tmpdir, os.R_OK) else None
        out = worktree_names(layout, done.stdout)  # while a linked TMPDIR still resolves
        gate = installed_bytes(layout)
    return Result(done.returncode, out, done.stderr, calls, left, gate, hung), layout


class ReadinessTests(unittest.TestCase):
    """main: one line per check, docker then jscpd, and exit 0 only when every check passes."""

    def test_all_checks_pass_exit_0(self):
        result, layout = run()
        self.assertEqual((result.code, result.out, result.err), (0, all_pass(layout), ""))
        self.assertEqual(result.calls, CALLS)

    def test_arguments_refused(self):
        for args in (["x"], ["--help"], [""], ["--task"], ["--task", "0"], ["--task", "01"], ["--task", "x"],
                     ["--task", "3", "4"], ["--task=3"], ["--task", "1234567890"]):
            with self.subTest(args):
                result, _ = run(args=args)
                self.assertEqual((result.code, result.out, result.err, result.calls),
                                 (1, "", "usage: preflight.sh [--task <n>] [--pool <name>]\n", []))

    def test_stdin_closed_finishes(self):
        """stdin from /dev/null, or no stdin at all; run() stops the script after 60 seconds."""
        for name, command, args in (("/dev/null", None, ()), ("closed", "/bin/sh", ("-c", 'exec "$0" <&-', script))):
            with self.subTest(name):
                result, layout = run(command=command, args=args)
                self.assertEqual((result.code, result.out, result.err),
                                 (0, all_pass(layout), ""))
                self.assertEqual(result.calls, CALLS)


class ProjectFolderTests(unittest.TestCase):
    """main: a project folder (CLAUDE_PROJECT_DIR) that isn't a folder is one FAIL line, before any check runs."""

    def test_project_not_a_folder_fails(self):
        def missing(layout):
            os.rmdir(layout.project)

        def regular_file(layout):
            missing(layout)
            open(layout.project, "w").close()

        def broken_link(layout):
            missing(layout)
            os.symlink(os.path.join(layout.tmp, "gone"), layout.project)

        def not_enterable(layout):
            # TemporaryDirectory's cleanup restores the mode before it deletes the folder.
            os.chmod(layout.project, 0)

        rows = (("missing", missing, "is not a folder"), ("a regular file", regular_file, "is not a folder"),
                ("a broken link", broken_link, "is not a folder"), ("mode 000", not_enterable, "can't be entered"))
        for name, setup, reason in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err, result.calls),
                                 (2, "FAIL project: %s %s\n" % (layout.project, reason), "", []))

    def test_enter_only_folder_passes(self):
        """Commands only need to enter the project folder, and the bundled paths are looked up, never listed."""
        result, layout = run(lambda layout: os.chmod(layout.project, 0o100))
        self.assertEqual((result.code, result.out, result.err, result.calls),
                         (0, all_pass(layout), "", CALLS))


class DockerTests(unittest.TestCase):
    """docker: passes only when `docker info` exits 0; the SQL and jscpd checks still run after a failure."""

    def test_daemon_down_fails(self):
        result, layout = run(docker="down")
        self.assertEqual((result.code, result.out), (2, "FAIL docker: docker info exited 1; is Docker running?\n"
                                                        + sql_fail("docker ps exited 1; is Docker running?")
                                                        + jscpd_pass(layout) + "\n" + LATER_PASS))
        self.assertEqual(result.calls, CALLS)

    def test_unusable_docker_fails(self):
        def missing(layout):
            os.remove(os.path.join(layout.bin, "docker"))

        def not_executable(layout):
            missing(layout)
            with open(os.path.join(layout.bin, "docker"), "w") as f:
                f.write("#!/bin/sh\nexit 0\n")

        cant_run = "FAIL docker: docker is not on PATH or can't be run"
        sql_cant_run = sql_fail("docker is not on PATH or can't be run")
        rows = (("missing", missing, "up", cant_run, sql_cant_run, ["brew --prefix"] + LATER_CALLS),
                ("not executable", not_executable, "up", cant_run, sql_cant_run, ["brew --prefix"] + LATER_CALLS),
                ("a shim that exits 127", None, "shim", cant_run, sql_cant_run, CALLS),
                ("output not UTF-8", None, "binary", "FAIL docker: docker info printed output that can't be decoded: "
                 "'utf-8' codec can't decode byte 0xff in position 16: invalid start byte", SQL_PASS, CALLS))
        for name, setup, mode, line, sql, calls in rows:
            with self.subTest(name):
                result, layout = run(setup, docker=mode)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, line + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls)


def containers(text, **env):
    """A setup that makes `docker ps -a` list `text` ("<name> <state>" lines) and sets the fake docker's `env`."""
    def setup(layout):
        with open(layout.states, "w") as f:
            f.write(text)
        layout.env.update(env)
    return setup


def running(name):
    return "PASS sql %s: the container is running\n" % name


def started(name):
    return "PASS sql %s: the container was exited; docker start started it and it is running\n" % name


OTHERS = "sqlserver exited\nminikube exited\n"


class SqlServerTests(unittest.TestCase):
    """sql_server: an approved SQL server passes when its container is running, and is started with `docker start
    <name>` only when it is exited; no other container is ever started, and nothing is ever created or changed."""

    def test_exited_server_is_started(self):
        rows = (("the worker server", "%s running\n%s exited\n" % (REPOSITORY, WORKER) + OTHERS,
                 started(WORKER) + running(REPOSITORY),
                 ["docker info", PS, "docker start " + WORKER, PS, PS, "brew --prefix"] + LATER_CALLS),
                ("the repository server", "%s exited\n%s running\n" % (REPOSITORY, WORKER) + OTHERS,
                 running(WORKER) + started(REPOSITORY),
                 ["docker info", PS, PS, "docker start " + REPOSITORY, PS, "brew --prefix"] + LATER_CALLS),
                ("both", "%s exited\n%s exited\n" % (REPOSITORY, WORKER) + OTHERS,
                 started(WORKER) + started(REPOSITORY),
                 ["docker info", PS, "docker start " + WORKER, PS, PS, "docker start " + REPOSITORY, PS,
                  "brew --prefix"] + LATER_CALLS))
        for name, listing, sql, calls in rows:
            with self.subTest(name):
                result, layout = run(containers(listing))
                self.assertEqual((result.code, result.out, result.err),
                                 (0, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls)

    def test_unstartable_server_fails(self):
        worker_exited = "%s running\n%s exited\n" % (REPOSITORY, WORKER) + OTHERS
        repository_exited = "%s exited\n%s running\n" % (REPOSITORY, WORKER) + OTHERS
        rows = [("docker start fails", containers(worker_exited, FAKE_DOCKER_START_EXIT="1"),
                 "FAIL sql %s: the container was exited and docker start exited 1\n" % WORKER + running(REPOSITORY),
                 ["docker info", PS, "docker start " + WORKER, PS, "brew --prefix"] + LATER_CALLS),
                ("it is not running after docker start", containers(repository_exited, FAKE_DOCKER_STARTED="exited"),
                 running(WORKER) + "FAIL sql %s: docker start exited 0, but the container is exited\n" % REPOSITORY,
                 ["docker info", PS, PS, "docker start " + REPOSITORY, PS, "brew --prefix"] + LATER_CALLS)]
        for state in ("restarting", "created", "paused", "dead"):
            rows.append(("it is %r after docker start" % state,
                         containers(repository_exited, FAKE_DOCKER_STARTED=state),
                         running(WORKER) + "FAIL sql %s: docker start exited 0, but the container is %s\n"
                         % (REPOSITORY, state),
                         ["docker info", PS, PS, "docker start " + REPOSITORY, PS, "brew --prefix"] + LATER_CALLS))
        for state in ("paused", "restarting", "created", "dead", "removing", "Exited", "Running", ""):
            rows.append(("the worker server is %r" % state,
                         containers("%s running\n%s %s\n" % (REPOSITORY, WORKER, state) + OTHERS),
                         "FAIL sql %s: the container is %s; preflight starts only an exited container\n"
                         % (WORKER, state) + running(REPOSITORY), CALLS))
        for name, setup, sql, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls)


def missing_line(name):
    return "FAIL sql %s: no container is named %s; preflight never creates one\n" % (name, name)


class ContainerStateTests(unittest.TestCase):
    """container_state: the state `docker ps -a` lists for exactly one container with the approved name; a server
    that isn't listed, or is listed twice, fails and is never started or created."""

    def test_container_not_listed_fails(self):
        rows = (("the worker server", "%s running\n" % REPOSITORY + OTHERS, missing_line(WORKER) + running(REPOSITORY)),
                ("the repository server", "%s running\n" % WORKER + OTHERS, running(WORKER) + missing_line(REPOSITORY)),
                ("only names that start or end with the worker's",
                 "%s running\n%s-old exited\nold-%s exited\n" % (REPOSITORY, WORKER, WORKER) + OTHERS,
                 missing_line(WORKER) + running(REPOSITORY)),
                ("no containers", "", missing_line(WORKER) + missing_line(REPOSITORY)))
        for name, listing, sql in rows:
            with self.subTest(name):
                result, layout = run(containers(listing))
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, CALLS)

    def test_unusable_listing_fails(self):
        rows = (("docker ps fails", containers(STATES, FAKE_DOCKER_PS_EXIT="1"),
                 sql_fail("docker ps exited 1; is Docker running?")),
                ("the worker server listed twice",
                 containers("%s running\n%s exited\n%s exited\n" % (REPOSITORY, WORKER, WORKER) + OTHERS),
                 "FAIL sql %s: docker ps listed %s 2 times\n" % (WORKER, WORKER) + running(REPOSITORY)))
        for name, setup, sql in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, CALLS)


def checkout(fixture, *args):
    """A setup that copies the scripts into <tmp>/checkout/.claude/scripts, writes `fixture` (None: no file) as that
    checkout's shared/tools/sql_fixture.py, and makes the run's command <copy>/preflight.sh `args`."""
    def setup(layout):
        scripts = os.path.join(layout.tmp, "checkout", ".claude", "scripts")
        os.makedirs(scripts)
        for name in ("preflight.sh", "preflight.py", "state.py", "gh_gate.py"):
            shutil.copy2(os.path.join(here, "..", name), scripts)
        # state.py loads ../hooks/lib/ beside its real path (#485).
        shutil.copytree(os.path.join(here, "..", "..", "hooks", "lib"),
                        os.path.join(layout.tmp, "checkout", ".claude", "hooks", "lib"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        if fixture is not None:
            os.makedirs(os.path.join(layout.tmp, "checkout", "shared", "tools"))
            with open(os.path.join(layout.tmp, "checkout", "shared", "tools", "sql_fixture.py"), "w") as f:
                f.write(fixture)
        layout.env["PREFLIGHT_COPY"] = os.path.join(scripts, "preflight.sh")
        layout.env["PREFLIGHT_ARGS"] = " ".join(args)
    return setup


# Run the copy that checkout() made, with its arguments (none, or words without spaces).
COPY = ("/bin/sh", ("-c", 'exec "$PREFLIGHT_COPY" $PREFLIGHT_ARGS'))
FIXTURE = "SERVERS = {'worker': {'container': '%s'}, 'repository': {'container': '%s'}}\n" % (WORKER, REPOSITORY)
NOISY = "import sys\nprint('fixture out')\nprint('fixture err', file=sys.stderr)\n"


class ServerListTests(unittest.TestCase):
    """approved_servers and sql_checks: the servers come from SERVERS in shared/tools/sql_fixture.py of the checkout
    holding the script, loaded only after main's guards and without its output; when that can't be read, one FAIL sql
    line, no SQL server is checked and the other checks still run; a container named twice is one FAIL sql line."""

    def test_unreadable_server_list_fails(self):
        """"SERVERS a list" is a regression row: it passed before the fix (an AttributeError was already caught)."""
        rows = (("missing", None), ("without SERVERS", "SERVER = {}\n"), ("not Python", "SERVERS = {\n"),
                ("SERVERS a list", "SERVERS = []\n"), ("a server without a container", "SERVERS = {'worker': {}}\n"),
                ("a container that isn't text", "SERVERS = {'worker': {'container': 1}}\n"),
                ("no servers", "SERVERS = {}\n"), ("exits at import", "raise SystemExit(5)\n"),
                ("exits 0 at import", FIXTURE + "raise SystemExit(0)\n"),
                ("prints, then exits at import", NOISY + "raise SystemExit('bye')\n"))
        for name, fixture in rows:
            with self.subTest(name):
                result, layout = run(checkout(fixture), command=COPY[0], args=COPY[1])
                line = "FAIL sql: can't read SERVERS from %s\n" % os.path.join(
                    layout.tmp, "checkout", "shared", "tools", "sql_fixture.py")
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + line + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, ["docker info", "brew --prefix"] + LATER_CALLS)

    def test_fixture_path_kinds(self):
        """Regression rows: each passed before this round, since OSError was already caught. A file in place of a
        folder, a broken link, a folder in place of the file and mode 000 each fail with one line naming the path; a
        link to a folder is accepted as that folder (as #395 ruled)."""
        def tools(layout):
            return os.path.join(layout.tmp, "checkout", "shared", "tools")

        def file_for_folder(layout):
            checkout(None)(layout)
            os.makedirs(os.path.dirname(tools(layout)))
            with open(tools(layout), "w") as f:
                f.write(FIXTURE)

        def broken_link(layout):
            checkout(None)(layout)
            os.makedirs(tools(layout))
            os.symlink(os.path.join(layout.tmp, "gone.py"), os.path.join(tools(layout), "sql_fixture.py"))

        def folder_for_file(layout):
            checkout(None)(layout)
            os.makedirs(os.path.join(tools(layout), "sql_fixture.py"))

        def unreadable(layout):
            # TemporaryDirectory's cleanup removes the file whatever its mode.
            checkout(FIXTURE)(layout)
            os.chmod(os.path.join(tools(layout), "sql_fixture.py"), 0)

        def linked_folder(layout):
            checkout(None)(layout)
            os.makedirs(os.path.join(layout.tmp, "real-tools"))
            with open(os.path.join(layout.tmp, "real-tools", "sql_fixture.py"), "w") as f:
                f.write(FIXTURE)
            os.makedirs(os.path.dirname(tools(layout)))
            os.symlink(os.path.join(layout.tmp, "real-tools"), tools(layout))

        def cant_read(layout):
            return "FAIL sql: can't read SERVERS from %s\n" % os.path.join(tools(layout), "sql_fixture.py")

        fails = ["docker info", "brew --prefix"] + LATER_CALLS
        rows = (("a file in place of shared/tools", file_for_folder, 2, cant_read, fails),
                ("a broken link", broken_link, 2, cant_read, fails),
                ("a folder in place of sql_fixture.py", folder_for_file, 2, cant_read, fails),
                ("mode 000", unreadable, 2, cant_read, fails),
                ("shared/tools a link to a folder", linked_folder, 0, lambda layout: SQL_PASS, CALLS))
        for name, setup, code, sql, calls in rows:
            with self.subTest(name):
                result, layout = run(setup, command=COPY[0], args=COPY[1])
                self.assertEqual((result.code, result.out, result.err),
                                 (code, DOCKER_PASS + "\n" + sql(layout) + jscpd_pass(layout) + "\n" + LATER_PASS,
                                  ""))
                self.assertEqual(result.calls, calls)

    def test_fixture_output_is_discarded(self):
        result, layout = run(checkout(NOISY + FIXTURE), command=COPY[0], args=COPY[1])
        self.assertEqual((result.code, result.out, result.err), (0, all_pass(layout), ""))
        self.assertEqual(result.calls, CALLS)

    def test_fixture_loads_after_the_guards(self):
        """The fixture prints and exits, or raises KeyboardInterrupt (which isn't caught), at import, so a run that
        loaded it before a guard would show it. The last row (mutation-red, for QA's n12, `except BaseException`)
        passes both guards, so the fixture loads: KeyboardInterrupt stops the run (python3 exits by SIGINT, -2) before
        any check prints or runs. Its stderr is Python's traceback, so only its last line is compared."""
        def missing_project(fixture):
            def setup(layout):
                checkout(fixture)(layout)
                os.rmdir(layout.project)
            return setup

        rows = []
        for ending in ("raise SystemExit(5)\n", "raise KeyboardInterrupt\n"):
            rows += [("an argument, then %s" % ending.strip(), checkout(NOISY + ending, "x"), 1, "",
                      ["usage: preflight.sh [--task <n>] [--pool <name>]"]),
                     ("no project folder, then %s" % ending.strip(), missing_project(NOISY + ending), 2,
                      "FAIL project: %s is not a folder\n", [])]
        rows.append(("good arguments and folder, then raise KeyboardInterrupt",
                     checkout(FIXTURE + "raise KeyboardInterrupt\n"), -2, "", ["KeyboardInterrupt"]))
        for name, setup, code, out, err in rows:
            with self.subTest(name):
                result, layout = run(setup, command=COPY[0], args=COPY[1])
                self.assertEqual((result.code, result.out, result.calls),
                                 (code, out % layout.project if "%s" in out else out, []))
                if err == ["KeyboardInterrupt"]:
                    self.assertEqual(result.err.splitlines()[-1:], err)
                else:
                    self.assertEqual(result.err, "".join(line + "\n" for line in err))

    def test_server_named_twice_fails(self):
        twice = "FAIL sql: %s is listed more than once in SERVERS\n" % WORKER
        rows = (("before another server",
                 "SERVERS = {'a': {'container': '%s'}, 'b': {'container': '%s'}, 'c': {'container': '%s'}}\n"
                 % (WORKER, WORKER, REPOSITORY), twice + running(REPOSITORY)),
                ("around another server",
                 "SERVERS = {'a': {'container': '%s'}, 'b': {'container': '%s'}, 'c': {'container': '%s'}}\n"
                 % (WORKER, REPOSITORY, WORKER), twice + running(REPOSITORY)),
                ("after another server",
                 "SERVERS = {'a': {'container': '%s'}, 'b': {'container': '%s'}, 'c': {'container': '%s'}}\n"
                 % (REPOSITORY, WORKER, WORKER), running(REPOSITORY) + twice))
        for name, fixture, sql in rows:
            with self.subTest(name):
                result, layout = run(checkout(fixture), command=COPY[0], args=COPY[1])
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, ["docker info", PS, "brew --prefix"] + LATER_CALLS)


# The Codex review runs' SQL pair (#1464), selected by MULTIPLI_SQL_POOL=codex, in the order their lines print.
CODEX_WORKER, CODEX_REPOSITORY = "multipli-codex-sql-worker", "multipli-codex-sql-repository"
CODEX_FIXTURE = "CODEX_SERVERS = {'worker': {'container': '%s'}, 'repository': {'container': '%s'}}\n" % (
    CODEX_WORKER, CODEX_REPOSITORY)


# The session SQL pool rows (#1563, #1578), the one source sql_fixture.py's and the C# fixtures' tests read.
with open(os.path.join(here, "..", "..", "..", "shared", "tools", "session_sql_pool_rows.json"), encoding="utf-8") as f:
    SESSION_ROWS = json.load(f)
# The pool values sql_fixture.py's selected_servers refuses before any docker call on the pool's containers (case,
# empty, spaces, a newline, a leading hyphen, 33 characters, non-ASCII, and more): the rows that name no container of
# their own and a fixture kind; and its one refusal line, which never echoes the value (#1577 criterion 4).
REFUSED_POOLS = [row["pool"] for row in SESSION_ROWS["refused"]
                 if not row["docker"] and "container" not in row and row["kind"] in ("worker", "repository")]
POOL_REFUSED = "FAIL sql: --pool <name> (or MULTIPLI_SQL_POOL) must be codex or a session pool name\n"
# A copied checkout's sql_fixture.py whose selected_servers runs the one statement given (#1577).
SELECTION = "import sys\n\n\ndef selected_servers():\n    %s\n"
# A table whose values() raises the first value given, named by the second, as a fixture's code may (#1577).
RAISES = "class Raises(dict):\n    def values(self):\n        raise %s\n\n\n%s = Raises()\n"


def codex_pool(listing, value="codex"):
    """A setup that sets MULTIPLI_SQL_POOL to `value` and makes `docker ps -a` list `listing`."""
    return containers(listing, MULTIPLI_SQL_POOL=value)


class SqlPoolTests(unittest.TestCase):
    """sql_checks and approved_servers (#1468; architect ruling, 19:24 EST): with MULTIPLI_SQL_POOL=codex the servers
    are CODEX_SERVERS, the Codex pair, and the default pair is never checked or started; with it unset they are
    SERVERS, and the Codex pair is never touched; any value sql_fixture.py refuses is one FAIL sql line and no server
    is checked (session pools: SessionPoolTests)."""

    def test_codex_pool_checks_and_starts_its_pair(self):
        """The real sql_fixture.py's CODEX_SERVERS; the default pair is listed exited and is never started."""
        defaults = "%s exited\n%s exited\n" % (REPOSITORY, WORKER)
        rows = (("both running", "%s running\n%s running\n" % (CODEX_REPOSITORY, CODEX_WORKER),
                 running(CODEX_WORKER) + running(CODEX_REPOSITORY), CALLS),
                ("the worker exited", "%s running\n%s exited\n" % (CODEX_REPOSITORY, CODEX_WORKER),
                 started(CODEX_WORKER) + running(CODEX_REPOSITORY),
                 ["docker info", PS, "docker start " + CODEX_WORKER, PS, PS, "brew --prefix"] + LATER_CALLS),
                ("the repository exited", "%s exited\n%s running\n" % (CODEX_REPOSITORY, CODEX_WORKER),
                 running(CODEX_WORKER) + started(CODEX_REPOSITORY),
                 ["docker info", PS, PS, "docker start " + CODEX_REPOSITORY, PS, "brew --prefix"] + LATER_CALLS))
        for name, listing, sql, calls in rows:
            with self.subTest(name):
                result, layout = run(codex_pool(defaults + listing + OTHERS))
                self.assertEqual((result.code, result.out, result.err),
                                 (0, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls)

    def test_unset_pool_leaves_the_codex_pair_alone(self):
        """The Codex pair is listed exited, and only the default pair is checked."""
        listing = STATES + "%s exited\n%s exited\n" % (CODEX_REPOSITORY, CODEX_WORKER)
        result, layout = run(containers(listing))
        self.assertEqual((result.code, result.out, result.err), (0, all_pass(layout), ""))
        self.assertEqual(result.calls, CALLS)

    def test_unusable_pool_fails(self):
        """A value sql_fixture.py refuses is one line with its message (#1577 criterion 4), whatever its text, and no
        container is looked up; a fixture whose CODEX_SERVERS is missing, a list or exits when read fails naming it,
        and a container it names twice is one line; a session pool whose fixture has no selected_servers, or whose
        selected_servers exits or names no container, fails naming that, and a container it names twice is one line."""
        listing = STATES + "%s running\n%s running\n" % (CODEX_REPOSITORY, CODEX_WORKER)
        cant_read = "FAIL sql: can't read CODEX_SERVERS from <tmp>/checkout/shared/tools/sql_fixture.py\n"
        no_selection = "FAIL sql: can't read selected_servers from <tmp>/checkout/shared/tools/sql_fixture.py\n"
        refused = ["docker info", "brew --prefix"] + LATER_CALLS
        # Each row: the pool value, the copied checkout's sql_fixture.py (None: run the real one), the SQL lines and
        # the calls.
        rows = [("MULTIPLI_SQL_POOL %r" % value, value, None, POOL_REFUSED, refused) for value in REFUSED_POOLS]
        rows += [("selected_servers missing", "a", FIXTURE, no_selection, refused),
                 ("selected_servers missing, pool refused", "A", FIXTURE, no_selection, refused),
                 ("selected_servers refuses with its own text", "a", SELECTION % "raise ValueError('other text')",
                  "FAIL sql: other text\n", refused),
                 ("selected_servers exits", "a", SELECTION % "sys.exit(3)", no_selection, refused),
                 ("selected_servers names no container", "a", SELECTION % "return {}", no_selection, refused),
                 ("selected_servers names a container twice", "a",
                  SELECTION % "return {kind: {'container': 'x', 'pool': 'a'} for kind in ('worker', 'repository')}",
                  "FAIL sql: x is listed more than once in selected_servers\n", refused),
                 ("CODEX_SERVERS missing", "codex", FIXTURE, cant_read, refused),
                 ("CODEX_SERVERS a list", "codex", FIXTURE + "CODEX_SERVERS = []\n", cant_read, refused),
                 ("CODEX_SERVERS exits when read", "codex", FIXTURE + RAISES % ("SystemExit(3)", "CODEX_SERVERS"), cant_read,
                  refused),
                 ("CODEX_SERVERS names a container twice", "codex",
                  "CODEX_SERVERS = {'a': {'container': '%s'}, 'b': {'container': '%s'}, 'c': {'container': '%s'}}\n"
                  % (CODEX_WORKER, CODEX_WORKER, CODEX_REPOSITORY),
                  "FAIL sql: %s is listed more than once in CODEX_SERVERS\n" % CODEX_WORKER + running(CODEX_REPOSITORY),
                  ["docker info", PS, "brew --prefix"] + LATER_CALLS)]
        for name, value, fixture, sql, calls in rows:
            with self.subTest(name):
                def setup(layout, value=value, fixture=fixture):
                    if fixture is not None:
                        checkout(fixture)(layout)
                    codex_pool(listing, value)(layout)

                command, args = COPY if fixture is not None else (None, ())
                result, layout = run(setup, command=command, args=args)
                self.assertEqual((result.code, result.out.replace(layout.tmp, "<tmp>"), result.err),
                                 (2, (DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n").replace(layout.tmp, "<tmp>")
                                  + LATER_PASS, ""))
                self.assertEqual(result.calls, calls)


class PoolArgumentTests(unittest.TestCase):
    """main --pool <name> (#2301): the argument selects the pool and beats MULTIPLI_SQL_POOL, which stays the fallback."""
    DEFAULTS = "%s exited\n%s exited\n" % (REPOSITORY, WORKER)
    CODEX_RUNNING = "%s running\n%s running\n" % (CODEX_REPOSITORY, CODEX_WORKER)
    USAGE = "usage: preflight.sh [--task <n>] [--pool <name>]\n"

    def check_codex_pair_checked(self, setup, args):
        result, layout = run(setup, args=args)
        self.assertEqual((result.code, result.out, result.err),
                         (0, DOCKER_PASS + "\n" + running(CODEX_WORKER) + running(CODEX_REPOSITORY) + jscpd_pass(layout) + "\n"
                          + LATER_PASS, ""))
        self.assertEqual(result.calls, CALLS)

    def test_the_argument_selects_the_codex_pair_with_the_variable_unset(self):
        self.check_codex_pair_checked(containers(self.DEFAULTS + self.CODEX_RUNNING + OTHERS), ["--pool", "codex"])

    def test_the_argument_beats_a_different_variable(self):
        for value in ("a", "pool-1", ""):
            with self.subTest(variable=value):
                self.check_codex_pair_checked(codex_pool(self.DEFAULTS + self.CODEX_RUNNING + OTHERS, value), ["--pool", "codex"])

    def test_a_bad_pool_name_is_one_failing_sql_line_and_no_server_is_checked(self):
        for name in ("Bad_Name", "-x", "a" * 33, "", "pool 1"):
            with self.subTest(name=name):
                result, layout = run(containers(STATES), args=["--pool", name])
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + POOL_REFUSED + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, ["docker info", "brew --prefix"] + LATER_CALLS)

    def test_other_arguments_are_usage(self):
        for args in (["--pool"], ["--pool", "a", "--pool", "b"], ["--pool", "a", "x"], ["--other", "a"], ["codex"]):
            with self.subTest(args=args):
                result, _ = run(args=args)
                self.assertEqual((result.code, result.out, result.err, result.calls), (1, "", self.USAGE, []))


def session_live(pool, kind, row=None):
    """What docker inspect prints for pool `pool`'s `kind` container: the shared table's live worker, named and labeled
    for that container, changed by `row`'s live, drop and stdout as session_sql_pool_rows.json says."""
    live = dict(SESSION_ROWS["live"], name="/multipli-%s-sql-%s" % (pool, kind),
                labels={"vendor": "Microsoft", "multipli.sql-pool": pool})
    live.update((row or {}).get("live", {}))
    for key in (row or {}).get("drop", ()):
        del live[key]
    return (row or {}).get("stdout", json.dumps(live))


def session_pool(pool, listing, row=None, **env):
    """A setup that sets MULTIPLI_SQL_POOL to `pool`, makes `docker ps -a` list `listing`, and makes docker inspect
    print session_live for each of the pool's containers, `row` (a session_sql_pool_rows.json row) applying to its
    kind's container only; `env` sets the fake docker's other variables."""
    def setup(layout):
        folder = os.path.join(layout.tmp, "inspect")
        os.makedirs(folder)
        for kind in ("worker", "repository"):
            path = os.path.join(folder, "multipli-%s-sql-%s" % (pool, kind))
            with open(path, "w") as f:
                f.write(session_live(pool, kind, row if row and row["kind"] == kind else None) + "\n")
            if row and row["kind"] == kind and "exit" in row:
                with open(path + ".exit", "w") as f:
                    f.write(str(row["exit"]))
        containers(listing, MULTIPLI_SQL_POOL=pool, FAKE_DOCKER_INSPECT=folder, **env)(layout)
    return setup


def copied_pool(pool, listing, statement):
    """A setup that runs a checkout() whose sql_fixture.py is SESSION_FIXTURE with `statement`, with
    MULTIPLI_SQL_POOL set to `pool` and `docker ps -a` listing `listing`."""
    def setup(layout):
        checkout(SESSION_FIXTURE % statement)(layout)
        containers(listing, MULTIPLI_SQL_POOL=pool)(layout)
    return setup


def session_names(pool):
    """Pool `pool`'s worker and repository containers, in the order their lines print."""
    return "multipli-%s-sql-worker" % pool, "multipli-%s-sql-repository" % pool


def inspect(name):
    """The one docker inspect call for the session container `name`, with the shared table's format."""
    return "docker inspect --type container --format %s %s" % (SESSION_ROWS["format"], name)


def session_ok(name, pool, was_exited=False):
    """The PASS line of pool `pool`'s container `name`, started first when `was_exited`: sql_server's running() or
    started() line, then docker inspect's acceptance."""
    line = started(name) if was_exited else running(name)
    return line[:-1] + "; docker inspect shows it is session pool %s's own container\n" % pool


# sql_fixture.py's one refusal of a session container (#1564).
FIXTURE_REFUSAL = "Only the approved task-owned SQL target is supported"


def refused_line(line):
    """sql_server's PASS `line` for a container, running() or started(), failed by sql_fixture.py's refusal."""
    return "FAIL" + line[len("PASS"):-1] + ", but sql_fixture.py refused it: " + FIXTURE_REFUSAL + "\n"


# The one shared-table row whose refusal compares docker's host port with the manifest's; preflight reads no manifest.
MANIFEST_PORT_ROW = "other host port"
# A copied checkout's sql_fixture.py that selects pool MULTIPLI_SQL_POOL's two containers, as the real one does, and
# whose session_server runs the one statement given for the worker and accepts the repository (#1577).
SESSION_FIXTURE = "\n".join((
    "import os",
    "",
    "KINDS = ('worker', 'repository')",
    "",
    "",
    "def selected_servers():",
    "    pool = os.environ['MULTIPLI_SQL_POOL']",
    "    return {kind: {'container': 'multipli-' + pool + '-sql-' + kind, 'pool': pool} for kind in KINDS}",
    "",
    "",
    "def session_server(metadata, entry):",
    "    if entry['container'].endswith('-worker'):",
    "        %s",
    ""))


class SessionPoolTests(unittest.TestCase):
    """sql_checks and session_server (#1577): with MULTIPLI_SQL_POOL a session pool name, the servers are that pool's
    worker and repository containers from sql_fixture.py's selected_servers; each is checked and started like the
    other pools' servers, then passes only when sql_fixture.py's session_server accepts what docker inspect shows."""

    def test_session_pool_checks_its_own_containers(self):
        """Every accepted row of the shared table, and its manifest-port row, which preflight accepts; then the worker,
        the repository and both exited, each started before it is inspected."""
        rows = [(row["name"], row["pool"], row, ()) for row in SESSION_ROWS["accepted"]]
        rows += [(row["name"], row["pool"], row, ()) for row in SESSION_ROWS["refused"]
                 if row["name"] == MANIFEST_PORT_ROW]
        rows += [("the %s exited" % " and ".join(kinds), "a", None, kinds)
                 for kinds in (("worker",), ("repository",), ("worker", "repository"))]
        for name, pool, row, exited in rows:
            with self.subTest(name):
                worker, repository = session_names(pool)
                listing = "%s %s\n%s %s\n" % (repository, "exited" if "repository" in exited else "running",
                                              worker, "exited" if "worker" in exited else "running")
                result, layout = run(session_pool(pool, STATES + listing, row))
                calls = ["docker info"]
                for kind, container in (("worker", worker), ("repository", repository)):
                    calls += [PS, "docker start " + container, PS] if kind in exited else [PS]
                    calls.append(inspect(container))
                sql = session_ok(worker, pool, "worker" in exited) + session_ok(repository, pool,
                                                                                "repository" in exited)
                self.assertEqual((result.code, result.out, result.err),
                                 (0, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls + ["brew --prefix"] + LATER_CALLS)

    def test_session_container_refused(self):
        """Every refused row of the shared table that reaches docker, but its manifest-port row: that kind's line fails
        with sql_fixture.py's refusal and the other passes. A container that isn't listed, or that docker start can't
        start, fails before docker inspect; an exited one that starts is inspected and refused. A copied checkout's
        session_server that refuses with its own text fails with that text, and one that raises another error or
        exits fails naming its type."""
        worker, repository = session_names("a")
        both = STATES + "%s running\n%s running\n" % (repository, worker)
        rows = []
        for row in SESSION_ROWS["refused"]:
            if row["docker"] and row["name"] != MANIFEST_PORT_ROW:
                names = session_names(row["pool"])
                listing = STATES + "%s running\n%s running\n" % (names[1], names[0])
                lines = [session_ok(names[0], row["pool"]), session_ok(names[1], row["pool"])]
                lines[("worker", "repository").index(row["kind"])] = refused_line(running(
                    names[("worker", "repository").index(row["kind"])]))
                rows.append((row["name"], session_pool(row["pool"], listing, row), "".join(lines),
                             ["docker info", PS, inspect(names[0]), PS, inspect(names[1])]))
        rows += [("the worker not listed", session_pool("a", STATES + "%s running\n" % repository),
                  missing_line(worker) + session_ok(repository, "a"), ["docker info", PS, PS, inspect(repository)]),
                 ("another session's worker listed",
                  session_pool("a", STATES + "multipli-b-sql-worker running\n%s running\n" % repository),
                  missing_line(worker) + session_ok(repository, "a"), ["docker info", PS, PS, inspect(repository)]),
                 ("docker start fails", session_pool("a", STATES + "%s running\n%s exited\n" % (repository, worker),
                                                     FAKE_DOCKER_START_EXIT="1"),
                  "FAIL sql %s: the container was exited and docker start exited 1\n" % worker
                  + session_ok(repository, "a"),
                  ["docker info", PS, "docker start " + worker, PS, inspect(repository)]),
                 ("docker inspect finds no such container", session_pool("a", both, {"kind": "worker",
                                                                                     "stdout": "", "exit": 1}),
                  refused_line(running(worker)) + session_ok(repository, "a"),
                  ["docker info", PS, inspect(worker), PS, inspect(repository)]),
                 ("exited, started, then refused",
                  session_pool("a", STATES + "%s running\n%s exited\n" % (repository, worker),
                               {"kind": "worker", "live": {"labels": {"multipli.sql-pool": "b"}}}),
                  refused_line(started(worker)) + session_ok(repository, "a"),
                  ["docker info", PS, "docker start " + worker, PS, inspect(worker), PS, inspect(repository)])]
        rows = [row + ((None, ()),) for row in rows]
        # A copied checkout's session_server that refuses with other text, raises another error or exits (#1577).
        rows += [(name, copied_pool("a", both, statement), "FAIL sql %s: the container is running, but %s\n" % (
                     worker, detail) + session_ok(repository, "a"), ["docker info", PS, PS], COPY)
                 for name, statement, detail in (
                     ("session_server refuses with its own text", "raise ValueError('other text')",
                      "sql_fixture.py refused it: other text"),
                     ("session_server raises another error", "raise RuntimeError('boom')",
                      "sql_fixture.py's session_server failed (RuntimeError)"),
                     ("session_server exits", "raise SystemExit(3)",
                      "sql_fixture.py's session_server failed (SystemExit)"))]
        for name, setup, sql, calls, (command, args) in rows:
            with self.subTest(name):
                result, layout = run(setup, command=command, args=args)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls + ["brew --prefix"] + LATER_CALLS)

    def test_docker_inspect_that_cant_run_fails(self):
        """docker gone from PATH after docker ps (an OSError), and a docker inspect that hangs past sql_fixture.py's
        30-second timeout, each fail that container's line naming the error's type, and the later checks still run."""
        worker, repository = session_names("a")
        both = STATES + "%s running\n%s running\n" % (repository, worker)
        cant = "the container is running, but docker inspect couldn't run (%s)"
        gone = "docker is not on PATH or can't be run"
        rows = (("docker gone", session_pool("a", both, FAKE_DOCKER_VANISH="1"),
                 "FAIL sql %s: %s\nFAIL sql %s: %s\n" % (worker, cant % "FileNotFoundError", repository, gone),
                 ["docker info", PS]),
                ("docker inspect hangs", session_pool("a", both, FAKE_HANG=inspect(worker)),
                 "FAIL sql %s: %s\n" % (worker, cant % "TimeoutExpired") + session_ok(repository, "a"),
                 ["docker info", PS, inspect(worker), PS, inspect(repository)]))
        for name, setup, sql, calls in rows:
            with self.subTest(name):
                result, layout = run(setup, deadline=120)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + sql + jscpd_pass(layout) + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls + ["brew --prefix"] + LATER_CALLS)

    def test_keyboard_interrupt_stops_the_run(self):
        """KeyboardInterrupt (Ctrl-C) is never a failing line (mutation-red, for `except BaseException`): raised by a
        copied checkout's session_server, its selected_servers or its CODEX_SERVERS when read, it stops the run
        (python3 exits by SIGINT, -2) before any later check. Its stderr is Python's traceback, so only its last line
        is compared."""
        rows = (("session_server", "a", SESSION_FIXTURE % "raise KeyboardInterrupt", DOCKER_PASS + "\n",
                 ["docker info", PS]),
                ("selected_servers", "a", SELECTION % "raise KeyboardInterrupt", "", []),
                ("CODEX_SERVERS", "codex", FIXTURE + RAISES % ("KeyboardInterrupt", "CODEX_SERVERS"), "", []))
        worker, repository = session_names("a")
        for name, pool, fixture, out, calls in rows:
            with self.subTest(name):
                def setup(layout, pool=pool, fixture=fixture):
                    checkout(fixture)(layout)
                    containers(STATES + "%s running\n%s running\n" % (repository, worker),
                               MULTIPLI_SQL_POOL=pool)(layout)

                result, layout = run(setup, command=COPY[0], args=COPY[1])
                self.assertEqual((result.code, result.out, result.err.splitlines()[-1:], result.calls),
                                 (-2, out, ["KeyboardInterrupt"], calls))


def put_jscpd(layout, folder):
    """Copy the fake jscpd into <tmp>/<folder>, first on PATH."""
    path = os.path.join(layout.tmp, folder, "jscpd")
    os.makedirs(os.path.dirname(path))
    shutil.copy2(os.path.join(fake_dir, "jscpd"), path)
    layout.env["PATH"] = os.path.dirname(path) + os.pathsep + layout.env["PATH"]


def link_jscpd(layout, target):
    """Make <tmp>/homebrew/bin/jscpd a symbolic link to `target`."""
    os.remove(layout.jscpd)
    os.symlink(target, layout.jscpd)


class HomebrewJscpdTests(unittest.TestCase):
    """jscpd: the jscpd first on PATH, symbolic links followed, is inside the prefix `brew --prefix` prints."""

    def test_other_jscpd_fails(self):
        def other(layout):
            os.makedirs(os.path.join(layout.tmp, "other"))
            shutil.copy2(os.path.join(fake_dir, "jscpd"), os.path.join(layout.tmp, "other", "jscpd"))
            link_jscpd(layout, os.path.join(layout.tmp, "other", "jscpd"))

        rows = (("elsewhere on PATH", lambda layout: put_jscpd(layout, os.path.join("other", "bin")),
                 os.path.join("other", "bin", "jscpd"), os.path.join("other", "bin", "jscpd")),
                ("in a folder whose name starts with the prefix's",
                 lambda layout: put_jscpd(layout, os.path.join("homebrew-other", "bin")),
                 os.path.join("homebrew-other", "bin", "jscpd"), os.path.join("homebrew-other", "bin", "jscpd")),
                ("a link in the prefix to a jscpd outside it", other, os.path.join("homebrew", "bin", "jscpd"),
                 os.path.join("other", "jscpd")))
        for name, setup, found, resolved in rows:
            with self.subTest(name):
                result, layout = run(setup)
                real = os.path.realpath(layout.tmp)
                line = "FAIL jscpd: %s resolves to %s, outside the Homebrew prefix %s" % (
                    os.path.join(layout.tmp, found), os.path.join(real, resolved), os.path.join(real, "homebrew"))
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + SQL_PASS + line + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, CALLS)

    def test_unknown_jscpd_or_prefix_fails(self):
        def env(**values):
            return lambda layout: layout.env.update(values)

        def no_jscpd(layout):
            os.remove(layout.jscpd)

        def no_brew(layout):
            os.remove(os.path.join(layout.bin, "brew"))

        rows = (("jscpd not on PATH", no_jscpd, "jscpd is not on PATH", ["docker info", PS, PS] + LATER_CALLS),
                ("brew missing", no_brew, "brew is not on PATH or can't be run, so %s can't be checked",
                 ["docker info", PS, PS] + LATER_CALLS),
                ("brew --prefix fails", env(FAKE_BREW_EXIT="1"), "brew --prefix exited 1, so %s can't be checked",
                 CALLS),
                ("brew --prefix prints nothing", env(FAKE_BREW_PREFIX=""),
                 "brew --prefix printed no absolute folder, so %s can't be checked", CALLS),
                ("brew --prefix prints a relative folder", env(FAKE_BREW_PREFIX="homebrew"),
                 "brew --prefix printed no absolute folder, so %s can't be checked", CALLS),
                ("brew --prefix prints two lines",
                 lambda layout: layout.env.update(FAKE_BREW_PREFIX=layout.homebrew + "\n" + layout.homebrew),
                 "brew --prefix printed no absolute folder, so %s can't be checked", CALLS))
        for name, setup, detail, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                line = "FAIL jscpd: " + (detail % layout.jscpd if "%s" in detail else detail)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + SQL_PASS + line + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, calls)


WEB_BUNDLED = os.path.join("web", "node_modules", ".bin", "jscpd")
ROOT_BUNDLED = os.path.join("node_modules", ".bin", "jscpd")


def bundle(*relatives, link=False):
    """A setup that puts a file (or, with `link`, a symbolic link to a missing file) at each path in the project."""
    def setup(layout):
        for relative in relatives:
            path = os.path.join(layout.project, relative)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if link:
                os.symlink(os.path.join(layout.tmp, "missing"), path)
            else:
                open(path, "w").close()
    return setup


class BundledJscpdTests(unittest.TestCase):
    """jscpd: no bundled jscpd (web/node_modules/.bin/jscpd or node_modules/.bin/jscpd) is in the project folder."""

    def test_bundled_jscpd_fails(self):
        def other_and_bundled(layout):
            put_jscpd(layout, "other")
            bundle(ROOT_BUNDLED)(layout)

        rows = (("in web", bundle(WEB_BUNDLED), [WEB_BUNDLED], None),
                ("in the project root only", bundle(ROOT_BUNDLED), [ROOT_BUNDLED], None),
                ("a broken link", bundle(WEB_BUNDLED, link=True), [WEB_BUNDLED], None),
                ("both", bundle(WEB_BUNDLED, ROOT_BUNDLED), [WEB_BUNDLED, ROOT_BUNDLED], None),
                ("in the project root, with jscpd outside the prefix", other_and_bundled, [ROOT_BUNDLED], "other"))
        for name, setup, found, other in rows:
            with self.subTest(name):
                result, layout = run(setup)
                problems = []
                if other:
                    real = os.path.realpath(layout.tmp)
                    problems.append("%s resolves to %s, outside the Homebrew prefix %s" % (
                        os.path.join(layout.tmp, other, "jscpd"), os.path.join(real, other, "jscpd"),
                        os.path.join(real, "homebrew")))
                problems.append("bundled jscpd present: " + ", ".join(os.path.join(layout.project, f) for f in found))
                line = "FAIL jscpd: " + "; ".join(problems)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + SQL_PASS + line + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, CALLS)

    def test_unreadable_folder_fails(self):
        def unreadable(relative):
            def setup(layout):
                os.makedirs(os.path.join(layout.project, relative))
                os.chmod(os.path.join(layout.project, relative), 0)
            return setup

        def unreadable_web_and_root_bundled(layout):
            unreadable(os.path.dirname(WEB_BUNDLED))(layout)
            bundle(ROOT_BUNDLED)(layout)

        rows = (("web's .bin", unreadable(os.path.dirname(WEB_BUNDLED)), [WEB_BUNDLED], []),
                ("the root's .bin, after web's is checked", unreadable(os.path.dirname(ROOT_BUNDLED)), [ROOT_BUNDLED],
                 []),
                ("web's .bin, then a bundled jscpd in the root", unreadable_web_and_root_bundled, [WEB_BUNDLED],
                 [ROOT_BUNDLED]))
        for name, setup, unchecked, found in rows:
            with self.subTest(name):
                result, layout = run(setup)
                problems = ["bundled jscpd present: " + os.path.join(layout.project, f) for f in found]
                problems += ["can't check %s: Permission denied" % os.path.join(layout.project, u) for u in unchecked]
                line = "FAIL jscpd: " + "; ".join(problems)
                self.assertEqual((result.code, result.out, result.err),
                                 (2, DOCKER_PASS + "\n" + SQL_PASS + line + "\n" + LATER_PASS, ""))
                self.assertEqual(result.calls, CALLS)

    def test_file_in_place_of_a_folder_is_no_bundled_jscpd(self):
        for relative in ("web", os.path.join("web", "node_modules"), "node_modules"):
            with self.subTest(relative):
                result, layout = run(bundle(relative))
                self.assertEqual((result.code, result.out, result.err),
                                 (0, all_pass(layout), ""))
                self.assertEqual(result.calls, CALLS)


def rewritten(change):
    """A change that writes `change` of gh_gate.py's bytes to the file it is given."""
    def apply(path):
        with open(gate_source, "rb") as f:
            text = f.read()
        with open(path, "wb") as f:
            f.write(change(text))
    return apply


def replaced(make):
    """A change that removes the file it is given and calls `make` on the path."""
    def apply(path):
        os.remove(path)
        make(path)
    return apply


def unreadable(path):
    os.chmod(path, 0)  # TemporaryDirectory's cleanup removes the file whatever its mode


def in_checkout(change):
    """A setup that makes a checkout() of FIXTURE and makes `change` to that checkout's gh_gate.py."""
    def setup(layout):
        checkout(FIXTURE)(layout)
        change(os.path.join(layout.tmp, "checkout", ".claude", "scripts", "gh_gate.py"))
    return setup


def at_install(change):
    """A setup that makes `change` to the installed gate."""
    return lambda layout: change(installed_gate(layout))


def both_missing(layout):
    at_install(os.remove)(layout)
    in_checkout(os.remove)(layout)


INSTALL_NAME, SOURCE_NAME = "~/.local/bin/gh", ".claude/scripts/gh_gate.py"
GATE_DIFFERS = "%s differs from %s" % (INSTALL_NAME, SOURCE_NAME)
# Each way a file can stop being the gate: the row, the change and the line's detail for the file named %s.
GATE_FILE_ROWS = (("the last byte changed", rewritten(lambda text: text[:-1] + bytes([text[-1] ^ 1])), GATE_DIFFERS),
                  ("a byte added", rewritten(lambda text: text + b"\n"), GATE_DIFFERS),
                  ("the last byte removed", rewritten(lambda text: text[:-1]), GATE_DIFFERS),
                  ("empty", rewritten(lambda text: b""), GATE_DIFFERS),
                  ("a line ending changed", rewritten(lambda text: text.replace(b"\n", b"\r\n", 1)), GATE_DIFFERS),
                  ("a byte that isn't UTF-8 added", rewritten(lambda text: text + b"\xff"), GATE_DIFFERS),
                  ("missing", os.remove, "%s is not a file"),
                  ("a folder", replaced(os.mkdir), "%s is not a file"),
                  ("a broken link", replaced(lambda path: os.symlink(path + ".gone", path)), "%s is not a file"),
                  ("a pipe, which must not hold the script", replaced(os.mkfifo), "%s is not a file"),
                  ("mode 000", unreadable, "can't read %s: Permission denied"))


def script_linked_elsewhere(path):
    """preflight.py becomes a link to a copy beside an unchanged gate, and the checkout's gate `path` changes, so only
    the gate in the link's own folder differs."""
    scripts = os.path.dirname(path)
    elsewhere = scripts + "-elsewhere"
    os.mkdir(elsewhere)
    shutil.copy2(path, elsewhere)
    shutil.move(os.path.join(scripts, "preflight.py"), elsewhere)
    os.symlink(os.path.join(elsewhere, "preflight.py"), os.path.join(scripts, "preflight.py"))
    rewritten(lambda text: text + b"\n")(path)


class InstalledGateTests(unittest.TestCase):
    """gh_gate (#1138): the gh gate line passes only when ~/.local/bin/gh, by HOME, has the bytes of the gh_gate.py in
    the checkout holding this script. Each other row is one FAIL line, and every other check still runs. gh_gate runs
    no command and installs nothing, so a run's calls stay CALLS and the installed file stays as the row left it."""

    def assertGateLine(self, setup, detail, **options):
        before = []

        def recorded(layout):
            setup(layout)
            before.append(installed_bytes(layout))

        result, layout = run(recorded, **options)
        self.assertEqual((result.code, result.out, result.err, result.calls, result.gate),
                         (2, DOCKER_PASS + "\n" + SQL_PASS + jscpd_pass(layout) + "\nFAIL gh gate: " + detail + "\n"
                          + MAIN_PASS + STACK_PASS + PLAN_PASS + RUNNERS_PASS, "", CALLS, before[0]))

    def test_installed_file_kinds(self):
        for name, change, detail in GATE_FILE_ROWS:
            with self.subTest(name):
                self.assertGateLine(at_install(change), detail.replace("%s", INSTALL_NAME))

    def test_source_file_kinds(self):
        """The source is the checkout's own: each row changes only that copy, so the installed file is unchanged."""
        rows = GATE_FILE_ROWS + (("preflight.py a link to another folder", script_linked_elsewhere, GATE_DIFFERS),)
        for name, change, detail in rows:
            with self.subTest(name):
                self.assertGateLine(in_checkout(change), detail.replace("%s", SOURCE_NAME),
                                    command=COPY[0], args=COPY[1])

    def test_both_missing_names_the_installed_file(self):
        self.assertGateLine(both_missing, INSTALL_NAME + " is not a file", command=COPY[0], args=COPY[1])


def ran(*names, xcrun=True, cert=True):
    """The calls of a run whose worktree is made and removed and whose runners `names` run, in that order, then the
    certificate test unless `cert` is False; run_githooks.py runs with the real git first on PATH. `xcrun` is whether
    `xcrun --find git` is called."""
    return (RUNNER_CALLS[:2] + (["xcrun --find git"] if xcrun else [])
            + [runner_call(name, REAL_GIT if name == "run_githooks.py" else PATH_GIT) for name in names]
            + ([CERT_CALL] if cert else []) + RUNNER_CALLS[-1:])


EVERY_RUNNER = ("run_githooks.py", "run_check_mirrors.py", "run_state.py")
UNTIL_MAIN = CALLS[:4]  # the docker, sql and jscpd calls, before the main check's
UNTIL_CHECKOUT = UNTIL_MAIN + MAIN_CALLS + STACK_CALLS  # every call before the runners'


def removed(*relatives):
    """A setup that removes each path `relatives` from the fake git's origin/main tree."""
    def setup(layout):
        for relative in relatives:
            os.remove(os.path.join(layout.tree, relative))
    return setup


class RunnerListTests(unittest.TestCase):
    """runner_names: run_githooks.py first, then every other run.py and run_*.py directly in .claude/scripts/tests of
    origin/main's worktree, in name order; no other file, and none of .claude/hooks/tests, is run. Given
    .claude/hooks/tests (for run-checks), it lists that folder's runners the same way, with no run_githooks.py first."""

    def test_only_script_runners_run_in_order(self):
        def others(layout):
            for relative in (os.path.join(".claude", "hooks", "tests", "run.py"),
                             os.path.join(".claude", "hooks", "tests", "run_session_state.py"),
                             os.path.join(TESTS, "run_notes.txt"), os.path.join(TESTS, "helper_run_x.py"),
                             os.path.join(TESTS, "runall.py"), os.path.join(TESTS, "run_x.pyc"),
                             os.path.join(TESTS, "fake-tools", "run_tool.py"), os.path.join(".claude", "scripts",
                                                                                           "run_top.py")):
                put_runner(layout, relative)
            # The live checkout's runners (QA's F2): only the worktree's may run.
            for name in EVERY_RUNNER + ("run_live_only.py",):
                put_runner(layout, os.path.join(TESTS, name), root=layout.project)

        result, layout = run(others)
        self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                         (0, all_pass(layout), "", CALLS, []))

    def test_runner_folder_kinds(self):
        """The tests folder of origin/main a link to a folder is accepted as that folder; missing, a file, or a broken
        link, it holds no runner, so only the run_githooks.py line fails, naming that path."""
        def tests(layout):
            return os.path.join(layout.tree, TESTS)

        def missing(layout):
            shutil.rmtree(tests(layout))

        def regular_file(layout):
            missing(layout)
            open(tests(layout), "w").close()

        def broken_link(layout):
            missing(layout)
            os.symlink(os.path.join(layout.tmp, "gone"), tests(layout))

        def linked_folder(layout):
            os.rename(tests(layout), os.path.join(layout.tmp, "real-tests"))
            os.symlink(os.path.join(layout.tmp, "real-tests"), tests(layout))

        no_runner = (2, runner_line("run_githooks.py", "%s is not a file" % os.path.join(TESTS, "run_githooks.py"),
                                    "FAIL") + CERT_PASS, ran(xcrun=False))
        rows = (("missing", missing) + no_runner, ("a regular file", regular_file) + no_runner,
                ("a broken link", broken_link) + no_runner,
                ("a link to a folder", linked_folder, 0, RUNNERS_PASS, RUNNER_CALLS))
        for name, setup, code, lines, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (code, checks_pass(layout) + lines, "", UNTIL_CHECKOUT + calls, []))

    def test_hooks_folder_listed_without_hook_runner(self):
        """Called in-process on preflight.py beside the script under test, for a tree whose .claude/hooks/tests holds
        run.py, two run_*.py and files that aren't runners: run.py first (sorted() puts "." before "_"), no
        run_githooks.py, and no runall.py, run_x.pyc, other file or runner in a subfolder."""
        path = os.path.join(os.path.dirname(script), "preflight.py")
        spec = importlib.util.spec_from_file_location("preflight", path)
        preflight = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(preflight)
        hooks = os.path.join(".claude", "hooks", "tests")
        with tempfile.TemporaryDirectory(prefix="preflight-tests-") as tmp:
            for name in ("run_shell.py", "run.py", "run_board.py", "runall.py", "run_x.pyc", "run_notes.txt",
                         "helper_run_x.py", os.path.join("lib", "run_deep.py")):
                put_runner(None, os.path.join(hooks, name), root=tmp)
            self.assertEqual(preflight.runner_names(tmp, hooks), ["run.py", "run_board.py", "run_shell.py"])


class TrainRunnerInputTests(unittest.TestCase):
    def test_train_exemption_and_promotion_runners_are_registered(self):
        path = os.path.join(os.path.dirname(script), "preflight.py")
        spec = importlib.util.spec_from_file_location("preflight", path)
        preflight = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(preflight)
        expected = {
            ".claude/scripts/tests/run_train_exemption_boundary.py": (".github/skills",),
            ".claude/scripts/tests/run_train_exemption_flow.py": ("wiki",),
            ".process/scripts/tests/run_train_promote.py": (),
        }
        self.assertEqual(expected, {runner: preflight.RUNNER_INPUTS.get(runner) for runner in expected})


class RunnerTests(unittest.TestCase):
    """run_runner: each runner runs from the worktree with python3 -I -B and its output discarded; one line each, a
    failing runner fails its line and the run (exit 2), and the later runners still run."""

    def test_failing_runner_fails(self):
        def ending(name, text):
            return lambda layout: put_runner(layout, os.path.join(TESTS, name), text)

        rows = (("run_githooks.py exits 1", "run_githooks.py", "sys.exit(1)\n", "exited 1", EVERY_RUNNER),
                ("an earlier runner exits 1", "run_check_mirrors.py", "sys.exit(1)\n", "exited 1", EVERY_RUNNER),
                ("the last runner exits 3", "run_state.py", "sys.exit(3)\n", "exited 3", EVERY_RUNNER),
                ("a runner raises", "run_check_mirrors.py", "raise RuntimeError('boom')\n", "exited 1", EVERY_RUNNER),
                ("a runner is killed", "run_check_mirrors.py", "import signal\nos.kill(os.getpid(), signal.SIGKILL)\n",
                 "exited -9", EVERY_RUNNER),
                ("a runner prints output that isn't UTF-8", "run_check_mirrors.py",
                 "sys.stdout.flush()\nsys.stdout.buffer.write(b'\\xff')\n", "printed output that can't be decoded",
                 EVERY_RUNNER))
        for name, failing, text, detail, names in rows:
            with self.subTest(name):
                result, layout = run(ending(failing, text))
                lines = "".join(runner_line(runner, detail, "FAIL") if runner == failing else runner_line(runner)
                                for runner in EVERY_RUNNER) + CERT_PASS
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (2, checks_pass(layout) + lines, "", UNTIL_CHECKOUT + ran(*names), []))

    def test_runner_file_kinds(self):
        """A runner that isn't a file (missing, a folder or a broken link) fails its line, naming its path, and isn't
        run; a link to a file is run as that file, and a link to an unreadable one fails when python3 can't open it."""
        hooks = os.path.join(TESTS, "run_githooks.py")

        def folder(layout):
            removed(hooks)(layout)
            os.makedirs(os.path.join(layout.tree, hooks))

        def broken_link(layout):
            removed(hooks)(layout)
            os.symlink(os.path.join(layout.tmp, "gone.py"), os.path.join(layout.tree, hooks))

        def folder_named_like_a_runner(layout):
            os.makedirs(os.path.join(layout.tree, TESTS, "run_x.py"))

        def linked(mode):
            def setup(layout):
                target = os.path.join(layout.tmp, "elsewhere.py")
                with open(target, "w") as f:
                    f.write(STUB + "sys.exit(0)\n")
                os.chmod(target, mode)
                removed(os.path.join(TESTS, "run_state.py"))(layout)
                os.symlink(target, os.path.join(layout.tree, TESTS, "run_state.py"))
            return setup

        not_a_file = runner_line("run_githooks.py", "%s is not a file" % hooks, "FAIL")
        others = runner_line("run_check_mirrors.py") + runner_line("run_state.py") + CERT_PASS
        rows = (("run_githooks.py missing", removed(hooks), 2, not_a_file + others,
                 ran("run_check_mirrors.py", "run_state.py", xcrun=False)),
                ("run_githooks.py a folder", folder, 2, not_a_file + others,
                 ran("run_check_mirrors.py", "run_state.py", xcrun=False)),
                ("run_githooks.py a broken link", broken_link, 2, not_a_file + others,
                 ran("run_check_mirrors.py", "run_state.py", xcrun=False)),
                ("a folder named run_x.py", folder_named_like_a_runner, 2,
                 "".join(runner_line(runner) for runner in EVERY_RUNNER)
                 + runner_line("run_x.py", "%s is not a file" % os.path.join(TESTS, "run_x.py"), "FAIL") + CERT_PASS,
                 ran(*EVERY_RUNNER)),
                ("run_state.py a link to a file", linked(0o644), 0, RUNNERS_PASS, ran(*EVERY_RUNNER)),
                ("run_state.py a link to an unreadable file", linked(0), 2,
                 runner_line("run_githooks.py") + runner_line("run_check_mirrors.py")
                 + runner_line("run_state.py", "exited 2", "FAIL") + CERT_PASS,
                 ran("run_githooks.py", "run_check_mirrors.py")))
        for name, setup, code, lines, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (code, checks_pass(layout) + lines, "", UNTIL_CHECKOUT + calls, []))


class RealGitTests(unittest.TestCase):
    """real_git_first: run_githooks.py runs with the folder `xcrun --find git` prints first on PATH (every run's calls
    show its git); when xcrun can't give one, its line fails, it isn't run and the other runners still run."""

    def test_unusable_xcrun_fails(self):
        def env(**values):
            return lambda layout: layout.env.update(values)

        def no_xcrun(layout):
            """No xcrun anywhere on PATH, as on Linux; preflight.sh still finds dirname."""
            os.remove(os.path.join(layout.bin, "xcrun"))
            os.makedirs(os.path.join(layout.tmp, "system"))
            os.symlink("/usr/bin/dirname", os.path.join(layout.tmp, "system", "dirname"))
            layout.env["PATH"] = os.pathsep.join([layout.bin, os.path.dirname(layout.jscpd),
                                                  os.path.join(layout.tmp, "system"), "/bin"])

        cant_run = "xcrun is not on PATH or can't be run"
        no_path = "xcrun --find git printed no absolute path"
        rows = (("xcrun missing", no_xcrun, cant_run, False), ("xcrun exits 127", env(FAKE_XCRUN_EXIT="127"), cant_run,
                                                               True),
                ("xcrun exits 1", env(FAKE_XCRUN_EXIT="1"), "xcrun --find exited 1", True),
                ("xcrun prints nothing", env(FAKE_XCRUN_GIT=""), no_path, True),
                ("xcrun prints a relative path", env(FAKE_XCRUN_GIT="bin/git"), no_path, True),
                ("xcrun prints two lines", env(FAKE_XCRUN_GIT="/usr/bin/git\n/usr/bin/git"), no_path, True))
        for name, setup, reason, xcrun in rows:
            with self.subTest(name):
                result, layout = run(setup)
                lines = (runner_line("run_githooks.py", reason + ", so the real git can't be put first on PATH", "FAIL")
                         + runner_line("run_check_mirrors.py") + runner_line("run_state.py") + CERT_PASS)
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (2, checks_pass(layout) + lines, "",
                                  UNTIL_CHECKOUT + ran("run_check_mirrors.py", "run_state.py", xcrun=xcrun), []))


class CertificateTests(unittest.TestCase):
    """certificate_test: after the runners, origin/main's LocalDevelopmentHttpTests (ruling N4) runs with one plain
    `dotnet test -m:1` call that counts no matching test as an error; any other outcome than exit 0 fails its line and
    the run (exit 2), and the worktree is still removed. A failure that prints the sandbox's keychain error names that
    cause and the plain command to run instead."""

    def test_failing_test_fails(self):
        def env(**values):
            return lambda layout: layout.env.update(values)

        def spaced_project(layout):
            os.makedirs(os.path.join(layout.tmp, "my project"))
            layout.env.update(CLAUDE_PROJECT_DIR=os.path.join(layout.tmp, "my project"), FAKE_DOTNET_OUTPUT="keychain")

        def sandboxed(word):
            """The keychain failure's detail (ruling N-A (c)): the plain command, naming the project folder's test
            project as the shell word `word(layout)`; the filter is quoted, since zsh can read its ~ as a pattern."""
            return lambda layout: ("dotnet test can't reach the keychain inside the sandbox; run it as a plain "
                                   "command: dotnet test -m:1 %s --filter 'FullyQualifiedName~Api.Common.Tests."
                                   "Services.LocalDevelopmentHttpTests.' -- RunConfiguration.TreatNoTestsAsError=true"
                                   % word(layout))

        decode = ("%s printed output that can't be decoded: 'utf-8' codec can't decode byte 0xff in position 13: "
                  "invalid start byte" % CERT_CALL)
        rows = (("a test fails", env(FAKE_DOTNET_EXIT="1"), "dotnet test exited 1"),
                ("no test matches the filter", env(FAKE_DOTNET_MATCHES="0"), "dotnet test exited 1"),
                ("dotnet is killed", env(FAKE_DOTNET_KILLED="1"), "dotnet test exited -9"),
                ("output not UTF-8", env(FAKE_DOTNET_OUTPUT="binary"), decode),
                ("another keychain error (QA's F1)", env(FAKE_DOTNET_OUTPUT="keychain-item"), "dotnet test exited 1"),
                ("the keychain can't be found", env(FAKE_DOTNET_OUTPUT="keychain"),
                 sandboxed(lambda layout: os.path.join(layout.project, CERT_PROJECT))),
                ("the keychain can't be found, in a project folder with a space", spaced_project,
                 sandboxed(lambda layout: "'%s'" % os.path.join(layout.tmp, "my project", CERT_PROJECT))))
        for name, setup, detail in rows:
            with self.subTest(name):
                result, layout = run(setup)
                detail = detail(layout) if callable(detail) else detail
                lines = "".join(runner_line(runner) for runner in EVERY_RUNNER) + cert_line(detail, "FAIL")
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (2, checks_pass(layout) + lines, "", UNTIL_CHECKOUT + ran(*EVERY_RUNNER), []))
        with self.subTest("the keychain text in a run that exits 0 is no failure"):
            result, layout = run(env(FAKE_DOTNET_OUTPUT="keychain", FAKE_DOTNET_EXIT="0"))
            self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                             (0, all_pass(layout), "", CALLS, []))

    def test_unusable_dotnet_fails(self):
        def missing(layout):
            os.remove(os.path.join(layout.bin, "dotnet"))

        def not_executable(layout):
            missing(layout)
            with open(os.path.join(layout.bin, "dotnet"), "w") as f:
                f.write("#!/bin/sh\nexit 0\n")

        def shim(layout):
            missing(layout)
            with open(os.path.join(layout.bin, "dotnet"), "w") as f:
                f.write("#!/bin/sh\nprintf 'dotnet %s\\n' \"$*\" >> \"$FAKE_TOOLS_LOG\"\nexit 127\n")
            os.chmod(os.path.join(layout.bin, "dotnet"), 0o755)

        rows = (("missing", missing, ran(*EVERY_RUNNER, cert=False)),
                ("not executable", not_executable, ran(*EVERY_RUNNER, cert=False)),
                ("a shim that exits 127", shim, ran(*EVERY_RUNNER)))
        for name, setup, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                lines = ("".join(runner_line(runner) for runner in EVERY_RUNNER)
                         + cert_line("dotnet is not on PATH or can't be run", "FAIL"))
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (2, checks_pass(layout) + lines, "", UNTIL_CHECKOUT + calls, []))

    def test_project_file_kinds(self):
        """A project that isn't a file (missing, a folder or a broken link) fails its line, naming its path, and
        dotnet isn't run; a link to a file, or a project folder that is a link to a folder, is run as that path, and
        a link to an unreadable file fails when dotnet can't load it."""
        def project(layout):
            return os.path.join(layout.tree, CERT_PROJECT)

        def folder(layout):
            os.remove(project(layout))
            os.makedirs(project(layout))

        def broken_link(layout):
            os.remove(project(layout))
            os.symlink(os.path.join(layout.tmp, "gone.csproj"), project(layout))

        def linked_file(mode):
            # The fake git's copy keeps a link as a link, so its target's mode is what dotnet meets.
            def setup(layout):
                os.rename(project(layout), os.path.join(layout.tmp, "elsewhere.csproj"))
                os.chmod(os.path.join(layout.tmp, "elsewhere.csproj"), mode)
                os.symlink(os.path.join(layout.tmp, "elsewhere.csproj"), project(layout))
            return setup

        def linked_folder(layout):
            os.rename(os.path.dirname(project(layout)), os.path.join(layout.tmp, "real-project"))
            os.symlink(os.path.join(layout.tmp, "real-project"), os.path.dirname(project(layout)))

        runner_lines = "".join(runner_line(runner) for runner in EVERY_RUNNER)
        not_a_file = (2, runner_lines + cert_line("%s is not a file" % CERT_PROJECT, "FAIL"),
                      ran(*EVERY_RUNNER, cert=False))
        rows = (("missing", lambda layout: os.remove(project(layout))) + not_a_file, ("a folder", folder) + not_a_file,
                ("a broken link", broken_link) + not_a_file,
                ("a link to a file", linked_file(0o644), 0, RUNNERS_PASS, ran(*EVERY_RUNNER)),
                ("its folder a link to a folder", linked_folder, 0, RUNNERS_PASS, ran(*EVERY_RUNNER)),
                ("a link to an unreadable file", linked_file(0), 2,
                 runner_lines + cert_line("dotnet test exited 1", "FAIL"), ran(*EVERY_RUNNER)))
        for name, setup, code, lines, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (code, checks_pass(layout) + lines, "", UNTIL_CHECKOUT + calls, []))


# Another commit, and the short form the main line names.
OTHER, OTHER_SHORT = "fedcba9876543210fedcba9876543210fedcba98", "fedcba9"
DIFFER = ("FAIL main: main %s differs from origin/main %s; don't run gh stack rebase or gh stack sync until they "
          "match\n")
# The main check's exit paths, each (name, the fake git's env, the main line, the main check's calls). On each one the
# runners still run on origin/main as the fake git names it after the fetch (SHA).
MAIN_ROWS = (("the fetch moves origin/main to main's commit", dict(FAKE_GIT_SHA=OTHER, FAKE_GIT_FETCHED=SHA),
              MAIN_PASS, MAIN_CALLS),
             ("a tag named main names another commit (ruling Q1)", dict(FAKE_GIT_TAG_SHA=OTHER), MAIN_PASS,
              MAIN_CALLS),
             ("a tag named origin/main names another commit", dict(FAKE_GIT_ORIGIN_TAG_SHA=OTHER), MAIN_PASS,
              MAIN_CALLS),
             ("they differ", dict(FAKE_GIT_MAIN_SHA=OTHER), DIFFER % (OTHER_SHORT, SHORT), MAIN_CALLS),
             ("they differ only after the short commit", dict(FAKE_GIT_MAIN_SHA=SHORT + "f" * 33),
              DIFFER % (SHORT, SHORT), MAIN_CALLS),
             ("the fetch moves origin/main away from main's commit",
              dict(FAKE_GIT_MAIN_SHA=OTHER, FAKE_GIT_SHA=OTHER, FAKE_GIT_FETCHED=SHA), DIFFER % (OTHER_SHORT, SHORT),
              MAIN_CALLS),
             ("the fetch fails", dict(FAKE_GIT_FETCH_EXIT="128"), "FAIL main: git fetch origin main exited 128\n",
              [FETCH]),
             ("git can't run the fetch", dict(FAKE_GIT_FETCH_EXIT="127"),
              "FAIL main: git is not on PATH or can't be run\n", [FETCH]),
             ("git rev-parse main exits 1", dict(FAKE_GIT_MAIN_EXIT="1", FAKE_GIT_MAIN_SHA=""),
              "FAIL main: can't read main: git rev-parse exited 1\n", MAIN_CALLS[:2]),
             ("git can't run rev-parse main", dict(FAKE_GIT_MAIN_EXIT="127"),
              "FAIL main: can't read main: git is not on PATH or can't be run\n", MAIN_CALLS[:2]),
             ("main prints a short name", dict(FAKE_GIT_MAIN_SHA=SHORT),
              "FAIL main: can't read main: git rev-parse printed no commit for main\n", MAIN_CALLS[:2]))


class MainTests(unittest.TestCase):
    """main_branch (#399; rulings R1 to R4): the one `git fetch --quiet origin main` runs first, after the jscpd line,
    then main's and origin/main's commits are compared; the main line passes only when they are the same commit, and
    any failure is one FAIL main line, after which every other check still runs. Neither main nor any branch is ever
    changed, and Ctrl-C during the fetch stops the run."""

    def test_main_line_outcomes(self):
        """The fetch's result decides the comparison: in the two "the fetch moves origin/main" rows main and
        origin/main name different commits only before it. Main is the branch, never a tag named main, and origin/main
        the remote-tracking ref, never a tag named origin/main, for the main line and the runners' worktree alike.
        Each row's exact call list is the forbidden-write check (domain-rule-testing step 8) on that exit path."""
        for name, env, line, calls in MAIN_ROWS:
            with self.subTest(name):
                result, layout = run(lambda layout: layout.env.update(env))
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (2 if line.startswith("FAIL") else 0,
                                  before_main(layout) + line + STACK_PASS + PLAN_PASS + RUNNERS_PASS, "",
                                  UNTIL_MAIN + calls + STACK_CALLS + RUNNER_CALLS, []))

    def test_interrupted_fetch_stops(self):
        """Ctrl-C (SIGINT to the preflight) during the fetch stops the run (by SIGINT, -2) with no later call; no
        worktree is made yet, so none is left. Its stderr is Python's traceback, so only its last line is compared.
        Its exact call list is the forbidden-write check (domain-rule-testing step 8) on this exit path."""
        result, layout = run(lambda layout: layout.env.update(FAKE_GIT_FETCH_INTERRUPT="1"))
        self.assertEqual((result.code, result.out, result.err.splitlines()[-1:], result.calls, result.left),
                         (-2, before_main(layout), ["KeyboardInterrupt"], UNTIL_MAIN + [FETCH], []))


class OriginMainTests(unittest.TestCase):
    """commit_of: the commit the remote-tracking refs/remotes/origin/main names after the main check's fetch, from git
    rev-parse; when it can't be read, the main line fails naming origin/main, then the stack-top line, without calling
    gh, then one FAIL runners line, and no worktree is made and no runner runs."""

    def test_unreadable_origin_main_fails(self):
        """Each row's exact call list is the forbidden-write check (domain-rule-testing step 8) on this exit path."""
        def env(**values):
            return lambda layout: layout.env.update(values)

        no_commit = "git rev-parse printed no commit for origin/main"
        rows = (("git rev-parse exits 1", env(FAKE_GIT_REV_PARSE_EXIT="1", FAKE_GIT_SHA=""), "git rev-parse exited 1"),
                ("git can't be run", env(FAKE_GIT_REV_PARSE_EXIT="127"), "git is not on PATH or can't be run"),
                ("it prints nothing", env(FAKE_GIT_SHA=""), no_commit),
                ("it prints a short name", env(FAKE_GIT_SHA=SHORT), no_commit),
                ("it prints 39 digits", env(FAKE_GIT_SHA=SHA[:-1]), no_commit),
                ("it prints 41 digits", env(FAKE_GIT_SHA=SHA + "0"), no_commit),
                ("it prints capitals", env(FAKE_GIT_SHA=SHA.upper()), no_commit),
                ("it prints a branch name", env(FAKE_GIT_SHA="origin/main"), no_commit),
                ("it prints two lines", env(FAKE_GIT_SHA=SHA + "\n" + SHA), no_commit))
        for name, setup, reason in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (2, before_main(layout) + "FAIL main: can't read origin/main: %s\n" % reason
                                  + "FAIL stack top: can't read origin/main: %s\n" % reason
                                  + PLAN_PASS + "FAIL runners: can't read origin/main: %s\n" % reason, "",
                                  UNTIL_MAIN + MAIN_CALLS + [REV_PARSE, REV_PARSE], []))

    def test_sha256_name_accepted(self):
        sha256 = SHA + "0123456789abcdef01234567"
        result, layout = run(lambda layout: layout.env.update(FAKE_GIT_SHA=sha256, FAKE_GIT_MAIN_SHA=sha256))
        self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                         (0, all_pass(layout), "", [GIT + " worktree add --detach <worktree> " + sha256 if call ==
                                                    RUNNER_CALLS[1] else call for call in CALLS], []))


BEHIND = GIT + " log --oneline --no-merges %s..refs/remotes/origin/main" % TOP
AHEAD = GIT + " log --oneline --no-merges refs/remotes/origin/main..%s" % TOP
STAT = GIT + " diff --stat %s refs/remotes/origin/main" % TOP
LISTED = STACK_CALLS + [BEHIND, AHEAD, STAT]  # the calls of a stack top that differs
DIFFERS = ("FAIL stack top: origin/main %s differs from #11's head %s, the top of #9's merge %s\n"
           % (SHORT, TOP_SHORT, MERGE_SHORT))
ON_MAIN, IN_TOP = ("  commits on origin/main that aren't in #11's head:\n",
                   "  commits in #11's head that aren't on origin/main:\n")
STAT_LABEL = "  git diff --stat %s origin/main:\n" % TOP_SHORT
STAT_TEXT = " a.txt | 2 +-\n 1 file changed, 1 insertion(+), 1 deletion(-)\n"
STAT_LINES = STAT_LABEL + "     a.txt | 2 +-\n     1 file changed, 1 insertion(+), 1 deletion(-)\n"
# The env of a top whose tree differs from origin/main's: one commit on each side and a stat.
DIFFER_ENV = dict(FAKE_GIT_DIFF_EXIT="1", FAKE_GIT_BEHIND="c0ffee1 On main only\nc0ffee2 Also on main\n",
                  FAKE_GIT_AHEAD="beef001 In the top only\n", FAKE_GIT_STAT=STAT_TEXT)


def stack_run(prs=None, **env):
    """Run with gh listing `prs` (a list, dumped as JSON, or the text gh prints) and the fakes' `env`."""
    def setup(layout):
        if prs is not None:
            layout.env["FAKE_GH_PRS"] = prs if isinstance(prs, str) else json.dumps(prs)
        layout.env.update(env)
    return run(setup)


def stack_expect(test, result, layout, line, calls, code=None):
    """Assert the run's whole output, with `line` (the stack-top lines) after the main line, and its exact calls,
    `calls` being the stack-top check's. The call list is the forbidden-call check (domain-rule-testing step 8): no
    fetch beyond the main check's, and no gh call beyond the one gh pr list, on that exit path."""
    if code is None:
        code = 0 if line.startswith("PASS") else 2
    test.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                     (code, before_main(layout) + MAIN_PASS + line + PLAN_PASS + RUNNERS_PASS, "",
                      UNTIL_MAIN + MAIN_CALLS + calls + RUNNER_CALLS, []))


class StackTopTests(unittest.TestCase):
    """stack_top (#400; ruling Q9, S1 as revised, S2 to S4): after the main line, one gh pr list of the last 100
    merged PRs; the PR into main merged last gives the merge commit, and the PR merged last in that merge commit is
    the stack top. The line passes when git diff --quiet finds its head's tree and origin/main's the same; otherwise
    it fails listing the commits on each side and the diff stat. Times are compared as instants, never by list
    order."""

    def test_stack_top_outcomes(self):
        single = pr(13, "main", TOP, "2026-11-04T04:00:00Z", "7" * 40)
        top, others = STACK[3], STACK[:3] + STACK[4:]
        # String order puts #10 last ("05" after "03"), but at 02:00Z it was merged before the top.
        offset = [dict(row, mergedAt="2026-11-04T05:00:00+03:00") if row["number"] == 10 else row for row in STACK]
        rows = (("today's shape: only the bottom PR is into main", STACK, {}, STACK_PASS, STACK_CALLS),
                ("a single-PR merge into main is its own top", STACK[:2] + [single] + STACK[2:], {},
                 "PASS stack top: origin/main matches #13's head %s\n" % TOP_SHORT, STACK_CALLS),
                ("the top listed first", [top] + others, {}, STACK_PASS, STACK_CALLS),
                ("the top listed last", others + [top], {}, STACK_PASS, STACK_CALLS),
                ("the last merge into main listed before the older one", [STACK[4]] + STACK[:4], {}, STACK_PASS,
                 STACK_CALLS),
                ("times compared as instants, not as text", offset, {}, STACK_PASS, STACK_CALLS),
                ("JSON with CRLF line endings", json.dumps(STACK, indent=1).replace("\n", "\r\n"), {}, STACK_PASS,
                 STACK_CALLS),
                ("it differs, with commits on each side", None, DIFFER_ENV,
                 DIFFERS + ON_MAIN + "    c0ffee1 On main only\n    c0ffee2 Also on main\n" + IN_TOP
                 + "    beef001 In the top only\n" + STAT_LINES, LISTED),
                ("it differs, with no commit on origin/main only", None, dict(DIFFER_ENV, FAKE_GIT_BEHIND=""),
                 DIFFERS + ON_MAIN + "    none\n" + IN_TOP + "    beef001 In the top only\n" + STAT_LINES, LISTED),
                ("it differs, with no commit in the top only", None, dict(DIFFER_ENV, FAKE_GIT_AHEAD=""),
                 DIFFERS + ON_MAIN + "    c0ffee1 On main only\n    c0ffee2 Also on main\n" + IN_TOP + "    none\n"
                 + STAT_LINES, LISTED),
                ("it differs, with an empty stat", None, dict(DIFFER_ENV, FAKE_GIT_STAT=""),
                 DIFFERS + ON_MAIN + "    c0ffee1 On main only\n    c0ffee2 Also on main\n" + IN_TOP
                 + "    beef001 In the top only\n" + STAT_LABEL + "    none\n", LISTED))
        for name, prs, env, line, calls in rows:
            with self.subTest(name):
                result, layout = stack_run(prs, **env)
                stack_expect(self, result, layout, line, calls)

    def test_interrupted_gh_stops(self):
        """Ctrl-C (SIGINT to the preflight) during gh pr list stops the run (by SIGINT, -2) with no later call."""
        result, layout = stack_run(FAKE_GH_INTERRUPT="1")
        self.assertEqual((result.code, result.out, result.err.splitlines()[-1:], result.calls, result.left),
                         (-2, before_main(layout) + MAIN_PASS, ["KeyboardInterrupt"],
                          UNTIL_MAIN + MAIN_CALLS + [REV_PARSE, GH_CALL], []))


MISSING = object()  # a field left out of a row


def changed(field, value):
    """STACK with #8's `field` (not the top's, and not the last row) set to `value`, or removed when it is MISSING."""
    rows = [dict(row) for row in STACK]
    if value is MISSING:
        del rows[2][field]
    else:
        rows[2][field] = value
    return rows


class StackTopFailureTests(unittest.TestCase):
    """stack_top (S5): when gh, its JSON or git can't give the answer, the line fails naming the cause, and the
    runners still run."""

    def test_gh_failures(self):
        def gh_path(layout):
            return os.path.join(layout.bin, "gh")

        def missing(layout):
            os.remove(gh_path(layout))

        def not_executable(layout):
            missing(layout)
            open(gh_path(layout), "w").close()

        cant_run = "FAIL stack top: gh is not on PATH or can't be run\n"
        rows = (("missing", missing, cant_run, [REV_PARSE]), ("not executable", not_executable, cant_run, [REV_PARSE]),
                ("a shim that exits 127", lambda layout: layout.env.update(FAKE_GH_EXIT="127"), cant_run,
                 [REV_PARSE, GH_CALL]),
                ("exits 1", lambda layout: layout.env.update(FAKE_GH_EXIT="1"),
                 "FAIL stack top: gh pr list exited 1\n", [REV_PARSE, GH_CALL]),
                ("prints output that isn't UTF-8", lambda layout: layout.env.update(FAKE_GH_PRS="\udcff"),
                 "FAIL stack top: %s printed output that can't be decoded: 'utf-8' codec can't decode byte 0xff in "
                 "position 0: invalid start byte\n" % GH_CALL, [REV_PARSE, GH_CALL]))
        for name, setup, line, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                stack_expect(self, result, layout, line, calls)

    def test_wrong_shape_fails(self):
        """Every row is checked, not only those the choice reads: each bad field is #8's, a row that isn't chosen."""
        not_json, not_list = "gh pr list printed output that isn't JSON", "gh pr list printed JSON that isn't a list"
        no_main = "gh pr list listed no PR merged into main"
        not_object = "gh pr list printed a row that isn't an object"
        rows = [("not JSON", "{", not_json), ("empty", "", not_json), ("null", "null", not_list),
                ("0", "0", not_list), ("a string", '"text"', not_list), ("an object", "{}", not_list),
                ("an empty list", "[]", no_main),
                ("no PR into main", [row for row in STACK if row["baseRefName"] != "main"], no_main),
                ("a row that is 0", STACK[:2] + [0] + STACK[2:], not_object),
                ("a row that is null", STACK[:2] + [None] + STACK[2:], not_object),
                ("a row that is a list", STACK[:2] + [[]] + STACK[2:], not_object)]
        for field in ("number", "baseRefName", "headRefOid", "mergedAt", "mergeCommit"):
            for kind, value in (("missing", MISSING), ("null", None), ("a list", [])):
                rows.append(("%s %s" % (field, kind), changed(field, value),
                             "gh pr list printed a PR with no valid %s" % field))
        bad = (("number", True), ("number", "8"), ("number", 0), ("number", 8.0), ("baseRefName", ""),
               ("baseRefName", 0), ("headRefOid", OLD[:7]), ("headRefOid", "A" * 40), ("headRefOid", OLD + "3"),
               ("headRefOid", OLD + "\n"), ("mergedAt", "yesterday"), ("mergedAt", "2026-11-03"),
               ("mergedAt", "2026-11-03T07:00:30"), ("mergedAt", ""), ("mergedAt", "2026-11-03T07:00:30Z\n"),
               ("mergedAt", "2026-11-03T07:00:30Z0"), ("mergeCommit", {}), ("mergeCommit", "x"),
               ("mergeCommit", {"oid": None}), ("mergeCommit", {"oid": OLD_MERGE[:7]}),
               ("mergeCommit", {"oid": "B" * 40}), ("mergeCommit", {"oid": OLD_MERGE + "4"}),
               ("mergeCommit", {"oid": OLD_MERGE + "\n"}))
        for field, value in bad:
            rows.append(("%s %r" % (field, value), changed(field, value),
                         "gh pr list printed a PR with no valid %s" % field))
        rows.append(("two merges into main last at once",
                     STACK + [pr(13, "main", "8" * 40, "2026-11-04T03:37:55Z", "7" * 40)],
                     "#9 and #13 were both merged last, at 2026-11-04T03:37:55Z, so the last merge into main is "
                     "unknown"))
        rows.append(("two PRs of the merge last at once",
                     [dict(row, mergedAt="2026-11-04T03:38:01Z") if row["number"] == 10 else row for row in STACK],
                     "#10 and #11 were both merged last, at 2026-11-04T03:38:01Z, so the top of #9's merge %s is "
                     "unknown" % MERGE_SHORT))
        for name, prs, reason in rows:
            with self.subTest(name):
                result, layout = stack_run(prs)
                stack_expect(self, result, layout, "FAIL stack top: %s\n" % reason, [REV_PARSE, GH_CALL])

    def test_git_failures(self):
        top = "#11's head %s, the top of #9's merge %s" % (TOP_SHORT, MERGE_SHORT)
        cant_run = "git is not on PATH or can't be run"
        rows = (("the top isn't fetched", dict(FAKE_GIT_TOP_EXIT="1"),
                 "can't read %s: git rev-parse exited 1; run git fetch to get it" % top, STACK_CALLS[:3]),
                ("git can't read the top", dict(FAKE_GIT_TOP_EXIT="127"), "can't read %s: %s" % (top, cant_run),
                 STACK_CALLS[:3]),
                ("git diff --quiet exits 128", dict(FAKE_GIT_DIFF_EXIT="128"), "git diff exited 128", STACK_CALLS),
                ("git can't run git diff --quiet", dict(FAKE_GIT_DIFF_EXIT="127"), cant_run, STACK_CALLS),
                ("git log exits 128", dict(DIFFER_ENV, FAKE_GIT_LOG_EXIT="128"), "git log exited 128",
                 STACK_CALLS + [BEHIND]),
                ("git diff --stat exits 128", dict(DIFFER_ENV, FAKE_GIT_STAT_EXIT="128"), "git diff exited 128",
                 LISTED))
        for name, env, reason, calls in rows:
            with self.subTest(name):
                result, layout = stack_run(**env)
                stack_expect(self, result, layout, "FAIL stack top: %s\n" % reason, calls)


class ReportTests(unittest.TestCase):
    """report: each line is written out as its check ends, so a runner that runs for minutes shows the lines before
    it."""

    def test_lines_show_before_later_runners_end(self):
        """preflight.sh's stdout is a file; run_check_mirrors.py, the second runner, logs how many lines it holds."""
        def seen(layout):
            layout.env["PREFLIGHT_OUT"] = os.path.join(layout.tmp, "out")
            put_runner(layout, os.path.join(TESTS, "run_check_mirrors.py"),
                       "with open(os.environ['PREFLIGHT_OUT']) as f, open(os.environ['FAKE_TOOLS_LOG'], 'a') as log:\n"
                       "    log.write('seen %d lines\\n' % len(f.read().splitlines()))\n")

        result, layout = run(seen, command="/bin/sh", args=("-c", 'exec "$0" > "$PREFLIGHT_OUT"', script))
        calls = ran(*EVERY_RUNNER)
        calls.insert(5, "seen 9 lines")  # docker, two sql, jscpd, gh gate, main, stack top, plan and run_githooks.py
        self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                         (0, "", "", UNTIL_CHECKOUT + calls, []))


class WorktreeTests(unittest.TestCase):
    """worktree: a detached worktree of that commit, made with git worktree add in a new folder in TMPDIR, named by
    its resolved path, and removed with git worktree remove --force however the runs end; when it can't be made, one
    FAIL runners line and no runner runs; when it can't be removed, a FAIL worktree line naming the folder."""

    def test_worktree_not_made_fails(self):
        def tmpdir(layout):
            return layout.env["TMPDIR"]

        def missing(layout):
            os.rmdir(tmpdir(layout))

        def regular_file(layout):
            missing(layout)
            open(tmpdir(layout), "w").close()

        def broken_link(layout):
            missing(layout)
            os.symlink(os.path.join(layout.tmp, "gone"), tmpdir(layout))

        def not_writable(layout):
            # TemporaryDirectory's cleanup restores the mode before it deletes the folder.
            os.chmod(tmpdir(layout), 0)

        def cant_make(reason):
            return lambda layout: "FAIL runners: can't make a folder in %s: %s\n" % (tmpdir(layout), reason)

        def not_absolute(value):
            def setup(layout):
                if value is None:
                    del layout.env["TMPDIR"]
                else:
                    layout.env["TMPDIR"] = value
            return setup, 2, (lambda layout: "FAIL runners: TMPDIR is not an absolute folder (%r)\n" % value)

        def add_fails_leaving_a_file(layout):
            layout.env.update(FAKE_GIT_ADD_EXIT="128", FAKE_GIT_ADD_LEAVES="1")

        def linked_add_fails_leaving_a_file(layout):
            link_tmpdir(layout)
            add_fails_leaving_a_file(layout)

        add = RUNNER_CALLS[:2]
        leaves = (2, lambda layout: "FAIL runners: git worktree add exited 128, and <worktree> can't be removed: "
                  "Directory not empty\n", add, ["<worktree>"])
        rows = (("TMPDIR unset",) + not_absolute(None) + ([REV_PARSE], []),
                ("TMPDIR empty",) + not_absolute("") + ([REV_PARSE], []),
                ("TMPDIR relative",) + not_absolute("tmpdir") + ([REV_PARSE], []),
                ("TMPDIR missing", missing, 2, cant_make("No such file or directory"), [REV_PARSE], None),
                ("TMPDIR a regular file", regular_file, 2, cant_make("Not a directory"), [REV_PARSE], None),
                ("TMPDIR a broken link", broken_link, 2, cant_make("No such file or directory"), [REV_PARSE], None),
                ("TMPDIR mode 000", not_writable, 2, cant_make("Permission denied"), [REV_PARSE], None),
                ("git worktree add fails", lambda layout: layout.env.update(FAKE_GIT_ADD_EXIT="128"), 2,
                 lambda layout: "FAIL runners: git worktree add exited 128\n", add, []),
                ("git worktree add fails and leaves a file", add_fails_leaving_a_file) + leaves,
                ("git worktree add fails and leaves a file, TMPDIR a link to a folder",
                 linked_add_fails_leaving_a_file) + leaves,
                ("TMPDIR a link to a folder", link_tmpdir, 0, lambda layout: RUNNERS_PASS, RUNNER_CALLS, []),
                ("TMPDIR ending in /, as macOS sets it",
                 lambda layout: layout.env.update(TMPDIR=layout.env["TMPDIR"] + "/"), 0, lambda layout: RUNNERS_PASS,
                 RUNNER_CALLS, []))
        for name, setup, code, lines, calls, left in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err, result.calls),
                                 (code, checks_pass(layout) + lines(layout), "", UNTIL_CHECKOUT + calls))
                self.assertEqual(None if result.left is None else [worktree_names(layout, os.path.join(
                    tmpdir_of(layout), entry)) for entry in result.left], left)

    def test_worktree_remove_fails(self):
        def remove_exits(exit_code):
            return lambda layout: layout.env.update(FAKE_GIT_REMOVE_EXIT=exit_code)

        def target_closed(layout):
            # The last runner makes TMPDIR's target unsearchable, so the fake git can't resolve TMPDIR, and it removes
            # only a folder in TMPDIR as written; the certificate test's project can't be reached either.
            link_tmpdir(layout)
            put_runner(layout, os.path.join(TESTS, "run_state.py"),
                       "os.chmod(os.path.join(os.path.dirname(os.environ['FAKE_TOOLS_LOG']), 'real-tmpdir'), 0o600)\n")

        runners = "".join(runner_line(runner) for runner in EVERY_RUNNER)
        rows = (("1", remove_exits("1"), RUNNERS_PASS, "git worktree remove exited 1", CALLS),
                ("127", remove_exits("127"), RUNNERS_PASS, "git is not on PATH or can't be run", CALLS),
                ("TMPDIR a link whose folder can't be entered", target_closed,
                 runners + cert_line("%s is not a file" % CERT_PROJECT, "FAIL"), "git worktree remove exited 4",
                 [call for call in CALLS if call != CERT_CALL]))
        for name, setup, lines, reason, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                remains = "FAIL worktree: %s, so <worktree> remains\n" % reason
                self.assertEqual((result.code, result.out, result.err, result.calls, len(result.left)),
                                 (2, checks_pass(layout) + lines + remains, "", calls, 1))

    def test_interrupted_run_removes_worktree(self):
        """Ctrl-C (SIGINT to the preflight) while a runner runs, while the certificate test runs, or while git worktree
        add runs (QA's F1, after it has checked out the files): the worktree is still removed, and the run stops (by
        SIGINT, -2) with no later call. Its stderr is Python's traceback, so only its last line is compared."""
        def interrupt(layout):
            put_runner(layout, os.path.join(TESTS, "run_check_mirrors.py"),
                       "import signal, time\nos.kill(os.getppid(), signal.SIGINT)\ntime.sleep(30)\n")

        # The worktree may still be locked ("initializing") after an interrupted add, so that remove forces twice.
        remove_locked = [GIT + " worktree remove --force --force <worktree>"]

        def linked_early_interrupt(layout):
            link_tmpdir(layout)
            layout.env.update(FAKE_GIT_ADD_INTERRUPT="early")

        rows = (("during a runner", interrupt, runner_line("run_githooks.py"),
                 ran("run_githooks.py", "run_check_mirrors.py", cert=False)),
                ("during the certificate test", lambda layout: layout.env.update(FAKE_DOTNET_INTERRUPT="1"),
                 "".join(runner_line(runner) for runner in EVERY_RUNNER), ran(*EVERY_RUNNER)),
                ("during git worktree add", lambda layout: layout.env.update(FAKE_GIT_ADD_INTERRUPT="1"), "",
                 RUNNER_CALLS[:2] + remove_locked),
                ("during git worktree add, leaving the worktree locked (QA's F4)",
                 lambda layout: layout.env.update(FAKE_GIT_ADD_INTERRUPT="1", FAKE_GIT_ADD_LOCKS="1"), "",
                 RUNNER_CALLS[:2] + remove_locked),
                ("during git worktree add, before any file, and git worktree remove fails",
                 lambda layout: layout.env.update(FAKE_GIT_ADD_INTERRUPT="early", FAKE_GIT_REMOVE_EXIT="128"), "",
                 RUNNER_CALLS[:2] + remove_locked),
                ("during git worktree add, before any file, TMPDIR a link to a folder", linked_early_interrupt, "",
                 RUNNER_CALLS[:2] + remove_locked))
        for name, setup, lines, calls in rows:
            with self.subTest(name):
                result, layout = run(setup)
                self.assertEqual((result.code, result.out, result.err.splitlines()[-1:], result.calls, result.left),
                                 (-2, checks_pass(layout) + lines, ["KeyboardInterrupt"], UNTIL_CHECKOUT + calls, []))


class FakeGitRemoveTests(unittest.TestCase):
    """The fake git's worktree remove (#445): it deletes only a folder in TMPDIR, so a folder named through a '..'
    segment, or through a link in TMPDIR to a folder outside it, is refused with exit 4 and nothing is deleted."""

    def test_folder_outside_tmpdir_refused(self):
        refused = (4, "fake git: refusing to delete a folder outside TMPDIR\n", True)
        # Each row: name, the link made in <tmp>/tmpdir (name, target) or None, the folder named, the folder holding
        # the file f, and the exit code, stderr and whether f is kept. TMPDIR is <tmp>/tmpdir, which holds w9.
        rows = (("in TMPDIR", None, "tmpdir/w10", "tmpdir/w10", 0, "", False),
                ("in TMPDIR, ending in /", None, "tmpdir/w10/", "tmpdir/w10", 0, "", False),
                ("in TMPDIR, after //", None, "tmpdir//w10", "tmpdir/w10", 0, "", False),
                ("in TMPDIR, after /./", None, "tmpdir/./w10", "tmpdir/w10", 0, "", False),
                ("TMPDIR followed by //", None, "tmpdir//", "tmpdir/w10") + refused,
                ("a link in TMPDIR to TMPDIR, followed by /", ("l", "tmpdir"), "tmpdir/l/", "tmpdir/w10") + refused,
                ("TMPDIR/.", None, "tmpdir/.", "tmpdir/w10") + refused,
                ("TMPDIR/./", None, "tmpdir/./", "tmpdir/w10") + refused,
                ("in TMPDIR, ending in /./", None, "tmpdir/w10/./", "tmpdir/w10") + refused,
                ("in TMPDIR, named .w10", None, "tmpdir/.w10", "tmpdir/.w10", 0, "", False),
                ("past a broken link in TMPDIR, which rm can't reach either", ("gone", "missing"), "tmpdir/gone/w10",
                 "tmpdir/w10", 0, "", True),
                ("a '..' segment out of TMPDIR (QA ac037fb9)", None, "tmpdir/../other/w10", "other/w10") + refused,
                ("a '..' segment that stays in TMPDIR", None, "tmpdir/w9/../w10", "tmpdir/w10") + refused,
                ("ending in /..", None, "tmpdir/w10/..", "tmpdir/w10") + refused,
                ("a link in TMPDIR to a folder outside", ("link", "other"), "tmpdir/link/w10", "other/w10") + refused,
                ("a link in TMPDIR to a folder whose name starts with TMPDIR's (QA a6c3eca6 F1)", ("l", "tmpdir2"),
                 "tmpdir/l/w", "tmpdir2/w") + refused,
                ("a file through a link in TMPDIR to a folder outside (QA a6c3eca6 F2)", ("l", "other"), "tmpdir/l/f",
                 "other") + refused,
                ("ending in / after a link to a folder outside", ("w10", "other/w10"), "tmpdir/w10/", "other/w10")
                + refused)
        for name, link, folder, target, code, err, kept in rows:
            def setup(layout):
                os.makedirs(os.path.join(layout.tmp, target))
                open(os.path.join(layout.tmp, target, "f"), "w").close()
                os.makedirs(os.path.join(layout.tmp, "tmpdir", "w9"))
                if link:
                    os.symlink(os.path.join(layout.tmp, link[1]), os.path.join(layout.tmp, "tmpdir", link[0]))
                layout.env.update(FOLDER=os.path.join(layout.tmp, folder), KEPT=os.path.join(layout.tmp, target, "f"))

            with self.subTest(name):
                # run() deletes <tmp> before it returns, so the shell prints "kept" while f is still there.
                result, _ = run(setup, command="/bin/sh", args=(
                    "-c", '"$0" -c core.fsmonitor=false worktree remove --force "$FOLDER"; code=$?; '
                    'if [ -e "$KEPT" ]; then echo kept; fi; exit $code', os.path.join(fake_dir, "git")))
                self.assertEqual((result.code, result.out, result.err, result.calls),
                                 (code, "kept\n" if kept else "", err,
                                  [GIT + " worktree remove --force <tmp>/" + folder]))


# The rulings' test timeouts (#429, ruling 1, and LONG_TIMEOUT, ruling 1 of 11:08:41 EST): preflight.py runs
# in-process with TIMEOUT shortened to SHORT_TIMEOUT and LONG_TIMEOUT, the runners' and the certificate test's, to
# SHORT_LONG_TIMEOUT, from the folder holding the script; each fake call that hangs sleeps 30 seconds, and each such
# run is stopped after 20.
SHORT_TIMEOUT, SHORT_LONG_TIMEOUT = 2, 3
SHORTENED = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport preflight\npreflight.TIMEOUT = %d\n"
             "preflight.LONG_TIMEOUT = %d\nsys.exit(preflight.main(sys.argv[2:]))\n"
             % (SHORT_TIMEOUT, SHORT_LONG_TIMEOUT))
# A runner that logs how it was run, as STUB, then hangs (fake-tools/hang).
HANGING_RUNNER = "os.execv(os.environ['FAKE_HANG_SCRIPT'], ['hang'])\n"
# The call that runs run_state.py, as its timeout line names it, and the two runner lines before it.
HUNG_RUNNER_CALL = "%s -I -B <worktree>/%s/run_state.py" % (sys.executable, TESTS)
FIRST_RUNNERS_PASS = runner_line("run_githooks.py") + runner_line("run_check_mirrors.py")


def run_shortened(setup, **options):
    """run() of preflight.py with TIMEOUT and LONG_TIMEOUT shortened, stopped after 20 seconds."""
    return run(setup, command=sys.executable, args=("-I", "-B", "-c", SHORTENED, os.path.dirname(script)),
               deadline=20, **options)


def hang(call, mode=""):
    """A setup that makes the fake `call` hang (fake-tools/hang) as `mode` says."""
    return lambda layout: layout.env.update(FAKE_HANG=call, FAKE_HANG_MODE=mode)


def timed_out(call, seconds=SHORT_TIMEOUT):
    return "%s timed out after %d seconds" % (call, seconds)


def alive(pids, deadline=5):
    """The processes of `pids` still running after `deadline` seconds; a killed process that its new parent hasn't
    reaped yet still answers, so each is polled until it is gone or the deadline passes."""
    end = time.monotonic() + deadline
    left = list(pids)
    while left and time.monotonic() < end:
        time.sleep(0.05)
        left = [pid for pid in left if not gone(pid)]
    return left


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


WORKER_EXITED = "%s running\n%s exited\n" % (REPOSITORY, WORKER) + OTHERS


class CommandTimeoutTests(unittest.TestCase):
    """state.run with preflight's TIMEOUT (#429; rulings 1 to 4): each command preflight runs has stdin from /dev/null
    and runs in its own process group. One that runs longer than TIMEOUT (LONG_TIMEOUT for the runners and the
    certificate test) has its whole group killed and reaped, so no process of it is left, and fails its check with one
    FAIL line naming the command; the later checks still run, and the exit is 2. Ctrl-C while one runs kills its group
    too."""

    def test_hung_command_fails(self):
        """Each run returns within its 20-second deadline, before the fake's 30-second sleep ends, and no process of
        the hung call survives it."""
        rows = (("docker info", hang("docker info"),
                 lambda layout: "FAIL docker: %s\n" % timed_out("docker info") + SQL_PASS + jscpd_pass(layout) + "\n"
                 + LATER_PASS, CALLS, 2),
                ("docker ps", hang(PS),
                 lambda layout: DOCKER_PASS + "\n" + sql_fail(timed_out(PS)) + jscpd_pass(layout) + "\n" + LATER_PASS,
                 CALLS, 4),
                ("docker start", lambda layout: (containers(WORKER_EXITED)(layout),
                                                 hang("docker start " + WORKER)(layout)),
                 lambda layout: DOCKER_PASS + "\n" + "FAIL sql %s: %s\n" % (WORKER, timed_out("docker start " + WORKER))
                 + running(REPOSITORY) + jscpd_pass(layout) + "\n" + LATER_PASS,
                 ["docker info", PS, "docker start " + WORKER, PS, "brew --prefix"] + LATER_CALLS, 2),
                ("git diff, called directly", hang(STACK_DIFF),
                 lambda layout: before_main(layout) + MAIN_PASS + "FAIL stack top: %s\n" % timed_out(STACK_DIFF)
                 + PLAN_PASS + RUNNERS_PASS, CALLS, 2),
                ("a runner, with LONG_TIMEOUT",
                 lambda layout: put_runner(layout, os.path.join(TESTS, "run_state.py"), HANGING_RUNNER),
                 lambda layout: checks_pass(layout) + FIRST_RUNNERS_PASS
                 + runner_line("run_state.py", timed_out(HUNG_RUNNER_CALL, SHORT_LONG_TIMEOUT), "FAIL") + CERT_PASS,
                 CALLS, 2),
                ("the certificate test, with LONG_TIMEOUT", hang("dotnet test"),
                 lambda layout: checks_pass(layout) + FIRST_RUNNERS_PASS + runner_line("run_state.py")
                 + cert_line(timed_out(CERT_CALL, SHORT_LONG_TIMEOUT), "FAIL"), CALLS, 2))
        for name, setup, out, calls, processes in rows:
            with self.subTest(name):
                result, layout = run_shortened(setup)
                self.assertEqual((result.code, result.out, result.err, result.calls, result.left),
                                 (2, out(layout), "", calls, []))
                self.assertEqual((len(result.hung), alive(result.hung)), (processes, []))

    def test_hung_command_detached_child_fails(self):
        """A hung call whose own process has exited, with a child in a session of its own holding its stdout: that
        child is out of the group, so it is left (and killed here), but the check still fails as for any timeout."""
        result, layout = run_shortened(hang("docker info", "detach"))
        self.addCleanup(os.kill, result.hung[-1], signal.SIGKILL)
        self.assertEqual((result.code, result.out, result.err, result.calls),
                         (2, "FAIL docker: %s\n" % timed_out("docker info") + SQL_PASS + jscpd_pass(layout) + "\n"
                          + LATER_PASS, "", CALLS))
        self.assertEqual(alive(result.hung[:1]), [])

    def test_interrupted_command_leaves_no_process(self):
        """Ctrl-C (SIGINT to the preflight) while docker info hangs stops the run (by SIGINT, -2) with no later call
        and no process of docker info left."""
        result, _ = run_shortened(hang("docker info", "interrupt"))
        self.assertEqual((result.code, result.out, result.err.splitlines()[-1:], result.calls),
                         (-2, "", ["KeyboardInterrupt"], ["docker info"]))
        self.assertEqual((len(result.hung), alive(result.hung)), (2, []))


# Codex F1 (#429, architect 11:10:18 EST): a git that runs the real git, then, after a `worktree add`, sleeps 30
# seconds, so the add has made and registered the worktree when TIMEOUT stops it.
SLOW_ADD_GIT = ('#!/bin/sh\n"$REAL_GIT" "$@"\ncode=$?\nif [ "$3 $4" = "worktree add" ]; then\n  sleep 30\nfi\n'
                'exit $code\n')
# preflight.worktree() of the commit argv[2], in-process on the preflight.py in the folder argv[1], with TIMEOUT
# shortened to SHORT_TIMEOUT; it prints "made" inside the block, or "FAIL <failure>".
MAKE_WORKTREE = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport preflight, state\npreflight.TIMEOUT = %d\n"
                 "try:\n    with preflight.worktree(sys.argv[2], lambda *line: print(*line)):\n        print('made')\n"
                 "except state.Failure as error:\n    print('FAIL', error)\n" % SHORT_TIMEOUT)


class WorktreeTimeoutTests(unittest.TestCase):
    """worktree (Codex F1): a `git worktree add` that runs past TIMEOUT after it has made and registered the worktree
    gets the cleanup a stopped add gets, so its folder is gone and git worktree list doesn't list it."""

    def test_timed_out_add_is_removed(self):
        """Real git (xcrun's), in a scratch repository with one commit and a file, behind SLOW_ADD_GIT."""
        real = subprocess.run(["xcrun", "--find", "git"], capture_output=True, text=True, timeout=30).stdout.strip()
        with tempfile.TemporaryDirectory(prefix="preflight-tests-") as linked_tmp:
            tmp = os.path.realpath(linked_tmp)
            repo, folder, tmpdir = (os.path.join(tmp, name) for name in ("repo", "bin", "tmpdir"))
            for path in (repo, folder, tmpdir):
                os.makedirs(path)
            env = {"PATH": os.pathsep.join([folder, "/usr/bin", "/bin"]), "HOME": tmp, "REAL_GIT": real,
                   "CLAUDE_PROJECT_DIR": repo, "TMPDIR": tmpdir, "GIT_CONFIG_NOSYSTEM": "1"}
            with open(os.path.join(repo, "a.txt"), "w") as f:
                f.write("a\n")
            identity = ["-c", "user.name=Preflight Test", "-c", "user.email=preflight@example.com"]
            for args in (["init", "-q"], ["add", "a.txt"], identity + ["commit", "-q", "-m", "base"]):
                subprocess.run([real, "-C", repo] + args, env=env, check=True, capture_output=True, timeout=30)
            sha = subprocess.run([real, "-C", repo, "rev-parse", "HEAD"], env=env, check=True, capture_output=True,
                                 text=True, timeout=30).stdout.strip()
            with open(os.path.join(folder, "git"), "w") as f:
                f.write(SLOW_ADD_GIT)
            os.chmod(os.path.join(folder, "git"), 0o755)
            done = subprocess.run([sys.executable, "-I", "-B", "-c", MAKE_WORKTREE, os.path.dirname(script), sha],
                                  env=env, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
            listed = subprocess.run([real, "-C", repo, "worktree", "list", "--porcelain"], env=env, check=True,
                                    capture_output=True, text=True, timeout=30).stdout
            left = sorted(os.listdir(tmpdir))
        self.assertEqual((done.returncode, done.stderr, left), (0, "", []))
        self.assertRegex(done.stdout, r"\AFAIL git -c core\.fsmonitor=false worktree add --detach "
                         r"%s/multipli-preflight-[^/\s]+ %s timed out after %d seconds\n\Z"
                         % (re.escape(tmpdir), sha, SHORT_TIMEOUT))
        self.assertEqual([line for line in listed.splitlines() if line.startswith("worktree ")],
                         ["worktree " + repo])


class CommandStdinTests(unittest.TestCase):
    """state.run with preflight's TIMEOUT (#429): a command preflight runs has stdin from /dev/null, whatever the
    preflight's own stdin is."""

    def test_reading_command_sees_end_of_file(self):
        """A docker info that reads its stdin to the end, with the preflight's stdin a pipe that is never closed,
        sees end-of-file at once and passes."""
        held, writer = os.pipe()
        try:
            result, layout = run_shortened(lambda layout: layout.env.update(FAKE_READ_STDIN="1"), stdin=held)
        finally:
            os.close(held)
            os.close(writer)
        self.assertEqual((result.code, result.out, result.err, result.calls), (0, all_pass(layout), "", CALLS))


def task_worktree(change=None):
    """A run() `setup`: the project folder is the worktree of task #3 (plans.Worktree, on the task's branch, with an
    approved record), the plan check's and the gate's git calls reach the real git, and `change(world)` is applied."""
    def setup(layout):
        world = plans.Worktree.at(layout.project)
        world.issue_file(os.path.join(layout.tmp, "issue.json"))
        layout.env["PLAN_REAL_GIT"] = shutil.which("git")
        if change:
            change(world)
    return setup


def plan_lines(result):
    """The PASS and FAIL lines of the plan check."""
    return [line for line in result.out.splitlines() if line.startswith(("PASS plan:", "FAIL plan:"))]


class PlanCase(unittest.TestCase):
    def record_of(self, layout):
        return os.path.join(layout.project, ".process-records", "plans", plans.TASK_BRANCH + ".json")

    def assertPlan(self, result, layout, lines, code):
        """The plan check's lines (<record> is the record's path) and the exit code; the other checks pass."""
        self.assertEqual([line.replace("<record>", self.record_of(layout)) for line in lines], plan_lines(result),
                         result.out)
        self.assertEqual((code, ""), (result.code, result.err), result.out)

    def assertRefused(self, change, line, *args):
        result, layout = run(task_worktree(change), args=args)
        self.assertPlan(result, layout, ["FAIL plan: " + line], 2)

    def assertCriterionRefused(self, criterion, *args):
        for name, (change, line) in plans.REFUSED[criterion].items():
            with self.subTest(name, args=args):
                self.assertRefused(change, line, *args)


class PlanApprovalTests(PlanCase):
    """plan (#2321 criteria 1 and 2): a task's worktree needs a Codex-approved plan record, found from --task, the
    issue branch or a differing plan record, and checked by plan-review's gate; the line is the gate's, unchanged."""

    def test_an_approved_record_on_the_issue_branch_passes_and_names_the_version(self):
        result, layout = run(task_worktree())
        self.assertPlan(result, layout, ["PASS plan: #3 version 1 approved"], 0)
        self.assertEqual(result.calls, CALLS)

    def test_a_worktree_that_is_no_tasks_passes_with_no_task(self):
        result, layout = run()
        self.assertEqual(([PLAN_PASS.strip()], 0), (plan_lines(result), result.code))
        self.assertEqual(result.calls, CALLS)

    def test_each_missing_step_is_named(self):
        self.assertCriterionRefused(1)
        self.assertCriterionRefused(1, "--task", "3")

    def test_the_plan_check_runs_after_the_stack_top_and_before_the_runners(self):
        result, layout = run(task_worktree(plans.edits(plans.review_as("rejected"))))
        lines = result.out.splitlines()
        names = [line.split(":")[0] for line in lines]
        self.assertEqual(names.index("PASS stack top") + 1, names.index("FAIL plan"))
        self.assertEqual(names.index("FAIL plan") + 1, names.index("PASS runner run_githooks.py"))


class PlanChangeTests(PlanCase):
    """plan (#2321 criteria 3 and 4): a plan changed after its approval, and a finding no approved plan covers, are
    refused as the gate refuses them."""

    def test_a_new_version_that_is_not_approved_is_refused(self):
        for name, (change, _) in plans.REFUSED[3].items():
            with self.subTest(name):
                self.assertRefused(change, plans.MISSING + "recorded Director recovery decision "
                                   "(version 2 changed the plan after version 1 was approved)")

    def test_an_approved_new_version_passes_and_names_it(self):
        result, layout = run(task_worktree(plans.edits(plans.next_version("approved"))))
        self.assertPlan(result, layout, ["PASS plan: #3 version 2 approved"], 0)

    def test_finding_timing_preserves_approved_scope_for_each_kind(self):
        for kind in plans.KINDS:
            with self.subTest(kind=kind):
                finding = plans.with_finding(kind)
                result, layout = run(task_worktree(plans.edits(finding)))
                self.assertPlan(result, layout, ["PASS plan: #3 version 1 approved"], 0)

                def before_approval(record):
                    finding(record)
                    record["findings"][0]["afterVersion"] = 0

                self.assertRefused(plans.edits(before_approval), plans.MISSING + "plan the "+kind+
                                   " finding F1 and get Codex approval (approved version 1 has no ## Finding F1 section)")


class PlanDiffTests(PlanCase):
    """plan (#2321 criterion 5): a diff outside the approved scope, or with no conformance review, is refused."""

    def test_the_diff_is_refused(self):
        self.assertCriterionRefused(5)


class PlanMatchTests(PlanCase):
    """plan (#2321 criterion 6): the task's identity is --task, else the issue branch, else the plan records that differ
    from origin/main; a worktree on another branch, the base branch or a detached head is refused as not matching."""

    def test_with_task_each_other_branch_head_and_issue_is_refused(self):
        self.assertCriterionRefused(6, "--task", "3")

    def test_without_task_the_differing_record_is_found_on_the_base_branch_and_a_detached_head(self):
        for name in ("the base branch", "a detached head", "a record for another issue"):
            change, line = plans.REFUSED[6][name]
            with self.subTest(name):
                self.assertRefused(change, line)

    def test_without_task_another_issues_branch_is_that_issues_task(self):
        change, _ = plans.REFUSED[6]["another issue's branch"]
        result, layout = run(task_worktree(change))
        self.assertPlan(result, layout, ["FAIL plan: plan-review: no approved plan for issue 9: missing step: craft a "
                                         "plan and submit it (no record at %s)" % os.path.join(
                                             layout.project, ".process-records", "plans", "issue-9-the-task.json")], 2)

    def test_a_deleted_or_malformed_record_is_found_by_its_name_on_a_detached_head_and_on_the_base_branch(self):
        def committed(world):
            world.git("add", "-f", world.record_file)
            world.git("commit", "-q", "-m", "record")
            world.git("update-ref", "refs/remotes/origin/main", "HEAD")

        def deleted(world):
            world.drop()

        def malformed(world):
            world.raw("not json")

        for place in (plans.switched("checkout", "-q", "--detach"), plans.switched("checkout", "-q", "trunk")):
            for name, damage, line in (
                    ("deleted", deleted, plans.MISSING + "craft a plan and submit it (no record at <record>)"),
                    ("malformed", malformed, plans.UNREADABLE_PREFIX)):
                with self.subTest(name):
                    def change(world, place=place, damage=damage):
                        place(world)
                        committed(world)
                        damage(world)
                    result, layout = run(task_worktree(change))
                    lines = plan_lines(result)
                    self.assertEqual(1, len(lines), result.out)
                    self.assertEqual(2, result.code)
                    self.assertTrue(lines[0].replace(self.record_of(layout), "<record>").startswith(
                        "FAIL plan: " + line), lines)

    def test_a_file_that_is_not_a_plan_records_name_in_the_plans_folder_is_refused_naming_it(self):
        change = plans.switched("checkout", "-q", "--detach")

        def notes(world):
            change(world)
            world.write(".process-records/plans/notes.json", "{}\n")
        result, layout = run(task_worktree(notes))
        self.assertEqual(["FAIL plan: .process-records/plans/notes.json is not a plan record name"], plan_lines(result))
        self.assertEqual(2, result.code)

    def test_a_git_call_that_fails_while_finding_the_task_is_a_failure_naming_it(self):
        def no_origin(world):
            world.git("checkout", "-q", "--detach")
            world.git("update-ref", "-d", "refs/remotes/origin/main")
        result, layout = run(task_worktree(no_origin))
        lines = plan_lines(result)
        self.assertEqual(1, len(lines), result.out)
        self.assertTrue(lines[0].startswith("FAIL plan: git merge-base HEAD refs/remotes/origin/main exited"), lines)
        self.assertEqual(2, result.code)


class PlanMalformedTests(PlanCase):
    """plan (#2321 criterion 7): a record that is unreadable or malformed is refused naming its path and the problem."""

    def test_a_malformed_record_is_refused_naming_the_path_and_the_problem(self):
        self.assertCriterionRefused(7)

    def test_an_unreadable_record_is_refused_naming_the_path(self):
        for name, change in plans.UNREADABLE.items():
            with self.subTest(name):
                result, layout = run(task_worktree(change), args=("--task", "3"))
                lines = plan_lines(result)
                self.assertEqual(1, len(lines), result.out)
                self.assertTrue(lines[0].replace(self.record_of(layout), "<record>").startswith(
                    "FAIL plan: " + plans.UNREADABLE_PREFIX), lines)
                self.assertEqual(2, result.code)

    def test_a_gate_that_fails_prints_its_own_line_unchanged(self):
        result, layout = run(task_worktree(plans.switched("update-ref", "-d", "refs/remotes/origin/main")),
                             args=("--task", "3"))
        lines = plan_lines(result)
        self.assertEqual(1, len(lines), result.out)
        self.assertTrue(lines[0].startswith("FAIL plan: plan-review: git merge-base HEAD failed"), lines)
        self.assertNotIn("gate for #3", lines[0])
        self.assertEqual(2, result.code)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
