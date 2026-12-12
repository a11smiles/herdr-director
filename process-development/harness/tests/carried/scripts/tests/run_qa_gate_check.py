"""Tests for ../qa-gate-check and ../qa-gate-check.py. Each test copies qa-gate-check.py and its wrapper into
.process/scripts/ of a fresh temporary checkout beside a synthetic .process/project.json and a fake delivery check, and
runs it with a fake gh and git first on PATH. The fakes answer from a JSON state file the test writes, and log each
call; nothing reaches GitHub or a real repository. The fake git show prints the checkout's own project.json.

RefLockTests instead run the gate against real repositories through /usr/bin/git, with #2809's probe fixture: a bare
remote, a clone holding the gate, a pusher that moves main, and only a fake gh beside them on PATH. Each runs the gate
under both /usr/bin/python3 and /opt/homebrew/bin/python3, and fails as incomplete when either is missing.

SIGINT, SIGTERM or SIGHUP stops this runner after the check that's running ends (it is in this process group, so it
got the signal too), removes every test's temporary folder and exits 128 + the signal's number.

Usage: python3 -I -B run_qa_gate_check.py
"""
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
sys.dont_write_bytecode = True
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
made = []  # every test's temporary folder, removed again before a stopped run exits
stopped = []  # the stop signals that have arrived


def stop(number, frame):
    stopped.append(number)


def go_on():
    """Ends the run, through unittest, once a stop signal has arrived."""
    if stopped:
        raise KeyboardInterrupt
SCRIPT = os.path.join(here, "..", "qa-gate-check.py")
WRAPPER = os.path.join(here, "..", "qa-gate-check")
HEAD = "0123456789abcdef0123456789abcdef01234567"
STALE = "fedcba9876543210fedcba9876543210fedcba98"
SLUG = "example-owner/example-repo"
LOCAL = os.sep.join(["", "Users", "someone", "run.log"])  # a local path, built so this file holds none
PROJECT = {"name": "synthetic", "owners": {}, "labels": {}, "repository": {"host": "github", "slug": SLUG,
                                                                         "defaultBranch": "trunk"},
           "tracker": {"completion": {"status": "Complete", "finished": ["Complete", "Ready", "Done"]}},
           "matrix": [{"id": "unit", "command": ["true"]}, {"id": "lint", "command": ["true"]}],
           "gate": [{"id": "build", "command": ["true"]}]}
NEEDS_GATE = ("needs QA: G3, G4, G5, G6, G7, G9, G10, G11, G14, G15, G16 (secrets and private data), G21, G22, G23, "
              + "G24, G25, G26, G27, G28, G30")
NEEDS = [NEEDS_GATE, "needs QA (definition of complete): 1, 3, 5, 10 (documentation written)"]
USAGE = "usage: qa-gate-check <pr number> [--no-delivery-check] [--red <red sha> -- <test-command>...]"
TABLE = ["| Row | Command | Head | Exit | Summary | Result |", "| --- | --- | --- | --- | --- | --- |"]
FAKE_GH = r'''
import json, os, re, sys
state = json.load(open(os.environ["FAKE_STATE"]))
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(["gh"] + sys.argv[1:]) + "\n")
args = sys.argv[1:]
def answer(key, value):
    if key + "_exit" in state:
        sys.stderr.write(state.get(key + "_error", "fake gh failed") + "\n")
        sys.exit(state[key + "_exit"])
    print(json.dumps(value))
if args[:2] == ["pr", "view"]:
    answer("view", state.get("final_view",state["view"]) if args[-1] == "headRefOid,body" else state["view"])
elif args[:2] == ["repo", "view"]:
    answer("repo", {"nameWithOwner": "other-owner/other-repo", "defaultBranchRef": {"name": "trunk"}})
elif args[:2] == ["pr", "checks"]:
    if "checks_exit" in state:
        answer("checks", None)
    if not state["checks"]:
        sys.stderr.write("no checks reported on the 'x' branch\n")
        sys.exit(1)
    print(json.dumps(state["checks"]))
    buckets = [c["bucket"] for c in state["checks"]]
    sys.exit(1 if "fail" in buckets else 8 if "pending" in buckets else 0)  # gh's exit codes: 1 failed, 8 pending
elif args[:2] == ["api", "graphql"]:
    # Pages of review threads, as GitHub gives them: page n's endCursor is "c<n+1>", unless thread_cursor overrides it
    # (and then every page says it has a next one). thread_next {"<after, or empty for none>": "<endCursor>"} scripts
    # each page's cursor instead, every page saying it has a next one; a cursor requested again stops a looping caller.
    pages = state.get("thread_pages", [state["threads"]])
    after = [arg[len("after="):] for arg in args if arg.startswith("after=")]
    if "thread_next" in state:
        with open(os.environ["FAKE_LOG"]) as f:
            if after and sum(1 for line in f if "after=" + after[0] in json.loads(line)) > 1:
                sys.exit("fake gh: review-thread cursor %s requested again" % after[0])
        index, info = 0, {"hasNextPage": True, "endCursor": state["thread_next"][after[0] if after else ""]}
    else:
        index = int(after[0][1:]) if after else 0
        info = {"hasNextPage": index + 1 < len(pages) or "thread_cursor" in state,
                "endCursor": state.get("thread_cursor", "c%d" % (index + 1))}
    answer("threads", {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": pages[index],
                                                                                  "pageInfo": info}}}}})
elif args[0] == "api" and "/code-scanning/alerts?" in args[1]:
    answer("alerts", state["alerts"])
elif args[0] == "api" and args[1].endswith("/dependencies/blocked_by"):
    answer("blockers", state["blockers"])
elif args[:2] == ["issue", "view"]:
    answer("issue", state["issues"][args[2]])
elif args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/issues/[0-9]+", args[1]):
    answer("rest_issue", state["rest_issues"][args[1].rsplit("/", 1)[1]])
else:
    sys.exit("fake gh: unexpected %s" % args)
'''
FAKE_GIT = r'''
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(["git"] + sys.argv[1:]) + "\n")
root, args = sys.argv[2], sys.argv[3:]
if args[0] == "fetch":
    sys.exit(state.get("fetch_exit", 0))
if args[0] == "merge-tree":
    sys.exit(state.get("merge_exit", 0))
if args[0] == "show":
    sys.stdout.write(state.get("origin_project") or open(os.path.join(root, ".process", "project.json")).read())
elif args[0] == "diff" and "--name-only" in args:
    def shown(name):  # git's display form (core.quotePath): C-style quoted when a byte isn't plain ASCII
        raw = name.encode("utf-8")
        if all(32 <= byte < 127 and byte not in b'"\\' for byte in raw):
            return name
        return '"%s"' % "".join(chr(byte) if 32 <= byte < 127 and byte not in b'"\\' else "\\%03o" % byte
                                for byte in raw)
    names = state.get("names", [])
    text = "".join(name + "\0" for name in names) if "-z" in args else "".join(shown(n) + "\n" for n in names)
    sys.stdout.buffer.write(text.encode("utf-8"))
elif args[0] == "diff":
    sys.stdout.write(state.get("diff", ""))
elif args[0] == "archive":
    import io, tarfile
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        tar.add(os.environ["FAKE_TREE"], arcname=".")
        for name, kind, link in state.get("members", []):  # extra members: [name, "file", "sym" or "hard", link]
            info = tarfile.TarInfo(name)
            info.type, info.linkname = {"file": tarfile.REGTYPE, "sym": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE}[kind], link
            tar.addfile(info, io.BytesIO(b""))
    sys.stdout.buffer.write(data.getvalue())
elif args[:2] == ["rev-parse", "--git-path"]:
    print(os.path.join(root, ".git", args[2]))
else:
    sys.exit("fake git: unexpected %s" % args)
'''
# A fake queue-sim.py module, written beside the copied qa-gate-check.py. simulate logs its call and root, raises
# queue-sim's Failure or an OSError when the state's queue asks, and otherwise calls the global replay with the
# state's PRs and full heads. replay prints through the module's global print, one call per line kind, as
# queue-sim.py's replay does, and returns 1 when any PR conflicts.
FAKE_QUEUE_SIM = r'''
import json, os


class Failure(Exception):
    """A failure that exits 2 with its message."""


def replay(scratch, base_name, base, prs, heads):
    conflicts = 0
    for pr in prs:
        number, head = pr["number"], heads[pr["number"]]
        print("#%d %s replay=%s onto-%s=%s github=MERGEABLE/CLEAN%s" % (
            number, head[:7], pr["replay"], base_name, pr.get("onto", "clean"),
            " inherited=#%d" % pr["inherited"] if pr.get("inherited") else ""))
        if pr["replay"] == "conflict":
            conflicts += 1
            print("  conflict files: " + ", ".join(pr.get("files", ["a.txt"])))
    print("%d PRs" % len(prs))
    return 1 if conflicts else 0


def simulate(root):
    with open(os.environ["FAKE_STATE"]) as f:
        queue = json.load(f)["queue"]
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps(["queue-sim", "simulate", root]) + "\n")
    if "failure" in queue:
        raise Failure(queue["failure"])
    if "oserror" in queue:
        raise OSError(*queue["oserror"])
    if "error" in queue:
        raise ValueError(queue["error"])
    print("queue-sim: %d open PRs onto trunk at base, in creation order" % len(queue["prs"]))
    return replay("scratch", "trunk", "base", queue["prs"], {pr["number"]: pr["head"] for pr in queue["prs"]})
'''
# Runs qa-gate-check.py's main with one step wrapped to send this process a real signal: just before the real
# tempfile.mkdtemp ("during"), just after it returns, before the caller gets the folder ("after"), at the first file
# the final shutil.rmtree removes ("removing"), or just after subprocess.Popen starts a runner ("started"); or, with
# no signal sent, with RUNNER_TIMEOUT set to 2 seconds and STOP_WAIT to 1 ("timeout").
# Usage: driver.py <qa-gate-check.py> during|after|removing|started|timeout SIGINT|SIGTERM|SIGHUP <arguments>...
INTERRUPTING_DRIVER = r'''
import importlib.util, os, shutil, signal, subprocess, sys, tempfile
spec = importlib.util.spec_from_file_location("qa_gate_check", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
real, when, number = tempfile.mkdtemp, sys.argv[2], getattr(signal, sys.argv[3])
if when == "timeout":
    module.RUNNER_TIMEOUT = 2
    module.STOP_WAIT = 1  # stopped inside an outer gate, it kills its runner's group before that gate's wait ends
def interrupted(*args, **kwargs):
    if when == "during":
        os.kill(os.getpid(), number)
    made = real(*args, **kwargs)
    if when == "after":
        os.kill(os.getpid(), number)
    return made
tempfile.mkdtemp = interrupted
rmtree, unlink, removing = shutil.rmtree, os.unlink, []
def removed(*args, **kwargs):
    removing.append("started")
    return rmtree(*args, **kwargs)
def unlinked(*args, **kwargs):
    if removing == ["started"] and when == "removing":
        removing.append("signaled")
        os.kill(os.getpid(), number)
    return unlink(*args, **kwargs)
shutil.rmtree, os.unlink = removed, unlinked
class Started(subprocess.Popen):
    def __init__(self, args, *more, **kwargs):
        super().__init__(args, *more, **kwargs)
        if when == "started" and str(args[-1]).endswith(".py"):
            import time
            deadline = time.time() + 20  # the runner's ready file (FAKE_READY): its folder and handlers are in place
            while not (os.path.exists(os.environ["FAKE_READY"]) and os.path.getsize(os.environ["FAKE_READY"])) \
                    and time.time() < deadline:
                time.sleep(0.02)
            os.kill(os.getpid(), number)
subprocess.Popen = Started
sys.exit(module.main(sys.argv[4:]))
'''
# A runner that, on SIGINT, SIGTERM or SIGHUP, takes a second to remove the folder it made in TMPDIR and exits.
# It writes its process id to the ready file once the folder and its handlers are in place, then waits.
CLEANING_RUNNER = r'''
import os, shutil, signal, sys, tempfile, time
STOPS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
def stop(number, frame):
    time.sleep(1)
    shutil.rmtree(made)
    sys.exit(128 + number)
held = signal.pthread_sigmask(signal.SIG_BLOCK, STOPS)
for number in STOPS:
    signal.signal(number, stop)
made = tempfile.mkdtemp(prefix="runner-")
signal.pthread_sigmask(signal.SIG_SETMASK, held)
with open(%(ready)r, "w") as f:
    f.write(str(os.getpid()))
time.sleep(60)
print("OK")
'''
# A runner that ignores SIGINT, SIGTERM and SIGHUP, as does the sleep it starts in its own process group. It writes
# its process id and the sleep's to the ready file, then waits.
IGNORING_RUNNER = r'''
import os, signal, subprocess, time
for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(number, signal.SIG_IGN)
child = subprocess.Popen(["sleep", "60"])
with open(%(ready)r, "w") as f:
    f.write("%%d %%d" %% (os.getpid(), child.pid))
time.sleep(60)
print("OK")
'''


