"""Tests for the stubs at .claude/hooks/ (#1771): each file the settings name runs the Claude adapter's hook of the
same name, passes its arguments, stdin and exit code through, and fails the way its hook's policy says when the adapter
file is missing. Fixtures are temporary checkouts; the real stubs are copied into them.

Usage: python3 -I -B run_stubs.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(here)))))
STUBS = ("brief-checked.sh", "message-times.sh", "no-scripted-replace.sh", "launch.sh", "guardrail-integrity.sh",
         "session-state.sh", "registry-reminder.sh")
FAKE = '#!/usr/bin/env bash\nprintf "args:%s\\n" "$*"\ncat\nexit "${FAKE_EXIT:-0}"\n'
BLOCKING = ("brief-checked.sh", "message-times.sh", "no-scripted-replace.sh")


class StubCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.makedirs(os.path.join(self.tmp, ".claude", "hooks"))
        self.home = os.path.join(self.tmp, "home")
        release = os.path.join(self.home, ".process")
        self.adapters = os.path.join(release, "adapters", "claude", "hooks")
        os.makedirs(self.adapters)

    def install(self, name, adapter=True):
        stub = os.path.join(self.tmp, ".claude", "hooks", name)
        shutil.copy(os.path.join(root, ".claude", "hooks", name), stub)
        if adapter:
            path = os.path.join(self.adapters, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(FAKE)
        return stub

    def run_stub(self, stub, args=(), stdin="", exit_code=0, cwd=None):
        env = {"PATH": os.environ["PATH"], "HOME": self.home, "FAKE_EXIT": str(exit_code)}
        return subprocess.run(["bash", stub, *args], input=stdin, capture_output=True, text=True, env=env, cwd=cwd,
                              timeout=20)


class RunsTheAdapterTests(StubCase):
    def test_each_stub_passes_arguments_and_stdin_to_the_adapter(self):
        for name in STUBS:
            with self.subTest(stub=name):
                done = self.run_stub(self.install(name), ["a b", "", "ü"], "in\n")
                self.assertEqual(done.stdout, "args:a b  ü\nin\n")

    def test_each_stub_exits_with_the_adapters_code(self):
        for name in STUBS:
            for code in (0, 2, 7):
                with self.subTest(stub=name, code=code):
                    self.assertEqual(self.run_stub(self.install(name), exit_code=code).returncode, code)

    def test_a_relative_stub_path_from_another_folder_finds_the_adapter(self):
        self.install("brief-checked.sh")
        other = os.path.join(self.tmp, "elsewhere")
        os.mkdir(other)
        done = self.run_stub("../.claude/hooks/brief-checked.sh", ["x"], "i", cwd=other)
        self.assertEqual(done.stdout, "args:x\ni")


class MissingAdapterTests(StubCase):
    def missing(self, name, folder=False):
        stub = self.install(name, adapter=False)
        if folder:
            os.mkdir(os.path.join(self.adapters, name))
        return self.run_stub(stub, ["x", "block"], "{}")

    def test_a_blocking_hook_refuses_with_exit_2_and_names_the_adapter(self):
        for name in BLOCKING:
            for folder in (False, True):
                with self.subTest(stub=name, folder=folder):
                    done = self.missing(name, folder)
                    self.assertEqual(done.returncode, 2)
                    self.assertIn(".process/adapters/claude/hooks/" + name, done.stderr)
                    self.assertEqual(done.stdout, "")

    def test_launch_blocks_for_block_and_skips_for_open(self):
        stub = self.install("launch.sh", adapter=False)
        blocked = self.run_stub(stub, ["command-guard", "block"])
        self.assertEqual((blocked.returncode, blocked.stdout), (2, ""))
        self.assertIn(".process/adapters/claude/hooks/launch.sh", blocked.stderr)
        skipped = self.run_stub(stub, ["reply-times", "open"])
        self.assertEqual(skipped.returncode, 0)
        self.assertEqual(json.loads(skipped.stdout), {"systemMessage": "launch.sh hook failed; check skipped"})

    def test_guardrail_integrity_stops_the_session_and_denies_pre_tool_use(self):
        stub = self.install("guardrail-integrity.sh", adapter=False)
        pre = json.loads(self.run_stub(stub, stdin='{"hook_event_name": "PreToolUse"}').stdout)
        self.assertIs(pre["continue"], False)
        self.assertEqual(pre["hookSpecificOutput"]["permissionDecision"], "deny")
        start = self.run_stub(stub, stdin='{"hook_event_name": "SessionStart"}')
        self.assertEqual((start.returncode, json.loads(start.stdout)["continue"]), (0, False))
        self.assertNotIn("hookSpecificOutput", json.loads(start.stdout))

    def test_the_session_start_and_reminder_hooks_go_on_with_a_note(self):
        for name in ("session-state.sh", "registry-reminder.sh"):
            with self.subTest(stub=name):
                done = self.run_stub(self.install(name, adapter=False), stdin="{}")
                self.assertEqual(done.returncode, 0)
                self.assertIn(".process/adapters/claude/hooks/" + name, done.stdout + done.stderr)


class AdapterThatIsNotAFileTests(StubCase):
    def test_a_folder_or_a_broken_link_in_place_of_the_adapter_acts_as_a_missing_one(self):
        for name in STUBS:
            adapter = os.path.join(self.adapters, name)
            stub = self.install(name, adapter=False)
            expected = self.run_stub(stub, ["x", "block"], "{}")
            for kind in ("folder", "broken link"):
                with self.subTest(stub=name, kind=kind):
                    os.mkdir(adapter) if kind == "folder" else os.symlink("nowhere", adapter)
                    got = self.run_stub(stub, ["x", "block"], "{}")
                    (shutil.rmtree if kind == "folder" else os.unlink)(adapter)
                    self.assertEqual((got.returncode, got.stdout, got.stderr),
                                     (expected.returncode, expected.stdout, expected.stderr))
                    self.assertIn(".process/adapters/claude/hooks/" + name, got.stdout + got.stderr)


class RealTreeTests(unittest.TestCase):
    def test_every_hook_the_settings_name_has_a_stub_and_an_adapter_file(self):
        with open(os.path.join(root, ".claude", "settings.json"), encoding="utf-8") as f:
            settings = json.load(f)
        named = {item["command"].split("/.claude/hooks/")[1].split()[0]
                 for entries in settings["hooks"].values() for entry in entries for item in entry["hooks"]}
        self.assertEqual(named, set(STUBS))
        for name in sorted(named):
            with self.subTest(stub=name):
                self.assertTrue(os.access(os.path.join(root, ".claude", "hooks", name), os.X_OK))
                with open(os.path.join(root, ".claude", "hooks", name), encoding="utf-8") as f:
                    self.assertIn(".process/adapters/claude/hooks/" + name, f.read())
                self.assertTrue(os.path.isfile(os.path.join(root, ".process", "adapters", "claude", "hooks", name)))

    def test_the_hosted_library_loads_its_co_located_modules(self):
        code = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('library', sys.argv[1])\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "print(m.load('board').__file__)\n")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code,
                               os.path.join(root, ".claude", "hooks", "lib", "library.py")],
                              capture_output=True, text=True, timeout=20)
        library = os.path.realpath(os.path.join(root, ".claude", "hooks", "lib", "library.py"))
        self.assertEqual(done.stdout.strip(), os.path.join(os.path.dirname(library), "board.py"))


class RunnerWrapperTests(StubCase):
    def wrapper(self, adapter):
        folder = os.path.join(self.tmp, ".claude", "hooks", "tests")
        os.makedirs(folder)
        shutil.copy(os.path.join(root, ".claude", "hooks", "tests", "run_launch.py"), folder)
        if adapter:
            moved = os.path.join(self.tmp, ".process", "adapters", "claude", "hooks", "tests")
            os.makedirs(moved)
            with open(os.path.join(moved, "run_launch.py"), "w", encoding="utf-8") as f:
                f.write("import sys\nprint('moved', sys.argv[1:], __name__)\nsys.exit(3)\n")
        return os.path.join(folder, "run_launch.py")

    def test_a_wrapper_runs_the_moved_runner_as_main_with_its_arguments_and_code(self):
        done = subprocess.run([sys.executable, "-I", "-B", self.wrapper(True), "-v"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (3, "moved ['-v'] __main__\n"))

    def test_a_wrapper_names_a_missing_moved_runner_and_exits_2(self):
        done = subprocess.run([sys.executable, "-I", "-B", self.wrapper(False)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn(".process/adapters/claude/hooks/tests/run_launch.py", done.stderr)

    def test_every_moved_runner_has_a_wrapper(self):
        moved = sorted(n for n in os.listdir(here) if n.startswith("run") and n.endswith(".py"))
        old = os.path.join(root, ".claude", "hooks", "tests")
        self.assertEqual(sorted(n for n in os.listdir(old) if n.endswith(".py")), moved)

    def test_every_wrapper_is_byte_identical_to_the_tested_one(self):
        old = os.path.join(root, ".claude", "hooks", "tests")
        with open(os.path.join(old, "run_launch.py"), "rb") as f:
            tested = f.read()
        for name in sorted(n for n in os.listdir(old) if n.endswith(".py")):
            with self.subTest(wrapper=name):
                with open(os.path.join(old, name), "rb") as f:
                    self.assertEqual(f.read(), tested)


if __name__ == "__main__":
    unittest.main()
