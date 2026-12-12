"""Focused adapter contract tests; fake scripts never evaluate shell commands.

python3 -I -B run_kit_hooks.py [--red-stub | --source <artifact hooks folder>]
The red stub has the entry-point signature but deliberately emits unwired output.
Each subtest is one hook invocation and one observable contract.
"""
import contextlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import signal
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock as mock

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
RED = "--red-stub" in sys.argv
if RED:
    sys.argv.remove("--red-stub")
if "--source" in sys.argv:
    index = sys.argv.index("--source")
    SOURCE = Path(sys.argv.pop(index + 1))
    sys.argv.pop(index)
# The red commit has only the fixture entry point; after the approved adapter
# lands the identical default command uses real code. Missing code still fails.
RED = RED or not (SOURCE / "commit-check.py").is_file()


class KitHooksTests(unittest.TestCase):
    """Each row exercises the hook main entry point through the launcher."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="kit-hooks-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.hooks = self.root / ".process/adapters/claude/hooks"
        shutil.copytree(SOURCE, self.hooks, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        if RED:
            for name in ("commit-check", "done-guard", "hot-files"):
                shutil.copyfile(HERE / "kit_hook_stub.py", self.hooks / (name + ".py"))
        self.scripts = self.root / ".process/scripts"
        self.scripts.mkdir()
        self.stub = self.root / ".claude/hooks/launch.sh"
        self.stub.parent.mkdir(parents=True)
        shutil.copy2(HERE.parents[4] / ".claude/hooks/launch.sh", self.stub)
        self.calls = self.root / "calls.jsonl"
        self.project({"commitCheck": {"branch": "^work-([1-9][0-9]*)-.+$"}})
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/work-34-change")
        home = self.root/"home"
        home.mkdir(parents=True)
        (home/".process").symlink_to(self.root/".process",target_is_directory=True)
        self.env = dict(os.environ, HOME=str(home), CLAUDE_PROJECT_DIR=str(self.root), PYTHONDONTWRITEBYTECODE="1")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        for key in tuple(self.env):
            if key.startswith("GIT_") or key == "KIT_HOOK_DEADLINE_SECONDS":
                del self.env[key]

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)

    def project(self, value):
        path = self.root / ".process/project.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def fake(self, name, code=0, out=b"", err=b"", mode=0o755, wait=False):
        path = self.scripts / name
        path.write_text("#!" + sys.executable + "\nimport json, os, signal, sys\n"
                        "with open(" + repr(str(self.calls)) + ", 'a') as f:\n"
                        " f.write(json.dumps([sys.argv[1:], os.getcwd()]) + '\\n')\n"
                        + ("signal.pause()\n" if wait else "") +
                        "sys.stdout.buffer.write(" + repr(out) + ")\n"
                        "sys.stderr.buffer.write(" + repr(err) + ")\n"
                        "sys.exit(" + repr(code) + ")\n", encoding="utf-8")
        path.chmod(mode)
        return path

    def payload(self, name, **changes):
        value = {"hook_event_name": "PreToolUse", "cwd": str(self.root),
                 "tool_name": "Bash", "tool_input": {"command": "git push origin HEAD"}}
        if name == "done-guard":
            value = {"hook_event_name": "SessionStart", "cwd": str(self.root)}
        elif name == "hot-files":
            value.update(tool_name="Edit", tool_input={"file_path": "folder/é file.sql"})
        value.update(changes)
        return value

    def invoke(self, name, payload=None):
        if self.calls.exists():
            self.calls.unlink()
        value = self.payload(name) if payload is None else payload
        data = value if isinstance(value, bytes) else json.dumps(value).encode("utf-8")
        result = subprocess.run(["bash", str(self.stub), name,
                                 "open" if name == "done-guard" else "block"], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env,
                                cwd=self.root, timeout=5)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []
        return result, calls

    def failed_child(self, name, started, interrupt=False, record_pid=False):
        """Inject only into the script's live process, after publishing complete readiness.

        Popen returns after exec: its PID is authoritative for cleanup tests, so
        the parent records it synchronously instead of racing a shell's first
        write. Result tests additionally wait for the fixture's complete call
        record. Assertions run outside production's exception handler and before
        fallback teardown, which cannot supply a missing production cleanup.
        """
        if RED:
            return self.invoke(name)[0]
        entry = runpy.run_path(str(self.hooks / "lib/kit.py"))["main"]
        popen = subprocess.Popen
        observed = []
        maximum = float(self.env.get("KIT_HOOK_DEADLINE_SECONDS", "5"))
        def ready_child(*args, **kwargs):
            process = popen(*args, **kwargs)
            if args[0][0] != str(self.scripts / name):
                return process
            self.addCleanup(process.stderr.close)
            self.addCleanup(process.stdout.close)
            self.addCleanup(process.wait, timeout=3)
            self.addCleanup(process.kill)
            if record_pid:
                started.write_text(str(process.pid) + "\n", encoding="ascii")

            def published():
                return started.exists() and started.read_bytes().endswith(b"\n")

            communicate = process.communicate
            def expire(timeout=None):
                until = time.monotonic() + 2
                while not published() and process.poll() is None and time.monotonic() < until:
                    time.sleep(.01)
                handler = signal.getsignal(signal.SIGTERM) if interrupt else None
                bounded = isinstance(timeout, (int, float)) and math.isfinite(timeout) and 0 < timeout <= maximum
                ready = published() and process.poll() is None
                observed.append((timeout, handler, ready, process))
                if not ready or not bounded or (interrupt and not callable(handler)):
                    # Do not manufacture the expected error for a broken production
                    # call. This cap also bounds fixtures parked until cleanup.
                    return communicate(timeout=3)
                if interrupt:
                    handler(signal.SIGTERM, None)
                raise subprocess.TimeoutExpired(args[0], timeout)
            process.communicate = expire
            return process
        out, err = io.StringIO(), io.StringIO()
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(self.payload(name)).encode()))
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(subprocess, "Popen", ready_child), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = entry(name)
        # These failures cannot be swallowed by main() or its child cleanup.
        self.assertTrue(observed, "the script must be invoked")
        for timeout, handler, ready, process in observed:
            self.assertIsInstance(timeout, (int, float), "communicate must receive a finite bounded timeout")
            self.assertTrue(math.isfinite(timeout), "communicate timeout must be finite")
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, maximum)
            self.assertTrue(ready, "the owned child must start before failure injection")
            if interrupt:
                self.assertTrue(callable(handler), "SIGTERM must install owned-child cleanup before communicate")
            self.assertIsNotNone(process.returncode, "production must reap the owned child before returning")
        return subprocess.CompletedProcess([name], code, out.getvalue().encode(), err.getvalue().encode())

    def test_script_results(self):
        """Delegation, exact argv, outputs, statuses, optional config and failure boundaries."""
        for name in ("commit-check", "done-guard", "hot-files"):
            cases = [("pass", 0, b"", b"", 0o755, 0),
                     ("stdout", 0, b"ok\n", b"", 0o755, 0),
                     ("refusal", 1, b"", b"script diagnostic\n", 0o755, 0),
                     ("code2", 2, b"detail\n", b"error\n", 0o755, 0),
                     ("undefined", 7, b"", b"", 0o755, 0),
                     ("signal", -15, b"", b"", 0o755, 0),
                     ("nonexecutable", 0, b"", b"", 0o644, 0),
                     ("invalid-stdout", 0, b"\xff", b"", 0o755, 0),
                     ("invalid-stderr", 0, b"", b"\xff", 0o755, 0),
                     ("timeout", 0, b"", b"", 0o755, True),
                     ("missing", 0, b"", b"", 0o755, 0),
                     ("minimal", 0, b"", b"", 0o755, 0)]
            for label, code, out, err, mode, wait in cases:
                with self.subTest(hook=name, case=label):
                    self.project({} if label == "minimal" else {"commitCheck": {"branch": "^work-([1-9][0-9]*)-.+$"}})
                    path = self.fake(name, code, out, err, mode, wait)
                    if label == "missing":
                        path.unlink()
                    self.env["KIT_HOOK_DEADLINE_SECONDS"] = ".2" if wait else "5"
                    if label == "timeout":
                        if self.calls.exists():
                            self.calls.unlink()
                        result = self.failed_child(name, self.calls)
                        calls = [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []
                    else:
                        result, calls = self.invoke(name)
                    if name == "done-guard":
                        self.assertEqual(result.returncode, 0)
                        self.assertEqual(result.stderr, b"")
                        context = json.loads(result.stdout)["systemMessage"] if result.stdout else ""
                        if label in ("pass", "minimal"):
                            self.assertEqual(context, "")
                        elif code in (0, 1) and label in ("stdout", "refusal"):
                            self.assertEqual(context, (out + err).decode())
                        else:
                            self.assertIn("done-guard", context)
                            self.assertIn("failed", context)
                    elif label in ("pass", "minimal") or (name == "commit-check" and label == "stdout"):
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                    else:
                        self.assertEqual(result.returncode, 2)
                        self.assertIn(name.encode() if code not in (1, 2) else err.strip(), result.stderr)
                    if label in ("missing", "nonexecutable"):
                        self.assertEqual(calls, [])
                    else:
                        self.assertEqual(calls, [[["list"] if name == "hot-files" else [], str(self.root)]])

    def test_event_inputs(self):
        """Matching events fail closed on malformed input; other valid tools do nothing."""
        for name in ("commit-check", "done-guard", "hot-files"):
            self.fake(name)
            for value in (b"", b"\xff", b"{", [], None, 0, "text", {},
                          self.payload(name, cwd=None), self.payload(name, cwd=[])):
                with self.subTest(hook=name, input=value):
                    # None is a JSON null here, not invoke's default sentinel.
                    result, calls = self.invoke(name, json.dumps(value).encode() if value is None else value)
                    self.assertEqual(result.returncode, 0 if name == "done-guard" else 2)
                    self.assertIn(name.encode(), result.stdout + result.stderr)
                    self.assertEqual(calls, [])
            if name != "done-guard":
                for value in ({"tool_name": "Read"}, self.payload(name, tool_input={}),
                              self.payload(name, tool_input=None), self.payload(name, tool_name=[])):
                    with self.subTest(hook=name, input=value):
                        result, calls = self.invoke(name, value)
                        self.assertEqual(result.returncode, 0 if value.get("tool_name") == "Read" else 2)
                        self.assertEqual(calls, [])
                        if value.get("tool_name") == "Read":
                            self.assertEqual((result.stdout, result.stderr), (b"", b""))

    def test_push_commands(self):
        """Only the approved fixed command set invokes commit-check; command cwd is retained."""
        self.fake("commit-check", out=b"success must be suppressed\n")
        for command in ("git push", "'git' 'push' 'origin'", "env X=1 command git push",
                        "command git -c color.ui=false push origin", "git -C . push",
                        "echo hi;git push", "true&&git push", "false||git push", "echo hi|git push",
                        "true\ngit push", "# comment\ngit push"):
            with self.subTest(command=command):
                result, calls = self.invoke("commit-check", self.payload("commit-check", tool_input={"command": command}))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                self.assertEqual(calls, [[[], str(self.root)]])
        for command in ("git status", "git fetch", "echo 'git push'", "printf '%s' 'git push'",
                        "# git push\necho ok", "cat <<'EOF'\ngit push\nEOF\n", "command -v git"):
            with self.subTest(nonpush=command):
                result, calls = self.invoke("commit-check", self.payload("commit-check", tool_input={"command": command}))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                self.assertEqual(calls, [])

    def test_claim_paths_and_identity(self):
        """Claim translation retains canonical paths and the configured branch's task number."""
        path = "folder/é file.sql"
        for tool in ("Write", "Edit", "MultiEdit"):
            for requested in (path, str(self.root / path), "folder/../folder/é file.sql"):
                for task in (34, 35):
                    with self.subTest(tool=tool, path=requested, task=task):
                        self.fake("hot-files", out=(path + "\ttask #" + str(task) + "\tbranch work-35-other\tsession s\n").encode())
                        result, calls = self.invoke("hot-files", self.payload("hot-files", tool_name=tool,
                                                  tool_input={"file_path": requested, "task": task}))
                        self.assertEqual(result.returncode, 0 if task == 34 else 2)
                        self.assertEqual(calls, [[["list"], str(self.root)]])
                        if task == 35:
                            self.assertIn(b"task #35", result.stderr)
        for output in (b"bad\n", b"x\ttask #1\tbranch b\n", b"x\ttask #0\tbranch b\tsession s\n",
                       b"x\ttask #1\tbranch b\tsession s\n" * 2,
                       b"../x\ttask #1\tbranch b\tsession s\n"):
            with self.subTest(malformed=output):
                self.fake("hot-files", out=output)
                result, _ = self.invoke("hot-files")
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"hot-files", result.stderr)
        self.project({})
        self.fake("hot-files", out=(path + "\ttask #34\tbranch work-34-change\tsession s\n").encode())
        result, _ = self.invoke("hot-files")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"identity", result.stderr)

    def test_command_cwd_and_project_precedence(self):
        """The selected script runs at the command cwd, never the adapter installation cwd."""
        other = self.root / "other repository"
        other.mkdir()
        nested = other / "nested"
        nested.mkdir()
        self.fake("commit-check")
        for command, cwd in (("git -C 'other repository' push", other),
                             ("git -C 'other repository' -C nested -c key=value push", nested),
                             ("env -C 'other repository' git push", other),
                             ("cd 'other repository' && git push", other),
                             ("git -C'other repository' push", other),
                             ("git -ckey=value push", self.root)):
            with self.subTest(command=command):
                result, calls = self.invoke("commit-check", self.payload("commit-check", tool_input={"command": command}))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                self.assertEqual(calls, [[[], str(cwd)]])
        for name in ("commit-check", "done-guard", "hot-files"):
            self.fake(name)
            del self.env["CLAUDE_PROJECT_DIR"]
            with self.subTest(fallback=name):
                result, calls = self.invoke(name, self.payload(name, cwd=str(nested)))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                self.assertEqual(calls, [[["list"] if name == "hot-files" else [], str(nested)]])
            self.env["CLAUDE_PROJECT_DIR"] = str(other)
            with self.subTest(precedence=name):
                result, calls = self.invoke(name)
                self.assertEqual(result.returncode, 0 if name == "done-guard" else 2)
                self.assertIn(name.encode(), result.stdout + result.stderr)
                self.assertEqual(calls, [])
            self.env["CLAUDE_PROJECT_DIR"] = str(self.root)

    def test_identity_and_claim_boundaries(self):
        """Only matching paths require identity; configured regex/capture and canonical aliases hold."""
        path = "folder/é file.sql"
        self.fake("hot-files", out=(path + "\ttask #34\tbranch work-34-change\tsession s\n").encode())
        for config in (None, [], "", 0, {"commitCheck": None}, {"commitCheck": {"branch": []}},
                       {"commitCheck": {"branch": "["}}, {"commitCheck": {"branch": "work-34-change"}},
                       {"commitCheck": {"branch": "^other-([1-9][0-9]*)-.+$"}}):
            with self.subTest(config=config):
                self.project(config)
                result, _ = self.invoke("hot-files")
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"hot-files", result.stderr)
        self.project({})
        with self.subTest(unrelated=True):
            result, _ = self.invoke("hot-files", self.payload("hot-files", tool_input={"file_path": "other.sql"}))
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        self.project({"commitCheck": {"branch": "^work-([1-9][0-9]*)-.+$"}})
        (self.root / "folder").mkdir()
        (self.root / "alias").symlink_to(self.root / "folder", target_is_directory=True)
        with self.subTest(alias=True):
            result, _ = self.invoke("hot-files", self.payload("hot-files", tool_input={"file_path": "alias/é file.sql"}))
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        self.git("symbolic-ref", "HEAD", "refs/heads/work-35-change")
        with self.subTest(actual_branch=True):
            result, _ = self.invoke("hot-files")
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"task #34", result.stderr)

    def test_timeout_owns_cleanup(self):
        """Timeout kills/reaps the created process without touching an unrelated child."""
        bystander = subprocess.Popen([sys.executable, "-c", "import signal,sys; signal.alarm(15); sys.stdin.read()"],
                                     stdin=subprocess.PIPE, start_new_session=True)
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.terminate)
        self.addCleanup(bystander.stdin.close)
        for name in ("commit-check", "done-guard", "hot-files"):
            with self.subTest(hook=name):
                pidfile = self.root / "pid"
                if pidfile.exists():
                    pidfile.unlink()
                self.fake(name, wait=True)
                self.env["KIT_HOOK_DEADLINE_SECONDS"] = ".3"
                result = self.failed_child(name, pidfile, record_pid=True)
                self.assertTrue(pidfile.exists(), repr((result.returncode, result.stdout, result.stderr)))
                pid = int(pidfile.read_text())
                self.assertEqual(result.returncode, 0 if name == "done-guard" else 2)
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                self.assertIsNone(bystander.poll())

    def test_minimal_real_scripts(self):
        """The adapters invoke real kit scripts with no optional project keys, in a synthetic repository."""
        source_scripts = HERE.parents[3] / "scripts"
        self.project({})
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty",
                 "-qm", "fixture\n\nLane: High")
        self.git("branch", "main")
        for name in ("commit-check", "done-guard", "hot-files"):
            for suffix in ("", ".py"):
                shutil.copy2(source_scripts / (name + suffix), self.scripts / (name + suffix))
            with self.subTest(hook=name):
                result, _ = self.invoke(name)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_interrupt_owns_cleanup(self):
        """An interrupted core cleans up only its own child before applying block/open policy."""
        bystander = subprocess.Popen([sys.executable, "-c", "import signal,sys; signal.alarm(15); sys.stdin.read()"],
                                     stdin=subprocess.PIPE, start_new_session=True)
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.terminate)
        self.addCleanup(bystander.stdin.close)
        for name in ("commit-check", "done-guard", "hot-files"):
            with self.subTest(hook=name):
                pidfile = self.root / (name + ".pid")
                self.fake(name, wait=True)
                result = self.failed_child(name, pidfile, interrupt=True, record_pid=True)
                script_pid = int(pidfile.read_text()) if pidfile.exists() else None
                try:
                    self.assertIsNotNone(script_pid, "script was never invoked")
                    self.assertEqual(result.returncode, 0 if name == "done-guard" else 2)
                    self.assertIn(name.encode(), result.stdout + result.stderr)
                    with self.assertRaises(ProcessLookupError):
                        os.kill(script_pid, 0)
                    self.assertIsNone(bystander.poll())
                finally:
                    if script_pid is not None:
                        try:
                            os.kill(script_pid, signal.SIGKILL)
                        except ProcessLookupError:
                            # The owned child may already have exited during production cleanup.
                            pass

    def test_waiting_fixture_lives_until_cleanup(self):
        """The failure fixture must not race cleanup by exiting on its own timer."""
        script = self.fake("commit-check", wait=True)
        process = subprocess.Popen([str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
        self.addCleanup(process.wait, timeout=3)
        self.addCleanup(process.kill)
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(timeout=1)

    def test_failure_waits_for_complete_call_record(self):
        """Opening the call log does not publish a complete invocation."""
        script = self.scripts / "commit-check"
        script.write_text("#!" + sys.executable + "\nimport signal\nsignal.pause()\n", encoding="utf-8")
        script.chmod(0o755)
        self.calls.write_bytes(b"")
        with mock.patch.object(time, "sleep", lambda _: self.calls.write_bytes(b"[]\n")):
            self.failed_child("commit-check", self.calls)
        self.assertEqual(self.calls.read_bytes(), b"[]\n")

    def test_failure_targets_script_after_project_lookup(self):
        """Repository discovery must finish before injecting the script failure."""
        del self.env["CLAUDE_PROJECT_DIR"]
        self.fake("commit-check", wait=True)
        self.failed_child("commit-check", self.calls)
        self.assertEqual(json.loads(self.calls.read_text()), [[], str(self.root)])

    def test_failure_rejects_an_exited_child(self):
        """A complete marker cannot stand in for a live owned child."""
        script = self.scripts / "commit-check"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        self.calls.write_bytes(b"[]\n")
        popen = subprocess.Popen

        def exited_child(*args, **kwargs):
            process = popen(*args, **kwargs)
            process.wait(timeout=2)
            return process

        with mock.patch.object(subprocess, "Popen", exited_child):
            with self.assertRaisesRegex(AssertionError, "the owned child must start before failure injection"):
                self.failed_child("commit-check", self.calls)

    def test_unpublished_child_does_not_receive_interrupt(self):
        """Readiness failure must not invoke the installed interruption handler."""
        script = self.scripts / "commit-check"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        self.calls.write_bytes(b"")
        handler = mock.Mock()
        with mock.patch.object(signal, "getsignal", return_value=handler):
            with self.assertRaisesRegex(AssertionError, "the owned child must start before failure injection"):
                self.failed_child("commit-check", self.calls, interrupt=True)
        handler.assert_not_called()

    def test_rules_stay_in_scripts(self):
        """Structural mutation-red: script-specific rule markers must not appear in adapter code."""
        sources = [self.hooks / (name + ".py") for name in ("commit-check", "done-guard", "hot-files")]
        if not RED:
            sources.append(self.hooks / "lib/kit.py")
        for path in sources:
            with self.subTest(path=path.name):
                content = path.read_text(encoding="utf-8")
                for rule in ("Lane:", "closedByPullRequestsReferences", "hot-files.json", "multipli"):
                    self.assertNotIn(rule, content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