def end_group(ready):
    """Sends SIGTERM to the process group of the runner whose process id starts the ready file, if it's still there.
    A runner that ignores it is killed by the check's own group kill after STOP_WAIT."""
    try:
        with open(ready) as f:
            os.killpg(int(f.read().split()[0]), signal.SIGTERM)
    except (OSError, ValueError, IndexError):
        # Best-effort fixture rescue: PID evidence may be missing or unusable, or the group may already be gone.
        return


def wait_rescuing(process, ready, deadline):
    """Waits until `process` ends or the clock passes `deadline`. Once a stop signal has arrived, it kills the group of
    the runner whose process id starts the ready file on each pass, so `process` needn't wait out that runner."""
    while process.poll() is None and time.time() < deadline:
        if stopped:  # this runner is stopping: end the slow runner's group now, not after the check's wait
            end_group(ready)
        time.sleep(0.02)


def running(pid):
    """Whether process `pid` still exists after waiting up to 2 seconds for it to end and be reaped (an orphan is
    reaped by the system's first process)."""
    deadline = time.time() + 2
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        time.sleep(0.05)
    return True


def body(rows=None, head=HEAD, extra=()):
    """A passing PR body, with `rows` as the QA table's (row, head, result) rows and `extra` lines appended."""
    if rows is None:
        rows = [(name, head, "PASS") for name in ("unit", "lint", "build")]
    table = ["| %s | `x` | %s | 0 | 1 passed | %s |" % row for row in rows]
    return "\n".join(["## Summary", "", "Closes #12", "Refs #3", "Lane: High", "Head: " + head, "", "## QA matrix", ""]
                     + TABLE + table + list(extra))


