"""Tests for ../capture-screens.sh (#2476). Most tests run the real wrapper as a subprocess inside a throwaway git
repository (a tracked file, `AGENTS.md`, `.next` and `test-results`, plus a copy of the three scripts) with the two
external commands replaced by the stubs in capture-screens-stubs/ through the CAPTURE_SCREENS_* test seams, so the real
argument parsing, signal handlers, process-group stop and cleanup run. Nothing here needs node_modules, since
preflight.py and run_checks.py run every run_*.py in a fresh worktree before `pnpm install`; the tests that run the
real capture_screens.mjs with real Playwright (Chromium) are in integration_capture_screens.py, which they don't
discover. Each TestCase class covers one criterion of the issue, named in its docstring.

Usage: python3 -I -B run_capture_screens.py
"""
import fcntl
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as capture-screens.sh's -B
SCRIPTS = os.path.abspath(os.path.join(here, ".."))
ROOT = os.path.abspath(os.path.join(SCRIPTS, "..", ".."))
STUBS = os.path.join(here, "capture-screens-stubs")
WIDTHS = (390, 768, 924, 1024, 1280)
SEAMS = ("CAPTURE_SCREENS_SERVER_COMMAND", "CAPTURE_SCREENS_CAPTURE_COMMAND", "CAPTURE_SCREENS_PORTS")
_loaded = []


def module():
    """capture_screens.py from the folder of the scripts under test."""
    if not _loaded:
        spec = importlib.util.spec_from_file_location("capture_screens", os.path.join(SCRIPTS, "capture_screens.py"))
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        _loaded.append(loaded)
    return _loaded[0]


def test_root():
    path = os.environ.get("TMPDIR")
    return path if path and os.path.isdir(path) else tempfile.gettempdir()


def git(repo, *args):
    result = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True)
    assert result.returncode == 0, result.stderr
    return result.stdout