class GateCase(unittest.TestCase):
    """A temporary checkout holding .process/scripts/qa-gate-check.py, a project.json, a delivery check and fakes."""

    def setUp(self):
        go_on()
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        made.append(self.tmp)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "repo")
        scripts = os.path.join(self.root, ".process", "scripts")
        os.makedirs(scripts)
        self.script = os.path.join(scripts, "qa-gate-check.py")
        shutil.copy(SCRIPT, self.script)
        shutil.copy2(WRAPPER, os.path.join(scripts, "qa-gate-check"))
        self.write(os.path.join(scripts, "queue-sim.py"), FAKE_QUEUE_SIM)
        self.project_path = os.path.join(self.root, ".process", "project.json")
        self.write(self.project_path, json.dumps(PROJECT))
        self.delivery = os.path.join(self.tmp, "delivery")
        self.write(os.path.join(self.root, ".claude", "scripts", "delivery-check.sh"),
                   'echo "$@" > "%s"\nexit "${FAKE_DELIVERY_EXIT:-0}"\n' % self.delivery)
        self.bin = os.path.join(self.tmp, "bin")
        for name, source in (("gh", FAKE_GH), ("git", FAKE_GIT)):
            self.write(os.path.join(self.bin, name), "#!%s -I\n%s" % (sys.executable, source), 0o755)
        # The wrapper's python3, and so the gate's runners, are the interpreter running these tests.
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.log = os.path.join(self.tmp, "log")
        self.tree = os.path.join(self.tmp, "head-tree")  # what the fake git archive packs
        os.makedirs(self.tree)
        self.state = {"view": {"headRefOid": HEAD, "body": body(), "mergeable": "MERGEABLE", "baseRefName": "trunk",
                               "closingIssuesReferences": [{"number": 12}]},
                      "checks": [{"name": "CodeQL", "bucket": "pass"}, {"name": "Lint", "bucket": "skipping"}],
                      "alerts": [], "threads": [{"isResolved": True}], "blockers": [], "issues": {},
                      "diff": "+++ b/a.txt\n+fine\n",
                      "queue": {"prs": [{"number": 7, "head": HEAD, "replay": "clean"}]}}

    def write(self, path, text, mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if mode:
            os.chmod(path, mode)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def delivered(self):
        """The arguments the fake delivery check got, or None when it didn't run."""
        if not os.path.exists(self.delivery):
            return None
        with open(self.delivery) as f:
            return f.read()

    def environment(self, **env):
        """Writes the fakes' state and returns the check's environment: the fakes first on PATH, with `env` added."""
        self.write(os.path.join(self.tmp, "state.json"), json.dumps(self.state))
        return dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                    FAKE_STATE=os.path.join(self.tmp, "state.json"), FAKE_LOG=self.log, FAKE_TREE=self.tree, **env)

    def run_check(self, *args, wrapper=False, bare=False, command=None, timeout=60, ready=None, **env):
        """Runs the check with `args` (default 7), or with no arguments when `bare`, through `command` when given.
        With `ready`, a stop signal to this runner kills the group of the runner whose process id starts that ready
        file at once (wait_rescuing), rather than after the check's own wait."""
        environment = self.environment(**env)
        if command is None:
            command = ["bash", os.path.join(os.path.dirname(self.script), "qa-gate-check")] if wrapper else \
                [sys.executable, "-I", "-B", self.script]
        command = command + ([] if bare else list(args or ["7"]))
        if ready is None:
            done = subprocess.run(command, capture_output=True, text=True, env=environment, cwd=self.tmp,
                                  timeout=timeout)
        else:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  env=environment, cwd=self.tmp) as check:
                try:
                    deadline = time.time() + timeout
                    wait_rescuing(check, ready, deadline)
                    try:  # the output too, which a descendant may hold open, is read within the same timeout
                        stdout, stderr = check.communicate(timeout=max(0, deadline - time.time()))
                    except subprocess.TimeoutExpired:
                        raise subprocess.TimeoutExpired(command, timeout)
                finally:
                    if check.poll() is None:
                        check.kill()
                        check.wait()  # the check only: a descendant may still hold its output open
                    check.stdout.close()
                    check.stderr.close()
            done = subprocess.CompletedProcess(command, check.returncode, stdout, stderr)
        go_on()
        return done

    def interrupt_runner(self, runner, *names, gap=0.3, confirm=None, **env):
        """Runs the check through its wrapper with `runner` as the PR's one changed runner, and once the runner has
        written its ready file, calls `confirm` (when given) with the file's text, then sends the check (not its group)
        each signal of `names`, `gap` seconds apart. A check still running 30 seconds later gets SIGTERM. Returns
        (exit code, stdout, stderr lines, seconds from the first signal to the exit, the ready file's text)."""
        ready = os.path.join(tempfile.mkdtemp(dir=self.tmp), "ready")  # a fresh one, so an earlier run's can't be read
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_slow.py"), runner % {"ready": ready})
        self.state["names"] = [".process/scripts/tests/run_slow.py"]
        check = subprocess.Popen(["bash", os.path.join(os.path.dirname(self.script), "qa-gate-check"), "7"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.tmp,
                                 env=self.environment(**env))
        try:
            deadline = time.time() + 30
            while not (os.path.exists(ready) and os.path.getsize(ready)) and check.poll() is None \
                    and time.time() < deadline:
                time.sleep(0.02)
            if confirm is not None:
                with open(ready) as f:
                    confirm(f.read())
            sent = time.time()
            for number, name in enumerate(names):
                if number and gap:
                    time.sleep(gap)
                check.send_signal(getattr(signal, name))
            wait_rescuing(check, ready, sent + 30)
            stdout, stderr = check.communicate(timeout=1)
        finally:
            if check.poll() is None:
                check.send_signal(signal.SIGTERM)
                check.communicate(timeout=30)
        go_on()
        with open(ready) as f:
            text = f.read()
        os.remove(ready)
        return check.returncode, stdout, stderr.splitlines(), time.time() - sent, text

    def assert_fails(self, *lines, **env):
        done = self.run_check(**env)
        self.assertEqual((done.returncode, done.stderr), (1, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), list(lines) + NEEDS)

    def set_body(self, text):
        self.state["view"]["body"] = text


class PassingTests(GateCase):
    def test_requested_head_and_body_must_still_match_after_the_gate(self):
        args = ("--expected-head",HEAD,"7","--no-delivery-check")
        current = self.run_check(*args)
        self.assertEqual(current.returncode,0,current.stderr)
        for change in ({"body":"edited"},{"headRefOid":"f"*40}):
            self.state["final_view"] = dict(self.state["view"],**change)
            changed = self.run_check(*args)
            self.assertEqual(changed.returncode,2,changed.stdout+changed.stderr)
            self.assertIn("head or body changed",changed.stderr)

    def test_a_complete_pr_passes_and_lists_what_qa_checks(self):
        done = self.run_check(wrapper=True)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["PR #7: every scripted gate line passes at " + HEAD] + NEEDS)
        calls = self.calls()
        self.assertIn(["gh", "pr", "view", "7", "--repo", SLUG, "--json",
                       "headRefOid,body,mergeable,baseRefName,closingIssuesReferences"], calls)
        self.assertIn(["git", "-C", self.root, "show", "origin/trunk:.process/project.json"], calls)
        self.assertIn(["git", "-C", self.root, "merge-tree", "--write-tree", "origin/trunk", HEAD], calls)
        self.assertEqual(self.delivered(), "7\n")

    def test_an_exempt_row_with_a_double_quoted_ruling_passes(self):
        rows = [("unit", HEAD, 'EXEMPT (product owner, "skip unit")'), ("build", HEAD, "**PASS** after a rerun")]
        self.set_body(body(rows, extra=["| lint | `x` | %s | 0 | product owner, “Q-lint-off” | EXEMPT |" % HEAD]))
        done = self.run_check()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["PR #7: every scripted gate line passes at " + HEAD] + NEEDS)

    def test_a_minimal_project_json_reads_the_repository_from_gh(self):
        self.write(self.project_path, json.dumps({"name": "m", "owners": {}, "labels": {},
                                                  "matrix": [{"id": "unit", "command": ["true"]}]}))
        done = self.run_check()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["PR #7: every scripted gate line passes at " + HEAD] + NEEDS)
        self.assertIn(["gh", "pr", "view", "7", "--repo", "other-owner/other-repo", "--json",
                       "headRefOid,body,mergeable,baseRefName,closingIssuesReferences"], self.calls())

    def test_the_delivery_check_forms_of_closing_refs_lane_and_head_lines_pass(self):
        self.set_body(body().replace("Closes #12", "Closes: #12").replace("Refs #3", "- Refs #3 (the parent)")
                      .replace("Lane: High", "* Lane: High").replace("Head: " + HEAD, "- Head: `%s` (pushed)" % HEAD))
        done = self.run_check()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["PR #7: every scripted gate line passes at " + HEAD] + NEEDS)

    def test_the_red_check_is_passed_to_the_delivery_check(self):
        done = self.run_check("7", "--red", "abc1234", "--", "make", "test")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.delivered(), "7 --red abc1234 -- make test\n")


class BodyLineTests(GateCase):
    def test_a_head_line_naming_another_sha_fails_g1(self):
        self.set_body(body().replace("Head: " + HEAD, "Head: " + HEAD.upper()))
        self.assert_fails("G1: Head: %s is not the PR head %s" % (HEAD.upper(), HEAD))
        self.set_body(body().replace("Head: " + HEAD, "Head: " + HEAD + "9"))
        self.assert_fails("G20: the body has 0 Head: lines, not 1")

    def test_missing_closing_refs_lane_and_head_lines_fail_g20(self):
        self.set_body("\n".join(line for line in body().splitlines()
                                if not line.startswith(("Closes", "Refs", "Lane", "Head"))) + "\nLane: \nRefs #")
        self.state["view"]["closingIssuesReferences"] = []
        self.assert_fails("G20: the body has 0 Head: lines, not 1", "G20: the body has 0 closing lines, not 1",
                          "G20: the body has no Refs line", "G20: the body has no Lane: line")

    def test_two_closing_lines_fail_g20(self):
        self.set_body(body(extra=["fixes #13"]))
        self.state["view"]["closingIssuesReferences"] = [{"number": 12}, {"number": 13}]
        self.assert_fails("G20: the body has 2 closing lines, not 1")
        self.set_body(body(extra=["", "This also resolves #13."]))
        self.assert_fails("G20: the body has 2 closing lines, not 1")

    def test_a_local_path_in_the_body_or_an_added_line_fails(self):
        self.set_body(body(extra=["Log: " + LOCAL]))
        self.state["diff"] = "+++ b/a.txt\n-old " + LOCAL + "\n+fine\n+++ b/b.txt\n+new " + LOCAL + "\n"
        self.assert_fails("G20: body line 15 names a local path", "G16: b.txt adds a local path")

    def test_every_local_root_is_a_local_path_and_relative_paths_and_urls_are_not(self):
        # local paths, built so this file holds none
        paths = [os.sep.join(parts) for parts in (["", "private", "var", "x"], ["", "home", "someone"], ["", "tmp", ""],
                                                  ["", "var", "folders", "ab", ""], ["~", "tmp", "x"])]
        paths.append("C:" + "\\".join(["", "Users", "someone"]))
        self.set_body(body(extra=["", "src/tmp/x, src//tmp/x and https://example.com/Users/x"] + ["Log: " + p for p in paths]))
        self.assert_fails(*["G20: body line %d names a local path" % number for number in range(17, 23)])


class TableTests(GateCase):
    def test_a_short_stale_or_other_case_head_cell_fails_g2(self):
        self.set_body(body([("unit", HEAD[:12], "PASS"), ("lint", STALE, "PASS"), ("build", HEAD.upper(), "PASS")]))
        self.assert_fails("G2: row unit: short SHA %s is not the PR head %s" % (HEAD[:12], HEAD),
                          "G2: row lint: Head %s is not the PR head %s" % (STALE, HEAD),
                          "G2: row build: Head %s is not the PR head %s" % (HEAD.upper(), HEAD))

    def test_the_rows_come_from_the_default_branch_project_json(self):
        self.state["origin_project"] = json.dumps(dict(PROJECT, gate=[{"id": "e2e", "command": ["true"]}]))
        self.assert_fails("G12: no QA row for e2e")

    def test_a_missing_matrix_or_gate_row_and_no_table_fail_g12(self):
        self.set_body(body([("lint", HEAD, "PASS")]))
        self.assert_fails("G12: no QA row for unit", "G12: no QA row for build")
        self.set_body(body().replace("| Row |", "| Name |"))
        self.assert_fails("G20: the body has no QA table (Row | Command | Head | Exit | Summary | Result)",
                          "G12: no QA row for unit", "G12: no QA row for lint", "G12: no QA row for build")

    def test_bad_result_words_held_rows_and_unruled_exemptions_fail(self):
        self.set_body(body([("unit", HEAD, "PASSED"), ("lint", HEAD, "BLOCKED: no SQL"),
                            ("build", HEAD, "EXEMPT: the architect agreed, Q-build-off"), ("build", HEAD, "FAIL")]))
        self.assert_fails("G12: row unit: Result PASSED isn't one of PASS, FAIL, BLOCKED, EXEMPT",
                          "G13: row lint is BLOCKED", "G13: row build is EXEMPT without a quoted ruling",
                          "G13: row build is FAIL", "G12: row build appears 2 times")
        self.set_body(body([("unit", HEAD, "PASS"), ("build", HEAD, "PASS")],
                           extra=['| lint | `pnpm "lint"` | %s | 0 | 1 passed | EXEMPT |' % HEAD]))
        self.assert_fails("G13: row lint is EXEMPT without a quoted ruling")