def alive(pid):
    """Running: a process that has exited but isn't reaped yet (a zombie, for an orphan until launchd reaps it) is
    gone. `ps` gives the state; without `ps` (a sandbox may refuse it) only the signal-0 probe is available."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], stdout=subprocess.PIPE,
                               universal_newlines=True).stdout.strip()
    except OSError:
        return True
    return state != "" and not state.startswith("Z")


def wait_for(path, seconds=30):
    deadline = time.monotonic() + seconds
    while not os.path.exists(path):
        if time.monotonic() > deadline:
            raise AssertionError("no %s within %d s" % (path, seconds))
        time.sleep(0.05)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class CaptureCase(unittest.TestCase):
    """A throwaway repository, a scratch location of its own and helpers to run the wrapper in them."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="capture-screens-test-", dir=test_root()))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.addCleanup(self.stop_stubs)
        self.repo = os.path.join(self.base, "repo")
        self.scratch = os.path.join(self.base, "scratch")
        os.makedirs(self.scratch)
        self.records, self.procs, self.sockets, self.unrelated = [], [], [], []
        for name in ("capture-screens.sh", "capture_screens.py", "capture_screens.mjs"):
            source = os.path.join(SCRIPTS, name)
            self.assertTrue(os.path.isfile(source), "missing " + source)
            os.makedirs(os.path.join(self.repo, ".claude", "scripts"), exist_ok=True)
            shutil.copy(source, os.path.join(self.repo, ".claude", "scripts", name))
        for name, text in (("tracked.txt", "tracked\n"), ("AGENTS.md", "agents\n"), (".next/cache.txt", "next\n"),
                           ("test-results/result.txt", "result\n"), ("web/package.json", "{}\n")):
            os.makedirs(os.path.dirname(os.path.join(self.repo, name)), exist_ok=True)
            with open(os.path.join(self.repo, name), "w") as handle:
                handle.write(text)
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.before = git(self.repo, "status", "--porcelain")
        self.assertEqual("", self.before)

    def stop_stubs(self):
        """Stop any stub a failing test left behind, by the PIDs the stubs recorded and the test started."""
        for record in self.records:
            for start in self.starts(record):
                for pid in (start["pid"], start["child"], start["stubborn"]):
                    if pid and alive(pid):
                        os.kill(pid, 9)
        for proc in self.procs + self.unrelated:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        for held in self.sockets:
            held.close()

    def record(self):
        folder = tempfile.mkdtemp(dir=self.base)
        self.records.append(folder)
        return folder

    @staticmethod
    def starts(record):
        path = os.path.join(record, "starts.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def listener(self, port=0):
        held = socket.socket()
        held.bind(("127.0.0.1", port))
        held.listen(8)
        self.sockets.append(held)
        return held, held.getsockname()[1]

    def start(self, args, record=None, server="answer", capture="ok", capture_args=(), ports=None, server_args=()):
        """Popen the wrapper in the repository with the stubs; `record` is the server stub's record folder."""
        record = record or self.record()
        out = tempfile.mkdtemp(dir=self.base)
        env = {k: v for k, v in os.environ.items() if k not in SEAMS}
        env["TMPDIR"] = self.scratch
        env["CAPTURE_SCREENS_SERVER_COMMAND"] = json.dumps(
            ["python3", "-I", "-B", os.path.join(STUBS, "stub_server.py"), server, "{port}", record] +
            list(server_args))
        env["CAPTURE_SCREENS_CAPTURE_COMMAND"] = json.dumps(
            ["python3", "-I", "-B", os.path.join(STUBS, "stub_capture.py"), "{url}", "{out}", "{slug}", "{state}",
             capture] + list(capture_args))
        if ports:
            env["CAPTURE_SCREENS_PORTS"] = ",".join(str(port) for port in ports)
        proc = subprocess.Popen(["bash", os.path.join(self.repo, ".claude", "scripts", "capture-screens.sh")] +
                                ([] if "--out" in args else ["--out", out]) + list(args), cwd=self.repo,
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.procs.append(proc)
        proc.record, proc.out = record, out
        return proc

    def finish(self, proc, seconds=60):
        out, err = proc.communicate(timeout=seconds)
        return proc.returncode, out.splitlines(), err

    def run_script(self, args, **options):
        return self.finish(self.start(args, **options))

    def assertCleanedUp(self, record):
        """Every server this run started, and the child in its group, is gone, so is its scratch folder, and the
        tree's status is unchanged."""
        starts = self.starts(record)
        self.assertTrue(starts, "no server was started")
        for start in starts:
            self.assertFalse(alive(start["pid"]), "server %d still runs" % start["pid"])
            self.assertFalse(alive(start["child"]), "server child %d still runs" % start["child"])
            if start["stubborn"]:
                self.assertFalse(alive(start["stubborn"]), "SIGTERM-ignoring child %d still runs" % start["stubborn"])
            self.assertFalse(os.path.exists(os.path.dirname(start["cwd"])), "scratch copy left behind")
        self.assertEqual(self.before, git(self.repo, "status", "--porcelain"))


class RouteCaptureTests(CaptureCase):
    """Criterion 1: a scratch copy, a free port the script chooses, the wait for the page, five PNGs with the state in
    each name, each path printed."""

    def test_it_prints_five_png_paths_one_per_width_with_the_state_in_each_name(self):
        proc = self.start(["/account", "--state", "empty"])
        code, lines, err = self.finish(proc)
        self.assertEqual(0, code, err)
        self.assertEqual([os.path.join(proc.out, "account--empty--%d.png" % width) for width in WIDTHS], lines)
        self.assertTrue(all(os.path.isfile(line) for line in lines))

    def test_it_serves_a_scratch_copy_without_the_excluded_names(self):
        proc = self.start(["/"])
        self.assertEqual(0, self.finish(proc)[0])
        (start,) = self.starts(proc.record)
        self.assertEqual("web", os.path.basename(start["cwd"]))
        self.assertNotEqual(self.repo, os.path.dirname(start["cwd"]))
        self.assertIn("tracked.txt", start["listing"])
        for name in (".next", "test-results", "AGENTS.md"):
            self.assertNotIn(name, start["listing"])

    def test_it_waits_for_the_page_on_a_port_it_reserved_itself(self):
        proc = self.start(["/"], server="answer-late")  # the capture stub fetches the URL first and fails if unanswered
        code, lines, err = self.finish(proc)
        self.assertEqual(0, code, err)
        (start,) = self.starts(proc.record)
        self.assertGreater(start["port"], 1024)
        self.assertTrue(os.path.exists(os.path.join(self.scratch, "capture-screens-ports", "%d.lock" % start["port"])))

    def test_bad_usage_exits_64_with_the_usage_line(self):
        for args in ([], ["no-slash"], ["/", "--state", "Bad_State"], ["/", "--state"], ["/", "--timeout", "0"],
                     ["/", "/again"]):
            with self.subTest(args=args):
                proc = self.start(args)
                code, lines, err = self.finish(proc)
                self.assertEqual(64, code)
                self.assertIn("usage: capture-screens.sh <route>", err)
                self.assertEqual([], self.starts(proc.record))

    def test_an_out_folder_inside_the_tree_is_refused_and_the_tree_not_written(self):
        inside = os.path.join(self.repo, "shots")
        code, lines, err = self.run_script(["/", "--out", inside])
        self.assertEqual(64, code)
        self.assertIn("outside the working tree", err)
        self.assertFalse(os.path.exists(inside))
        self.assertEqual(self.before, git(self.repo, "status", "--porcelain"))

    def test_the_scratch_location_uses_tmpdir_when_it_is_a_folder(self):
        self.assertEqual(self.scratch, module().scratch_root({"TMPDIR": self.scratch}))

    def test_the_scratch_location_is_the_temp_folder_otherwise(self):
        for env in ({}, {"TMPDIR": os.path.join(self.base, "missing")}):
            self.assertEqual(tempfile.gettempdir(), module().scratch_root(env))


class IndependenceTests(unittest.TestCase):
    """preflight.py and run_checks.py run this runner in a fresh worktree before `pnpm install`: nothing here may
    launch the real capture_screens.mjs, which needs node, Playwright and Chromium; those tests live in
    integration_capture_screens.py, a name they don't discover."""

    def test_no_test_here_runs_node_or_playwright(self):
        with open(os.path.join(here, "run_capture_screens.py")) as handle:
            text = handle.read()
        # written in pieces so this file doesn't contain them
        for needle in ('"no' + 'de"', "@play" + "wright/test", "chromium" + ".launch", "RealPlay" + "wrightTests"):
            self.assertNotIn(needle, text)


class CleanupTests(CaptureCase):
    """Criterion 2: after the run ends, fails or is interrupted, only its own server is stopped, its scratch copy is
    removed and the tree's git status is unchanged."""

    def test_after_a_finished_run(self):
        proc = self.start(["/"])
        self.assertEqual(0, self.finish(proc)[0])
        self.assertCleanedUp(proc.record)

    def test_a_group_member_that_ignores_sigterm_is_killed_after_a_finished_run(self):
        proc = self.start(["/"], server_args=["stubborn"])
        self.assertEqual(0, self.finish(proc)[0])
        self.assertCleanedUp(proc.record)
        self.assertTrue(self.starts(proc.record)[0]["stubborn"])

    def test_a_group_member_that_ignores_sigterm_is_killed_after_a_bind_failure(self):
        proc = self.start(["/"], server="exit-eaddrinuse", ports=[free_port(), free_port()], server_args=["stubborn"])
        self.assertEqual(0, self.finish(proc)[0])
        self.assertEqual(2, len(self.starts(proc.record)))
        self.assertCleanedUp(proc.record)

    def test_after_a_failed_run(self):
        proc = self.start(["/"], capture="fail")
        self.assertEqual(5, self.finish(proc)[0])
        self.assertCleanedUp(proc.record)

    def test_after_an_interrupt_while_waiting_for_the_server(self):
        proc = self.start(["/", "--timeout", "60"], server="never-listen")
        wait_for(os.path.join(proc.record, "starts.jsonl"))
        proc.send_signal(2)
        self.assertEqual(130, self.finish(proc)[0])
        self.assertCleanedUp(proc.record)

    def test_after_a_terminate_while_capturing(self):
        pid_file = os.path.join(self.base, "capture.pid")
        proc = self.start(["/"], capture="hang", capture_args=[pid_file])
        wait_for(pid_file)
        with open(pid_file) as handle:
            capture_pid = int(handle.read())
        proc.send_signal(15)
        self.assertEqual(143, self.finish(proc)[0])
        self.assertFalse(alive(capture_pid))
        self.assertCleanedUp(proc.record)

    def test_an_unrelated_server_with_the_same_command_line_keeps_running(self):
        record = self.record()
        unrelated = subprocess.Popen(["python3", "-I", "-B", os.path.join(STUBS, "stub_server.py"), "answer",
                                      str(free_port()), record])
        self.unrelated.append(unrelated)
        wait_for(os.path.join(record, "starts.jsonl"))
        self.assertEqual(0, self.run_script(["/"])[0])
        self.assertIsNone(unrelated.poll())
        self.assertTrue(alive(unrelated.pid))

    def test_the_source_never_matches_processes_by_name(self):
        for name in ("capture_screens.py", "capture-screens.sh", "capture_screens.mjs"):
            with open(os.path.join(SCRIPTS, name)) as handle:
                text = handle.read()
            self.assertNotIn("pkill", text, name)
            self.assertNotIn("killall", text, name)


class FailureTests(CaptureCase):
    """Criterion 3: no free port, a server that never answers within the timeout and a Playwright failure each exit
    nonzero naming the cause, with the server stopped."""

    def test_no_free_port_exits_3_and_starts_no_server(self):
        ports = [self.listener()[1], self.listener()[1]]
        proc = self.start(["/"], ports=ports)
        code, lines, err = self.finish(proc)
        self.assertEqual(3, code)
        self.assertIn("no free port", err)
        self.assertEqual([], self.starts(proc.record))

    def test_a_server_that_never_listens_exits_4_naming_the_timeout(self):
        proc = self.start(["/", "--timeout", "2"], server="never-listen")
        code, lines, err = self.finish(proc)
        self.assertEqual(4, code)
        self.assertIn("did not answer", err)
        self.assertIn("within 2 s", err)
        self.assertCleanedUp(proc.record)

    def test_a_server_that_accepts_and_never_answers_exits_4_within_the_deadline(self):
        started = time.monotonic()
        proc = self.start(["/", "--timeout", "3"], server="accept-and-hang")
        code, lines, err = self.finish(proc)
        self.assertEqual(4, code)
        self.assertLess(time.monotonic() - started, 6)
        self.assertIn("within 3 s", err)
        self.assertCleanedUp(proc.record)

    def test_a_redirect_is_an_answer_the_readiness_probe_does_not_follow(self):
        stamp = os.path.join(self.base, "capture.stamp")
        proc = self.start(["/", "--timeout", "10"], server="redirect-chain", capture="stamp", capture_args=[stamp])
        code, lines, err = self.finish(proc)
        self.assertEqual(0, code, err)
        with open(stamp) as handle:
            ready = float(handle.read())
        # following the chain takes 4 x 1.5 s; the first 302 alone takes 1.5 s
        self.assertLess(ready - self.starts(proc.record)[0]["at"], 3)

    def test_an_answer_that_arrives_after_the_deadline_is_not_accepted(self):
        stamp = os.path.join(self.base, "capture.stamp")
        proc = self.start(["/", "--timeout", "3"], server="trickle", capture="stamp", capture_args=[stamp])
        code, lines, err = self.finish(proc)
        self.assertEqual(4, code)
        self.assertIn("within 3 s", err)
        self.assertFalse(os.path.exists(stamp), "capture started on a late answer")
        self.assertCleanedUp(proc.record)

    def test_a_playwright_failure_exits_5_naming_it(self):
        proc = self.start(["/"], capture="fail")
        code, lines, err = self.finish(proc)
        self.assertEqual(5, code)
        self.assertIn("Playwright failed: stub capture failed", err)
        self.assertCleanedUp(proc.record)


class ConcurrentRunTests(CaptureCase):
    """Criterion 4: two runs at once each use their own port and folder, and neither stops the other's server."""

    def start_pair(self, ports=None):
        runs = []
        for number in range(2):
            record = self.record()
            go = os.path.join(self.base, "go-%d" % number)
            proc = self.start(["/"], record=record, capture="after-peer", capture_args=[go, record], ports=ports)
            proc.go = go
            runs.append(proc)
        for proc in runs:
            wait_for(proc.go + ".waiting")
        return runs

    def test_two_runs_use_their_own_ports_and_folders_and_the_first_end_leaves_the_second_server_up(self):
        first, second = self.start_pair()
        a, b = self.starts(first.record)[0], self.starts(second.record)[0]
        self.assertNotEqual(a["port"], b["port"])
        self.assertNotEqual(os.path.dirname(a["cwd"]), os.path.dirname(b["cwd"]))
        open(first.go, "w").close()
        self.assertEqual(0, self.finish(first)[0])
        self.assertFalse(alive(a["pid"]))
        self.assertTrue(alive(b["pid"]))
        open(second.go, "w").close()
        code, lines, err = self.finish(second)
        self.assertEqual(0, code, err)
        self.assertEqual(5, len(lines))

    def test_two_runs_offered_the_same_two_ports_take_one_each(self):
        ports = [free_port(), free_port()]
        runs = self.start_pair(ports=ports)
        for proc in runs:
            open(proc.go, "w").close()
        results = [self.finish(proc) for proc in runs]
        self.assertEqual([0, 0], [result[0] for result in results], [result[2] for result in results])
        self.assertEqual([5, 5], [len(result[1]) for result in results])
        self.assertEqual(sorted(ports), sorted(self.starts(proc.record)[0]["port"] for proc in runs))

    def test_a_listener_outside_the_script_is_skipped_and_left_open(self):
        held, taken = self.listener()
        free = free_port()
        proc = self.start(["/"], ports=[taken, free])
        code, lines, err = self.finish(proc)
        self.assertEqual(0, code, err)
        self.assertEqual([free], [start["port"] for start in self.starts(proc.record)])
        socket.create_connection(("127.0.0.1", taken), timeout=2).close()
        self.assertGreaterEqual(held.fileno(), 0)

    def test_a_port_another_run_has_reserved_is_skipped_though_nothing_listens_on_it(self):
        reserved, free = free_port(), free_port()
        os.makedirs(os.path.join(self.scratch, "capture-screens-ports"))
        with open(os.path.join(self.scratch, "capture-screens-ports", "%d.lock" % reserved), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = self.start(["/"], ports=[reserved, free])
            code, lines, err = self.finish(proc)
        self.assertEqual(0, code, err)
        self.assertEqual([free], [start["port"] for start in self.starts(proc.record)])

    def test_a_port_taken_between_reservation_and_bind_is_retried_on_the_next_one(self):
        ports = [free_port(), free_port()]
        proc = self.start(["/"], server="exit-eaddrinuse", ports=ports)
        code, lines, err = self.finish(proc)
        self.assertEqual(0, code, err)
        self.assertEqual(ports, [start["port"] for start in self.starts(proc.record)])
        self.assertEqual(5, len(lines))


class DocumentationTests(unittest.TestCase):
    """Criterion 5: the design-fidelity skill and the designer agent name the script and no longer have an agent
    choose a port or save a PID; the mirrors match."""

    FILES = (".claude/skills/design-fidelity/SKILL.md", ".github/skills/design-fidelity/SKILL.md",
             ".claude/agents/designer.md", ".github/agents/designer.agent.md")
    OLD = ("own ports", "`$!`", "only that PID", "scratch Playwright script")

    def test_both_files_and_their_mirrors_name_the_script_and_drop_the_manual_steps(self):
        for name in self.FILES:
            with open(os.path.join(ROOT, name)) as handle:
                text = handle.read()
            with self.subTest(name):
                self.assertIn(".claude/scripts/capture-screens.sh", text)
                for old in self.OLD:
                    self.assertNotIn(old, text)

    def test_the_mirrors_match(self):
        result = subprocess.run(["bash", os.path.join(SCRIPTS, "check-mirrors.sh")], cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(0, result.returncode, result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