STREAM_PROJECT = dict(PROJECT, labels={"stream": ["stream:commerce", "stream:groups"]},
                      matrix=[{"id": "unit-commerce", "command": ["true"], "stream": "commerce"},
                              {"id": "unit-groups", "command": ["true"], "stream": "groups"},
                              {"id": "e2e", "command": ["true"]}])


class StreamRowTests(GateCase):
    """#2303: QA's matrix evidence is the unit rows of the streams the task's labels name; the rest of the matrix is
    Codex's run on main, so the gate check requires no row for it. A project whose matrix names no stream keeps every
    row (every other test in this file)."""

    def labeled(self, *labels):
        self.write(self.project_path, json.dumps(STREAM_PROJECT))
        self.state["rest_issues"] = {"12": {"labels": [{"name": name} for name in labels]}}

    def passes(self, rows):
        self.set_body(body([(name, HEAD, "PASS") for name in rows]))
        done = self.run_check()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)

    def test_a_task_with_one_stream_label_needs_that_streams_row_and_the_gate_rows_only(self):
        self.labeled("stream:commerce", "bug")
        self.passes(["unit-commerce", "build"])
        self.assertEqual(1, self.calls().count(["gh", "api", "repos/%s/issues/12" % SLUG]))

    def test_a_missing_row_for_a_touched_stream_fails_g12(self):
        self.labeled("stream:commerce")
        self.set_body(body([("build", HEAD, "PASS")]))
        self.assert_fails("G12: no QA row for unit-commerce")

    def test_a_task_with_two_stream_labels_needs_both_rows_and_no_other(self):
        self.labeled("stream:groups", "stream:commerce")
        self.set_body(body([("unit-commerce", HEAD, "PASS"), ("build", HEAD, "PASS")]))
        self.assert_fails("G12: no QA row for unit-groups")
        self.passes(["unit-commerce", "unit-groups", "build"])

    def test_a_task_with_no_stream_label_needs_only_the_gate_rows(self):
        self.labeled("documentation")
        self.passes(["build"])

    def test_a_row_for_a_codex_only_matrix_row_is_allowed_but_never_required(self):
        self.labeled("stream:commerce")
        self.passes(["unit-commerce", "e2e", "build"])


class EscapedPipeTests(GateCase):
    def test_an_escaped_summary_pipe_cannot_hide_a_held_result(self):
        for result in ("FAIL", "BLOCKED"):
            with self.subTest(result=result):
                self.set_body(body([("lint", HEAD, "PASS"), ("build", HEAD, "PASS")], extra=[
                    r"| unit | `dotnet test` | %s | 0 | first run \| PASS | %s |" % (HEAD, result)]))
                done = self.run_check("7", "--no-delivery-check")
                self.assertEqual((done.returncode, done.stderr), (1, ""), done.stdout)
                self.assertEqual(done.stdout.splitlines(), ["G13: row unit is " + result,
                                 "G17: off (--no-delivery-check)"] + NEEDS)

    def test_an_escaped_or_filter_keeps_the_real_head_and_result(self):
        self.set_body(body([("lint", HEAD, "PASS"), ("build", HEAD, "PASS")], extra=[
            r'| unit | `dotnet test --filter "Name~A\|Name~B"` | %s | 0 | 1 passed | PASS |' % HEAD]))
        done = self.run_check("7", "--no-delivery-check")
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["PR #7: every scripted gate line passes at " + HEAD,
                         "G17: off (--no-delivery-check)"] + NEEDS)

    def test_escaped_pipes_keep_cells_with_optional_outer_pipes(self):
        # GFM example 200 applies inside inline spans too. GitHub's table scanner accepts
        # a backslash before a pipe even after another backslash (not an odd-parity rule).
        summaries = [r"plain \| tail", r"`code \| tail`", r"**bold \| tail**",
                     r"two \\| tail", r"three \\\| tail", r"four \\\\| tail", r"\|left\|right\|"]
        for summary in summaries:
            with self.subTest(summary=summary):
                self.set_body(body([("lint", HEAD, "PASS"), ("build", HEAD, "PASS")], extra=[
                    "| unit | `x` | %s | 0 | %s | PASS |" % (HEAD, summary)]))
                done = self.run_check("7", "--no-delivery-check")
                self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        for leading, trailing in ((True, False), (False, True), (False, False)):
            with self.subTest(leading=leading, trailing=trailing):
                lines = body(extra=[]).splitlines()
                lines = [(line if leading else line[1:]) if line.startswith("|") else line for line in lines]
                lines = [(line if trailing else line[:-1]) if line.endswith("|") else line for line in lines]
                self.set_body("\n".join(lines))
                done = self.run_check("7", "--no-delivery-check")
                self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)

    def test_escaped_content_preserves_head_and_exemption_refusals(self):
        for head, result, error in ((STALE, "PASS", "G2: row unit: Head %s is not the PR head %s" % (STALE, HEAD)),
                                    (HEAD, "EXEMPT", "G13: row unit is EXEMPT without a quoted ruling")):
            with self.subTest(head=head, result=result):
                self.set_body(body([("lint", HEAD, "PASS"), ("build", HEAD, "PASS")], extra=[
                    r"| unit | `x\|y` | %s | 0 | first \| PASS | %s |" % (head, result)]))
                done = self.run_check("7", "--no-delivery-check")
                self.assertEqual((done.returncode, done.stderr), (1, ""), done.stdout)
                self.assertEqual(done.stdout.splitlines(), [error, "G17: off (--no-delivery-check)"] + NEEDS)

    def test_genuine_separators_and_empty_edge_cells_are_not_swallowed(self):
        for row in ("| unit | `x|y` | %s | 0 | passed | PASS |" % HEAD,
                    "|| unit | `x` | %s | 0 | passed | PASS |" % HEAD,
                    "| unit | `x` | %s | 0 | passed || PASS |" % HEAD):
            with self.subTest(row=row):
                self.set_body(body([("lint", HEAD, "PASS"), ("build", HEAD, "PASS")], extra=[row]))
                done = self.run_check("7", "--no-delivery-check")
                self.assertEqual((done.returncode, done.stderr), (1, ""), done.stdout)

    def test_a_quoted_exemption_with_escaped_content_passes(self):
        self.set_body(body([("lint", HEAD, "PASS"), ("build", HEAD, "PASS")], extra=[
            r'| unit | `x\|y` | %s | 0 | owner: "skip \| unit" | EXEMPT |' % HEAD]))
        done = self.run_check("7", "--no-delivery-check")
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)


class GitHubTests(GateCase):
    def test_a_closing_list_that_differs_fails_doc_9_unless_stacked(self):
        self.state["view"]["closingIssuesReferences"] = [{"number": 12}, {"number": 13}]
        self.assert_fails("DoC 9: GitHub closes #12, #13, but the body's closing lines name #12")
        self.state["view"]["baseRefName"] = "issue-5-parent"
        done = self.run_check()
        self.assertEqual(done.stdout.splitlines(), ["PR #7: every scripted gate line passes at " + HEAD] + NEEDS)

    def test_a_conflict_or_unmergeable_pr_fails_g18(self):
        self.state["merge_exit"] = 1
        self.state["view"]["mergeable"] = "CONFLICTING"
        self.assert_fails("G18: GitHub reports CONFLICTING, not MERGEABLE",
                          "G18: %s doesn't merge into origin/trunk without conflict" % HEAD)

    def test_failing_checks_open_alerts_and_open_threads_fail_g19(self):
        self.state["checks"] = [{"name": "CodeQL", "bucket": "fail"}, {"name": "Analyze", "bucket": "pending"}]
        self.state["alerts"] = [{"number": 1}]
        self.state["threads"] = [{"isResolved": False}, {"isResolved": True}, {"isResolved": False}]
        self.assert_fails("G19: check CodeQL is fail", "G19: check Analyze is pending",
                          "G19: 1 code-scanning alerts are open", "G19: 2 review threads are unresolved")
        self.state.update(checks=[], alerts=[], threads=[])
        self.assert_fails("G19: the head has no checks")

    def test_a_pending_check_alone_fails_g19(self):
        self.state["checks"] = [{"name": "CodeQL", "bucket": "pass"}, {"name": "Analyze", "bucket": "pending"}]
        self.assert_fails("G19: check Analyze is pending")

    def test_a_skipped_absent_or_unrelated_code_scanning_check_fails_g19(self):
        self.state["checks"] = [{"name": "CodeQL", "bucket": "skipping"}]
        self.assert_fails("G19: check CodeQL is skipping")
        self.state["checks"] = [{"name": "Lint", "bucket": "pass"}]
        self.assert_fails("G19: no code-scanning check (CodeQL or Analyze)")
        self.state["checks"] = [{"name": "Analyzer", "bucket": "pass"}, {"name": "Lint (CodeQL)", "bucket": "pass"}]
        self.assert_fails("G19: no code-scanning check (CodeQL or Analyze)")

    def test_a_passing_analyze_check_alone_passes_g19(self):
        self.state["checks"] = [{"name": "Analyze (python)", "bucket": "pass"}]
        done = self.run_check()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["PR #7: every scripted gate line passes at " + HEAD] + NEEDS)

    def test_an_unresolved_thread_after_the_first_page_fails_g19(self):
        self.state["thread_pages"] = [[{"isResolved": True}] * 100, [{"isResolved": False}]]
        self.assert_fails("G19: 1 review threads are unresolved")
        cursors = [[arg for arg in call if arg.startswith("after=")] for call in self.calls()
                   if call[1:3] == ["api", "graphql"]]
        self.assertEqual(cursors, [[], ["after=c1"]])
        self.state["thread_pages"] = [[{"isResolved": False}] + [{"isResolved": True}] * 99, [{"isResolved": False}]]
        self.assert_fails("G19: 2 review threads are unresolved")

    def test_g19_fails_with_the_minimal_project_json(self):
        self.write(self.project_path, json.dumps({"name": "m", "owners": {}, "labels": {},
                                                  "matrix": [{"id": "unit", "command": ["true"]}]}))
        self.state["checks"] = [{"name": "CodeQL", "bucket": "fail"}]
        self.assert_fails("G19: check CodeQL is fail")

    def test_an_open_unfinished_blocker_fails_g29(self):
        self.state["blockers"] = [{"number": 20, "state": "closed"}, {"number": 21, "state": "open"},
                                  {"number": 22, "state": "open"}]
        self.state["issues"] = {"21": {"projectItems": [{"status": {"name": "In Progress"}}]},
                                "22": {"projectItems": [{"status": {"name": "Complete"}}]}}
        self.assert_fails("G29: blocker #21 is open with status In Progress")

    def test_a_failing_delivery_check_fails_g17(self):
        self.assert_fails("G17: .claude/scripts/delivery-check.sh 7 exited 3", FAKE_DELIVERY_EXIT="3")

    def test_no_delivery_check_leaves_g17_out(self):
        done = self.run_check("7", "--no-delivery-check", FAKE_DELIVERY_EXIT="3")
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(),
                         ["PR #7: every scripted gate line passes at " + HEAD, "G17: off (--no-delivery-check)"] + NEEDS)
        self.assertIsNone(self.delivered())


class RunnerTests(GateCase):
    def test_a_failing_changed_runner_or_changed_script_runner_fails_g8(self):
        ok = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\nunittest.main()\n"
        failing = "import unittest\nclass T(unittest.TestCase):\n    def test_no(self):\n        self.fail()\nunittest.main()\n"
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_good.py"), ok)
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_bad_one.py"), failing)
        self.write(os.path.join(self.tree, ".claude", "scripts", "tests", "run_foo_bar.py"), failing)
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_quiet.py"), "print('done')\n")
        self.state["names"] = ["README.md", ".process/scripts/tests/run_good.py", ".claude/scripts/foo-bar.sh",
                               ".process/scripts/gone.py", ".process/scripts/tests/run_bad_one.py",
                               ".process/scripts/tests/run_quiet.py"]
        self.assert_fails("G8: runner .claude/scripts/tests/run_foo_bar.py failed on python3",
                          "G8: runner .process/scripts/tests/run_bad_one.py failed on python3",
                          "G8: runner .process/scripts/tests/run_quiet.py failed on python3")

    def test_a_failing_runner_whose_name_git_quotes_fails_g8(self):
        failing = "import unittest\nclass T(unittest.TestCase):\n    def test_no(self):\n        self.fail()\nunittest.main()\n"
        names = [".process/scripts/tests/run_é.py", '.process/scripts/tests/run_"q".py']
        for name in names:
            self.write(os.path.join(self.tree, *name.split("/")), failing)
        self.state["names"] = names
        self.assert_fails(*["G8: runner %s failed on python3" % name for name in names])

    def test_a_runner_gets_only_path_home_lang_and_tmpdir(self):
        seen = os.path.join(self.tmp, "seen.json")
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_env.py"),
                   "import json, os\nnames = ('PATH', 'HOME', 'LANG', 'TMPDIR', 'SECRET_TOKEN', 'FAKE_STATE')\n"
                   "json.dump({n: os.environ.get(n) for n in names}, open(%r, 'w'))\nprint('OK')\n" % seen)
        self.state["names"] = [".process/scripts/tests/run_env.py"]
        env = {"HOME": os.path.join(self.tmp, "home"), "LANG": "en_US.UTF-8", "TMPDIR": self.tmp, "SECRET_TOKEN": "x"}
        done = self.run_check(**env)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        with open(seen) as f:
            self.assertEqual(json.load(f), dict(env, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                                                SECRET_TOKEN=None, FAKE_STATE=None))

    def test_a_relative_alias_to_an_archived_file_is_materialized_for_the_runner(self):
        name = ".process/scripts/tests/run_alias.py"
        self.write(os.path.join(self.tree, "kit", "library", "shared.py"), "VALUE = 17\n")
        alias = os.path.join(self.tree, "compat", "hooks", "lib", "shared.py")
        os.makedirs(os.path.dirname(alias))
        os.symlink("../../../kit/library/shared.py", alias)
        self.write(os.path.join(self.tree, name),
                   "from pathlib import Path\n"
                   "root = Path(__file__).resolve().parents[3]\n"
                   "alias = root / 'compat/hooks/lib/shared.py'\n"
                   "assert alias.is_file() and not alias.is_symlink()\n"
                   "assert alias.read_bytes() == b'VALUE = 17\\n'\n"
                   "print('OK')\n")
        self.state["names"] = [name]
        done = self.run_check()
        self.assertEqual((0, ""), (done.returncode, done.stderr), done.stdout)

    def test_an_unsafe_archive_member_fails_g8_before_any_runner_runs(self):
        ran = os.path.join(self.tmp, "ran")
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_mark.py"),
                   "open(%r, 'w').close()\nprint('OK')\n" % ran)
        self.state["names"] = [".process/scripts/tests/run_mark.py"]
        outside = os.path.join(self.tmp, "outside")
        for member in (["./link", "sym", "inside"], ["./hard", "hard", "./.process/scripts/tests/run_mark.py"],
                       [outside, "file", ""], ["./../outside", "file", ""]):
            with self.subTest(member=member):
                self.state["members"] = [member]
                self.assert_fails("G8: the archive of %s holds an unsafe member %s" % (HEAD, member[0]),
                                  TMPDIR=self.tmp)
                self.assertEqual((os.path.exists(ran), os.path.lexists(outside)), (False, False))

    def test_a_runner_past_its_time_fails_g8_and_is_killed_with_its_group(self):
        """The driver sets RUNNER_TIMEOUT to 2 seconds; the runner ignores the stop signals, as does its sleep."""
        driver = os.path.join(self.tmp, "driver.py")
        self.write(driver, INTERRUPTING_DRIVER)
        ready = os.path.join(self.tmp, "ready")
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_slow.py"),
                   IGNORING_RUNNER % {"ready": ready})
        self.state["names"] = [".process/scripts/tests/run_slow.py"]
        temporary = os.path.join(self.tmp, "temporary")
        os.makedirs(temporary)
        done = self.run_check(command=[sys.executable, "-I", "-B", driver, self.script, "timeout", "SIGINT"],
                              ready=ready, TMPDIR=temporary)
        self.assertEqual((done.returncode, done.stderr), (1, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["G8: runner .process/scripts/tests/run_slow.py failed on python3"]
                         + NEEDS)
        with open(ready) as f:
            self.assertEqual([running(int(pid)) for pid in f.read().split()], [False, False])
        self.assertEqual(os.listdir(temporary), [])


class InterruptTests(GateCase):
    def test_an_interrupt_at_the_temporary_folder_leaves_nothing_and_prints_one_line(self):
        """The driver loads qa-gate-check.py with tempfile.mkdtemp wrapped to send the process a signal just before
        the real call ("during") or just after it returns ("after")."""
        driver = os.path.join(self.tmp, "driver.py")
        self.write(driver, INTERRUPTING_DRIVER)
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_ok.py"), "print('OK')\n")
        self.state["names"] = [".process/scripts/tests/run_ok.py"]
        temporary = os.path.join(self.tmp, "temporary")
        os.makedirs(temporary)
        for when in ("during", "after"):
            for name, code in (("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129)):
                with self.subTest(when=when, signal=name):
                    done = self.run_check(command=[sys.executable, "-I", "-B", driver, self.script, when, name],
                                          TMPDIR=temporary)
                    self.assertEqual((done.returncode, done.stdout), (code, ""), done.stderr)
                    self.assertEqual(done.stderr.splitlines(), ["qa-gate-check: interrupted by " + name])
                    self.assertEqual(os.listdir(temporary), [])

    def test_an_interrupt_while_the_folder_is_removed_still_removes_it(self):
        """The driver sends the signal at the first file the final shutil.rmtree removes."""
        driver = os.path.join(self.tmp, "driver.py")
        self.write(driver, INTERRUPTING_DRIVER)
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_ok.py"), "print('OK')\n")
        self.state["names"] = [".process/scripts/tests/run_ok.py"]
        temporary = os.path.join(self.tmp, "temporary")
        os.makedirs(temporary)
        for name, code in (("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129)):
            with self.subTest(signal=name):
                done = self.run_check(command=[sys.executable, "-I", "-B", driver, self.script, "removing", name],
                                      TMPDIR=temporary)
                self.assertEqual((done.returncode, done.stdout), (code, ""), done.stderr)
                self.assertEqual(done.stderr.splitlines(), ["qa-gate-check: interrupted by " + name])
                self.assertEqual(os.listdir(temporary), [])

    def test_an_interrupt_just_after_a_runner_starts_reaches_the_runner(self):
        """The driver sends the signal inside subprocess.Popen, once the runner has made its folder and written its
        ready file, before the caller holds the process. The runner must still get the signal and remove its folder."""
        driver = os.path.join(self.tmp, "driver.py")
        self.write(driver, INTERRUPTING_DRIVER)
        ready = os.path.join(self.tmp, "ready")
        self.write(os.path.join(self.tree, ".process", "scripts", "tests", "run_slow.py"),
                   CLEANING_RUNNER % {"ready": ready})
        self.state["names"] = [".process/scripts/tests/run_slow.py"]
        temporary = os.path.join(self.tmp, "temporary")
        os.makedirs(temporary)
        for name, code in (("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129)):
            with self.subTest(signal=name):
                done = self.run_check(command=[sys.executable, "-I", "-B", driver, self.script, "started", name],
                                      TMPDIR=temporary, FAKE_READY=ready)
                with open(ready) as f:
                    pid = int(f.read())
                os.remove(ready)
                self.assertEqual((done.returncode, done.stdout), (code, ""), done.stderr)
                self.assertEqual(done.stderr.splitlines(), ["qa-gate-check: interrupted by " + name])
                self.assertEqual((os.listdir(temporary), running(pid)), ([], False))

    def test_an_interrupt_while_a_runner_runs_lets_it_remove_its_folder(self):
        temporary = os.path.join(self.tmp, "temporary")
        os.makedirs(temporary)
        for name, code in (("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129)):
            with self.subTest(signal=name):
                exit_code, stdout, stderr, _, _ = self.interrupt_runner(CLEANING_RUNNER, name, TMPDIR=temporary)
                self.assertEqual((exit_code, stdout), (code, ""), stderr)
                self.assertEqual(stderr, ["qa-gate-check: interrupted by " + name])
                self.assertEqual(os.listdir(temporary), [])

    def test_a_second_stop_neither_changes_the_exit_nor_cuts_cleanup_short(self):
        """Through the public wrapper, under this interpreter, with a live runner holding its folder in the check's own
        TMPDIR: SIGTERM then SIGINT, back to back and 0.3 seconds apart. The first stop sent determines the exit."""
        python = shutil.which("python3", path=self.environment()["PATH"])
        self.assertEqual(os.path.realpath(python), os.path.realpath(sys.executable))
        for gap in (0, 0.3):
            with self.subTest(gap=gap):
                temporary = os.path.join(self.tmp, "temporary-%s" % gap)
                os.makedirs(temporary)

                def confirm(text):
                    pid = int(text)
                    self.addCleanup(self.stop_left_runner, pid)
                    os.kill(pid, 0)
                    names = os.listdir(temporary)
                    self.assertTrue(any(name.startswith("runner-") for name in names), names)

                exit_code, stdout, stderr, _, text = self.interrupt_runner(
                    CLEANING_RUNNER, "SIGTERM", "SIGINT", gap=gap, confirm=confirm, TMPDIR=temporary)
                self.assertEqual((exit_code, stdout), (143, ""), stderr)
                self.assertEqual(stderr, ["qa-gate-check: interrupted by SIGTERM"])
                self.assertEqual((running(int(text)), os.listdir(temporary)), (False, []))

    @staticmethod
    def stop_left_runner(pid):
        """Sends SIGTERM to a runner a failed run left behind, and waits for it to remove its folder and end."""
        if running(pid):
            os.kill(pid, signal.SIGTERM)
            running(pid)

    def test_a_runner_that_ignores_an_interrupt_is_killed_with_its_group_after_5_seconds(self):
        temporary = os.path.join(self.tmp, "temporary")
        os.makedirs(temporary)
        exit_code, stdout, stderr, seconds, pids = self.interrupt_runner(IGNORING_RUNNER, "SIGTERM", TMPDIR=temporary)
        self.assertEqual((exit_code, stdout), (143, ""), stderr)
        self.assertEqual(stderr, ["qa-gate-check: interrupted by SIGTERM"])
        self.assertTrue(4.5 <= seconds < 6, seconds)
        self.assertEqual([running(int(pid)) for pid in pids.split()], [False, False])
        self.assertEqual(os.listdir(temporary), [])

    def slow_driver_runner(self, check, owned):
        """The process id of the slow-driver test's inner runner and that test's folder, both under `owned`, found by
        process ancestry: a run_slow.py unpacked by a gate in the folder's temporary/, whose parent is the driver.py in
        that same folder. The folder's ready file must start with that process id (a consistency check only). Fails,
        naming what it saw, when the gate exits or 60 seconds pass first."""
        root = re.escape(owned)
        runner = re.compile(r"\S+ -I -B (%s/[^/ ]+)/temporary/qa-gate-check-[^/ ]+/\.process/scripts/tests/run_slow\.py"
                            % root)
        driver = re.compile(r"\S+ -I -B (%s/[^/ ]+)/driver\.py \S+ timeout SIGINT 7" % root)
        seen = []
        deadline = time.time() + 60
        while check.poll() is None and time.time() < deadline:
            listed = subprocess.run(["ps", "-A", "-ww", "-o", "pid=,ppid=,command="], capture_output=True, text=True)
            processes = {}
            for line in listed.stdout.splitlines():
                fields = line.split(None, 2)
                if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
                    processes[int(fields[0])] = (int(fields[1]), fields[2])
            seen = [command for _, command in processes.values() if owned in command]
            for pid, (parent, command) in processes.items():
                inner = runner.fullmatch(command)
                outer = driver.fullmatch(processes.get(parent, (0, ""))[1])
                ready = os.path.join(inner.group(1), "ready") if inner else ""
                if inner and outer and inner.group(1) == outer.group(1) and os.path.exists(ready) \
                        and os.path.getsize(ready):
                    with open(ready) as f:
                        self.assertEqual(f.read().split()[:1], [str(pid)], "the ready file names another runner")
                    return pid, inner.group(1)
            time.sleep(0.05)
        self.fail("no slow-driver runner under %s before the gate exited (%s); saw %s" % (owned, check.poll(), seen))

    def test_an_interrupt_during_the_slow_driver_test_inside_the_gate_releases_its_runner(self):
        """The gate runs a copy of this runner restricted to the slow-driver test, with an owned TMPDIR and python3
        linked to this interpreter first on PATH. Once that test's inner runner and folder are identified, the gate
        (not its group) gets each stop signal; it must exit, and the runner and the folder must be gone."""
        scripts = os.path.join(self.tree, ".process", "scripts")
        os.makedirs(os.path.join(scripts, "tests"))
        shutil.copy(SCRIPT, os.path.join(scripts, "qa-gate-check.py"))
        shutil.copy2(WRAPPER, os.path.join(scripts, "qa-gate-check"))
        shutil.copy(os.path.abspath(__file__), os.path.join(scripts, "tests", "run_qa_gate_check.py"))
        self.write(os.path.join(scripts, "tests", "run_slow_driver.py"),
                   "import os, runpy, sys\n"
                   "copy = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'run_qa_gate_check.py')\n"
                   "sys.argv = [copy, 'RunnerTests.test_a_runner_past_its_time_fails_g8_and_is_killed_with_its_group']\n"
                   "runpy.run_path(copy, run_name='__main__')\n")
        self.state["names"] = [".process/scripts/tests/run_slow_driver.py"]
        for name, code in (("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129)):
            with self.subTest(signal=name):
                owned = os.path.join(self.tmp, "owned")
                shutil.rmtree(owned, True)  # a fresh owned TMPDIR for each signal's gate
                os.makedirs(owned)
                check = subprocess.Popen(["bash", os.path.join(os.path.dirname(self.script), "qa-gate-check"), "7"],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.tmp,
                                         env=self.environment(TMPDIR=owned))
                pid = None
                try:
                    pid, folder = self.slow_driver_runner(check, owned)
                    check.send_signal(getattr(signal, name))
                    try:
                        stdout, stderr = check.communicate(timeout=30)
                    except subprocess.TimeoutExpired:
                        self.fail("the gate was still running 30 seconds after %s" % name)
                    go_on()
                    self.assertEqual(check.returncode, code, stdout + stderr)
                    self.assertEqual(stderr.splitlines()[-1:], ["qa-gate-check: interrupted by " + name])
                    self.assertEqual((running(pid), os.path.lexists(folder)), (False, False),
                                     "the slow-driver runner %d and its folder %s" % (pid, folder))
                finally:
                    if check.poll() is None:
                        check.kill()
                        check.communicate()
                    if pid is not None:
                        try:
                            os.killpg(pid, signal.SIGKILL)
                        except OSError:
                            # The runner's group has already ended.
                            pass


class QueueReplayTests(GateCase):
    """G18, DoC 8: queue-sim's replay of every open PR, through the fake queue-sim.py module beside the script."""

    def queue(self, *prs):
        self.state["queue"] = {"prs": [dict(number=number, head=head, replay=replay, **more)
                                       for number, head, replay, more in prs]}

    def assert_replayed_and_passes(self, number="7"):
        """queue-sim's simulate ran once, with the checkout root, and every gate passed for `number` as typed."""
        done = self.run_check(number)
        self.assertEqual([call for call in self.calls() if call[0] == "queue-sim"],
                         [["queue-sim", "simulate", self.root]])
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(),
                         ["PR #%s: every scripted gate line passes at %s" % (number, HEAD)] + NEEDS)

    def unmerged(self, why):
        return "G18, DoC 8: queue-sim doesn't merge #7 cleanly at %s (%s)" % (HEAD, why)

    def test_a_clean_queue_replay_at_the_head_passes_g18_and_doc_8(self):
        self.assert_replayed_and_passes()

    def test_a_clean_pr_typed_with_a_leading_zero_passes(self):
        self.assert_replayed_and_passes("07")

    def test_a_clean_replay_of_this_pr_while_another_pr_conflicts_passes(self):
        self.queue((5, STALE, "conflict", {}), (7, HEAD, "clean", {}))
        self.assert_replayed_and_passes()

    def test_a_conflicting_queue_replay_fails_g18_and_doc_8(self):
        self.queue((5, STALE, "clean", {}), (7, HEAD, "conflict", {}))
        self.assert_fails(self.unmerged("#7 %s replay=conflict onto-trunk=clean github=MERGEABLE/CLEAN" % HEAD[:7]))

    def test_a_replay_of_another_sha_sharing_the_heads_prefix_fails_g18_and_doc_8(self):
        other = HEAD[:7] + "f" * 33
        self.queue((7, other, "clean", {}))
        self.assert_fails(self.unmerged("replayed " + other))

    def test_a_conflict_file_name_that_looks_like_a_clean_status_line_fails_g18_and_doc_8(self):
        name = "x\n#7 %s replay=clean onto-trunk=clean github=MERGEABLE/CLEAN" % HEAD[:7]
        self.queue((7, HEAD, "conflict", {"files": [name]}))
        self.assert_fails(self.unmerged("#7 %s replay=conflict onto-trunk=clean github=MERGEABLE/CLEAN" % HEAD[:7]))

    def test_a_pr_missing_from_the_replay_fails_g18_and_doc_8(self):
        self.queue((5, STALE, "clean", {}))
        self.assert_fails(self.unmerged("#7 isn't in the replay"))


class BadInputTests(GateCase):
    def assert_bad(self, message, *args, bare=False):
        done = self.run_check(*args, bare=bare)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertEqual(done.stderr.splitlines(), [message])

    def test_a_queue_sim_failure_exits_2(self):
        self.state["queue"]["failure"] = "origin has no HEAD branch"
        self.assert_bad("qa-gate-check: queue-sim: origin has no HEAD branch")

    def test_a_queue_sim_process_that_cannot_start_exits_2(self):
        self.state["queue"]["oserror"] = [2, "No such file or directory"]
        self.assert_bad("qa-gate-check: queue-sim: No such file or directory")

    def test_any_other_queue_sim_error_exits_2(self):
        self.state["queue"]["error"] = "bad"
        self.assert_bad("qa-gate-check: queue-sim: bad")

    def test_bad_arguments_exit_2(self):
        self.assert_bad(USAGE, "7x")
        self.assert_bad(USAGE, "7", "--no-delivery-check", "x")
        self.assert_bad(USAGE, bare=True)

    def test_no_such_pr_or_a_gh_failure_exits_2(self):
        self.state["view_exit"], self.state["view_error"] = 1, "no pull requests found"
        self.assert_bad("qa-gate-check: gh pr view 7 exited 1: no pull requests found")
        del self.state["view_exit"]
        self.state["checks_exit"], self.state["checks_error"] = 1, "failed to fetch checks: HTTP 502"
        self.assert_bad("qa-gate-check: gh pr checks exited 1: failed to fetch checks: HTTP 502")

    def test_an_unreadable_project_json_exits_2(self):
        self.write(self.project_path, "{")
        done = self.run_check()
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertTrue(done.stderr.startswith("qa-gate-check: %s can't be read" % self.project_path), done.stderr)

    def test_a_fifo_project_json_exits_2_without_waiting(self):
        fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(fifo)
        for link in (False, True):
            with self.subTest(link=link):
                os.remove(self.project_path)
                if link:
                    os.symlink(fifo, self.project_path)
                else:
                    os.mkfifo(self.project_path)
                try:
                    done = self.run_check(timeout=10)
                except subprocess.TimeoutExpired:
                    self.fail("qa-gate-check waited on the FIFO")
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertEqual(done.stderr.splitlines(),
                                 ["qa-gate-check: %s can't be read: not a regular file" % self.project_path])

    def test_a_review_thread_page_with_no_new_cursor_exits_2(self):
        self.state["thread_cursor"] = "c0"
        self.assert_bad("qa-gate-check: gh api graphql gave review-thread cursor c0 twice")
        self.state["thread_cursor"] = None
        self.assert_bad("qa-gate-check: endCursor isn't text")

    def test_a_review_thread_cursor_repeated_after_another_exits_2_before_it_is_requested_again(self):
        self.state["thread_next"] = {"": "A", "A": "B", "B": "A"}
        self.assert_bad("qa-gate-check: gh api graphql gave review-thread cursor A twice")
        cursors = [[arg for arg in call if arg.startswith("after=")] for call in self.calls()
                   if call[1:3] == ["api", "graphql"]]
        self.assertEqual(cursors, [[], ["after=A"], ["after=B"]])


GIT = "/usr/bin/git"
LOCK_PYTHONS = ("/usr/bin/python3", "/opt/homebrew/bin/python3")  # both are required; a missing one fails
LOCK_CASES = [(python, name, code) for python in LOCK_PYTHONS
              for name, code in (("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129))]
LOCK_BYTES = b"a lock this run didn't take\n"
LOCK_TIME = 1000000000 * 10 ** 9  # the earlier lock's mtime, in nanoseconds, so any touch shows
# The clone's reference-transaction hook (#2809's probe): only at "prepared" with refs/remotes/origin/main among its
# "<old> <new> <ref>" lines, while refs/remotes/origin/main.lock is held, it holds the fetch.
REF_UPDATE_HOOK = ('#!/bin/sh\n[ "$1" = prepared ] || { cat >/dev/null; exit 0; }\nhit=\n'
                   'while read -r old new ref; do [ "$ref" = refs/remotes/origin/main ] && hit=1; done\n'
                   '[ -n "$hit" ] || exit 0\n')
LEFT = "qa-gate-check: refs/remotes/origin/main.lock was there before this run; left in place"


def hold(ready,keep_shell=False):
    """Shell lines that write the ready file (this process's id and its parent's) in one step, then sleep in place."""
    wait="sleep 60\nexit 0\n" if keep_shell else "exec sleep 60\n"
    return "printf '%s %s\\n' $$ $PPID > '{0}.tmp'\nmv '{0}.tmp' '{0}'\n".format(ready)+wait


def group_present(leader):
    """Whether process group `leader` still exists; macOS refuses a group of exiting zombies, which counts as present
    (#2809's probe)."""
    try:
        os.killpg(leader, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def owned_group(marker,gate,checkout):
    """Return the marker's group only when its process belongs to this gate's fetch or PR lookup."""
    listing=subprocess.check_output(["ps","-A","-ww","-o","pid=,ppid=,pgid=,command="],text=True)
    processes={}
    for line in listing.splitlines():
        fields=line.split(None,3)
        if len(fields)==4:
            processes[int(fields[0])]=(int(fields[1]),int(fields[2]),fields[3])
    pid,parent=marker
    if pid not in processes or processes[pid][0]!=parent:
        return None
    group=processes[pid][1]
    seen=set()
    matched=False
    while pid in processes and pid not in seen and pid!=gate:
        seen.add(pid)
        parent,_,command=processes[pid]
        if ("git -C "+checkout+" fetch ") in command or ("/bin/gh pr view " in command and os.path.dirname(checkout) in command):
            matched=True
        pid=parent
    return group if pid==gate and matched else None


class RefLockTests(unittest.TestCase):
    """Criteria 1 and 2 of #2889 on #2809's probe fixture: the gate, run through its wrapper in a session of its own
    under each interpreter, is held at one point of its run, gets one stop signal, and is then torn down."""

    def setUp(self):
        go_on()

    def path(self, *parts):
        return os.path.join(self.folder, *parts)

    def write(self, path, text, mode=None):
        """Writes `text` to the fixture file `path`, with its folders, and `mode` when given."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if mode:
            os.chmod(path, mode)

    def git(self, *args):
        return subprocess.run([GIT, *args], env=self.env, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, repository, message):
        self.git("-C", repository, "add", ".")
        self.git("-C", repository, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit",
                 "-q", "-m", message)

    def build(self, python):
        """A fresh fixture: hook-free repositories (empty template, empty global config, no system config), a bare
        remote whose main a pusher moves past the clone's origin/main, and the clone holding project.json and the
        gate; a fake gh answering pr view with the pusher's head; `python` as the python3 first on PATH."""
        if not os.path.exists(python):
            self.fail("incomplete: %s is missing" % python)
        self.folder = os.path.realpath(tempfile.mkdtemp(prefix="ref-lock-"))
        made.append(self.folder)
        self.addCleanup(shutil.rmtree, self.folder, True)
        for name in ("template", "home", "tmp", "bin", "py"):
            os.mkdir(self.path(name))
        self.write(self.path("gitconfig"), "")
        self.env = {"PATH": os.pathsep.join([self.path("py"), self.path("bin"), "/usr/bin", "/bin"]),
                    "HOME": self.path("home"), "TMPDIR": self.path("tmp"), "LANG": "C",
                    "GIT_CONFIG_GLOBAL": self.path("gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}
        template, url = "--template=" + self.path("template"), "file://" + self.path("remote.git")
        self.git("init", "-q", "--bare", template, "-b", "main", self.path("remote.git"))
        self.git("init", "-q", template, "-b", "main", self.path("seed"))
        self.write(self.path("seed", ".process", "project.json"),
                   json.dumps({"repository": {"slug": "fixture/fixture", "defaultBranch": "main"}}))
        self.commit(self.path("seed"), "seed")
        self.git("-C", self.path("seed"), "push", "-q", url, "main")
        self.clone = self.path("clone")
        self.git("clone", "-q", template, "--branch", "main", url, self.clone)
        self.git("clone", "-q", template, "--branch", "main", url, self.path("pusher"))
        self.write(self.path("pusher", "new.txt"), "new\n")
        self.commit(self.path("pusher"), "head")
        self.git("-C", self.path("pusher"), "push", "-q", "origin", "main")
        scripts = os.path.join(self.clone, ".process", "scripts")
        os.makedirs(scripts)
        shutil.copy(SCRIPT, os.path.join(scripts, "qa-gate-check.py"))
        shutil.copy2(WRAPPER, os.path.join(scripts, "qa-gate-check"))
        view = {"headRefOid": self.git("-C", self.path("pusher"), "rev-parse", "HEAD"), "body": "",
                "mergeable": "MERGEABLE", "baseRefName": "main", "closingIssuesReferences": []}
        self.gh("printf '%%s\\n' '%s'\n" % json.dumps(view))
        os.symlink(python, self.path("py", "python3"))
        self.ready = self.path("READY")
        self.target = os.path.join(self.clone, ".git", "refs", "remotes", "origin", "main.lock")
        hook=self.git("-C",self.clone,"rev-parse","--path-format=absolute","--git-path","hooks/reference-transaction")
        self.assertEqual(os.path.realpath(hook),self.path("clone",".git","hooks","reference-transaction"),
                         "inconclusive: inherited hooksPath selects a different hook")

    def gh(self, pr_view):
        """The fake gh: `pr_view`'s shell lines answer gh pr view; any other call fails."""
        self.write(self.path("bin", "gh"), '#!/bin/sh\n[ "$1 $2" = "pr view" ] || exit 1\n' + pr_view, 0o755)

    def lock(self):
        """Writes refs/remotes/origin/main.lock before the gate starts; returns its state."""
        os.makedirs(os.path.dirname(self.target), exist_ok=True)
        with open(self.target, "wb") as f:
            f.write(LOCK_BYTES)
        os.utime(self.target, ns=(LOCK_TIME, LOCK_TIME))
        return self.lock_state()

    def lock_state(self):
        """refs/remotes/origin/main.lock's bytes, inode and mtime, or None when it's gone."""
        if not os.path.lexists(self.target):
            return None
        with open(self.target, "rb") as f:
            return f.read(), os.stat(self.target).st_ino, os.stat(self.target).st_mtime_ns

    def stop_gate(self, name, locked=False,download=False):
        """Starts the gate through its wrapper in a session of its own, waits up to 30 seconds for the ready file (and,
        when `locked`, refs/remotes/origin/main.lock), sends the gate (not its group) signal `name` and waits up to 30
        seconds for its exit. Teardown SIGKILLs the gate's process group and the fetch's (the group of the process the
        ready file names) and fails unless both groups are gone within 5 seconds. Returns (exit code, stderr lines)."""
        self.assertIn(name,("SIGINT","SIGTERM","SIGHUP"),"signal not permitted by this probe")
        with open(self.path("gate.out"), "wb") as out, open(self.path("gate.err"), "wb") as err:
            gate = subprocess.Popen(["bash", os.path.join(self.clone, ".process", "scripts", "qa-gate-check"), "1",
                                     "--no-delivery-check"], cwd=self.folder, env=self.env, start_new_session=True,
                                    stdout=out, stderr=err)
        groups = [gate.pid]
        try:
            deadline = time.time() + 30
            while not (os.path.exists(self.ready) and (not locked or os.path.lexists(self.target))) \
                    and gate.poll() is None and time.time() < deadline:
                time.sleep(0.02)
            if os.path.exists(self.ready):
                with open(self.ready) as f:
                    if download:
                        record=json.load(f)
                        self.assertTrue(record["held"] and "version=2" in record["protocol"].split(":"),
                                        "inconclusive: the pack stream was not held")
                        marker=(record["pid"],record["ppid"])
                    else:
                        marker=tuple(map(int,f.read().split()))
                group=owned_group(marker,gate.pid,self.clone)
                if group is not None:
                    groups.append(group)
            if gate.poll() is not None or len(groups) < 2 or locked and not os.path.lexists(self.target):
                self.fail("the gate wasn't held (exit %s): %s" % (gate.poll(), self.stderr()))
            os.kill(gate.pid, getattr(signal, name))
            code = gate.wait(timeout=30)
            self.before_teardown=self.lock_state()
        finally:
            for leader in groups:
                try:
                    os.killpg(leader, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    # Gone, or (macOS) only exiting zombies are left; the wait below decides.
                    pass
            gate.wait()
            deadline = time.time() + 5
            while any(map(group_present, groups)) and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual([group_present(leader) for leader in groups], [False] * len(groups))
        return code, self.stderr()

    def stderr(self):
        with open(self.path("gate.err"), "rb") as f:
            return f.read().decode("utf-8", "replace").splitlines()

    def test_a_stop_while_the_ref_update_holds_its_lock_leaves_no_lock(self):
        """Criterion 1: the hook holds the fetch at "prepared", with refs/remotes/origin/main.lock taken."""
        for python, name, code in LOCK_CASES:
            with self.subTest(python=python, signal=name):
                self.build(python)
                hook = self.git("-C", self.clone, "rev-parse", "--git-path", "hooks/reference-transaction")
                self.write(os.path.join(self.clone, hook), REF_UPDATE_HOOK + hold(self.ready), 0o755)
                exit_code, lines = self.stop_gate(name, locked=True)
                self.assertEqual((exit_code, lines[-1:]), (code, ["qa-gate-check: interrupted by " + name]), lines)
                self.assertIsNone(self.lock_state())
                self.assertIsNone(self.before_teardown)

    def test_a_stop_while_the_fetch_waits_on_the_remote_leaves_an_earlier_lock_and_reports_it(self):
        """Criterion 2: the clone's upload-pack writes the ready file and never answers, so the fetch is held in the
        transport, before Git tries the lock written before the gate started."""
        for python, name, code in LOCK_CASES:
            with self.subTest(python=python, signal=name):
                self.build(python)
                self.write(self.path("upload-pack"), "#!/bin/sh\n" + hold(self.ready), 0o755)
                self.git("-C", self.clone, "config", "remote.origin.uploadpack", self.path("upload-pack"))
                before = self.lock()
                exit_code, lines = self.stop_gate(name)
                self.assertEqual((exit_code, lines[-2:]), (code, [LEFT, "qa-gate-check: interrupted by " + name]),
                                 lines)
                self.assertEqual(self.lock_state(), before)

    def test_a_stop_before_the_fetch_leaves_an_earlier_lock_and_reports_it(self):
        """Criterion 2: the fake gh holds pr view, so the signal arrives before the gate reaches the fetch."""
        for python, name, code in LOCK_CASES:
            with self.subTest(python=python, signal=name):
                self.build(python)
                self.gh(hold(self.ready,keep_shell=True))
                before = self.lock()
                exit_code, lines = self.stop_gate(name)
                self.assertEqual((exit_code, lines[-2:]), (code, [LEFT, "qa-gate-check: interrupted by " + name]),
                                 lines)
                self.assertEqual(self.lock_state(), before)


def main():
    for number in STOP_SIGNALS:
        signal.signal(number, stop)
    try:
        passed = unittest.main(exit=False).result.wasSuccessful()
    except KeyboardInterrupt:
        passed = False
    for folder in made:
        shutil.rmtree(folder, True)
    if stopped:
        print("interrupted by %s" % signal.Signals(stopped[0]).name, file=sys.stderr)
        return 128 + stopped[0]
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
