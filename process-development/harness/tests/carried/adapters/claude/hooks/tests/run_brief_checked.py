"""Tests for ../brief-checked.sh, the PreToolUse (Agent) hook that refuses a brief without a line beginning
`Checked:` (#454, P1-81). Each test runs the hook with CLAUDE_PROJECT_DIR set to a fresh temporary directory, never
the live repository. Each TestCase class covers one function of brief-checked.py (or the launcher, or the settings
entry), named in its docstring. Tests labeled "mutation-red" are pass cases, shown to fail against a core that always
exits 2. The temp folder, run_raw, run_tool and the payload builders are run_message_times.py's (N1 a).

Usage: python3 -I run_brief_checked.py [path/to/brief-checked.sh]   (default: ../brief-checked.sh)
"""
import collections
import importlib.util
import json
import os
import re
import shutil
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
hook = os.path.join(here, "..", "brief-checked.sh")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

MESSAGE = ("team-orchestration step 6: end every brief with a Checked: line (\"Checked: no file claims\" when it makes "
           "none).\n")
UNREADABLE = ("brief-checked hook: the input isn't a JSON object with an object tool_input, a string tool_name and, "
              "for Agent, a string prompt; blocking\n")
NO_PYTHON = "brief-checked hook: python3 not found; blocking\n"
ENTRY = {"matcher": "Agent",
         "hooks": [{"type": "command", "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/brief-checked.sh",
                    "timeout": 10, "onFailure": "block"}]}
MISSING = run_message_times.MISSING
payload = run_message_times.payload
Result = collections.namedtuple("Result", "code out err")


def agent(**fields):
    """A PreToolUse Agent tool_input with a checked prompt; a keyword replaces a field, and MISSING leaves it out."""
    return run_message_times.agent(**dict({"prompt": "Check it.\nChecked: no file claims"}, **fields))


class HookCase(run_message_times.HookCase):
    hook = hook
    prefix = "brief-checked-tests-"
    Result = Result
    message = MESSAGE


class HasCheckedLineTests(HookCase):
    """has_checked_line: a prompt passes only with a line, split on \\n only, that begins exactly `Checked:`
    (R-LINE)."""

    def test_a_prompt_without_a_checked_line_is_refused(self):
        rows = (("empty", ""), ("no Checked: line", "Check it.\nReport back."), ("lowercase", "Check it.\nchecked: x"),
                ("leading space", "Check it.\n Checked: x"), ("no colon", "Check it.\nChecked no file claims"),
                ("mid-line", "Check it. Checked: x"), ("after a CR only", "Check it.\rChecked: x"))
        for name, prompt in rows:
            with self.subTest(row=name):
                self.assert_refused(self.run_tool("Agent", agent(prompt=prompt)))

    def test_a_prompt_with_a_checked_line_passes(self):
        # Mutation-red.
        rows = (("last line", "Check it.\nChecked: no file claims"),
                ("middle line", "Check it.\nChecked: spec sha c8c59cba\nReport back."),
                ("CRLF", "Check it.\r\nChecked: spec sha c8c59cba\r\nReport back.\r\n"),
                ("fenced", "Check it.\n```\nChecked: x\n```\nReport back."),
                ("one line", "Checked: no file claims"), ("first line, empty after the colon", "Checked:\nCheck it."))
        for name, prompt in rows:
            with self.subTest(row=name):
                self.assert_passed(self.run_tool("Agent", agent(prompt=prompt)))


class MainTests(HookCase):
    """main: only an Agent call is checked, only its prompt, and a prompt that isn't a string exits 2 (R-ORDER,
    R-SCOPE)."""

    def test_another_tool_passes(self):
        # Mutation-red.
        rows = (("AgentX", agent(prompt="Check it.")), ("agent", agent(prompt="Check it.")),
                ("AgentX", agent(prompt=MISSING)), ("agent", agent(prompt=MISSING)),
                ("SendMessage", {"to": "a1b2c3d4e5f6a7b8c", "message": "Go on.", "summary": "go on"}),
                ("Bash", {"command": "ls", "description": "List files"}))
        for tool_name, tool_input in rows:
            with self.subTest(tool=tool_name, prompt="prompt" in tool_input):
                self.assert_passed(self.run_tool(tool_name, tool_input))

    def test_only_the_prompt_is_checked(self):
        self.assert_refused(self.run_tool("Agent", agent(prompt="Check it.", description="Checked: no file claims")))

    def test_an_unreadable_prompt_exits_2(self):
        for name, prompt in (("missing", MISSING), ("null", None), ("number", 0), ("array", ["Checked: x"]),
                             ("object", {"Checked": "x"})):
            with self.subTest(row=name):
                self.assert_refused(self.run_tool("Agent", agent(prompt=prompt)), err=UNREADABLE)


class ReadInputTests(HookCase):
    """read_input: anything but a JSON object with an object tool_input and a string tool_name exits 2 (R-FAIL)."""

    def test_unreadable_input_exits_2(self):
        # A valid object, so only the except clause refuses it (SEC-F1): 5,000,000 levels inside the prompt.
        deep = b'{"tool_name": "Agent", "tool_input": {"prompt": ' + b"[" * 5000000 + b"]" * 5000000 + b"}}"
        with self.subTest(row="deeply nested raises RecursionError under this interpreter"):
            with self.assertRaises(RecursionError):
                json.loads(deep)
        rows = [("not JSON", b"Checked: x"), ("empty", b""),
                ("invalid UTF-8", b'{"tool_name": "Agent", "tool_input": {"prompt": "Checked: \xff"}}'),
                ("deeply nested", deep)]
        rows += [("root " + name, json.dumps(root).encode("utf-8"))
                 for name, root in (("array", [payload("Agent", agent())]), ("string", "x"), ("null", None),
                                    ("number", 0))]
        missing = payload("Agent", agent())
        del missing["tool_input"]
        rows.append(("tool_input missing", json.dumps(missing).encode("utf-8")))
        rows += [("tool_input " + name, json.dumps(payload("Agent", value)).encode("utf-8"))
                 for name, value in (("array", ["Checked: x"]), ("string", "Checked: x"), ("null", None),
                                     ("number", 0))]
        for name, data in rows:
            with self.subTest(row=name):
                self.assert_refused(self.run_raw(data), err=UNREADABLE)

    def test_an_unreadable_tool_name_exits_2(self):
        missing = payload("Agent", agent())
        del missing["tool_name"]
        with self.subTest(row="missing"):
            self.assert_refused(self.run_raw(json.dumps(missing).encode("utf-8")), err=UNREADABLE)
        for name, tool_name in (("null", None), ("array", ["Agent"]), ("object", {"Agent": 1})):
            with self.subTest(row=name):
                self.assert_refused(self.run_tool(tool_name, agent()), err=UNREADABLE)


class LauncherTests(HookCase):
    """brief-checked.sh: without python3, or when the core exits other than 0 or 2, the call is blocked (R-FAIL)."""

    def test_without_python3_it_blocks(self):
        with self.subTest(row="the temp PATH's python3 is this interpreter"):
            # Mutation-red: a HookCase without its python3 symlink finds /usr/bin/python3 first.
            # Mutation-red too: a __main__ that doesn't set HookCase.hook runs the default launcher.
            self.assertEqual((os.path.realpath(sys.executable), hook),
                             (os.path.realpath(shutil.which("python3", path=self.env["PATH"])), self.hook))
        self.assert_refused(self.run_tool("Agent", agent(), env=dict(self.env, PATH="/bin")), err=NO_PYTHON)

    def test_pythonpath_is_ignored(self):
        # Mutation-red: a core run without -I would import this json.py and exit 0.
        fake = os.path.join(self.tmp, "fake")
        os.mkdir(fake)
        with open(os.path.join(fake, "json.py"), "w", encoding="utf-8") as f:
            f.write("import sys\nsys.exit(0)\n")
        self.assert_refused(self.run_tool("Agent", agent(prompt="Check it."), env=dict(self.env, PYTHONPATH=fake)))

    def test_the_core_status_decides(self):
        fakebin = os.path.join(self.tmp, "fakebin")
        os.mkdir(fakebin)
        rows = ((0, 0, ""), (2, 2, "core line\n"),
                (1, 2, "core line\nbrief-checked hook: check failed (exit 1); blocking\n"),
                (139, 2, "core line\nbrief-checked hook: check failed (exit 139); blocking\n"))
        for status, code, err in rows:
            with self.subTest(status=status):
                with open(os.path.join(fakebin, "python3"), "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n" + ("" if status == 0 else "echo 'core line' >&2\n") + "exit %d\n" % status)
                os.chmod(os.path.join(fakebin, "python3"), 0o755)
                env = dict(self.env, PATH=os.pathsep.join([fakebin, "/usr/bin", "/bin"]))
                result = self.run_tool("Agent", agent(), env=env)
                self.assertEqual((code, "", err), (result.code, result.out, result.err))
        with self.subTest(status="2 with stdout"):
            # Mutation-red: HookCase.assert_refused without its out comparison accepts this refusal.
            with open(os.path.join(fakebin, "python3"), "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 'core out'\necho 'core line' >&2\nexit 2\n")
            result = self.run_tool("Agent", agent(), env=env)
            self.assertEqual((2, "core out\n", "core line\n"), (result.code, result.out, result.err))
            with self.assertRaises(AssertionError):
                self.assert_refused(result, err="core line\n")


class ReadOnlyTests(HookCase):
    """main: the hook writes nothing and leaves no __pycache__, refused or passed."""

    def snapshot(self):
        found = {}
        for top in (self.tmp, os.path.dirname(os.path.abspath(hook))):
            for root, dirs, files in os.walk(top):
                for name in dirs + files:
                    path = os.path.join(root, name)
                    status = os.lstat(path)
                    found[path] = (status.st_mode, status.st_size, status.st_mtime_ns)
        return found

    def test_the_hook_writes_nothing(self):
        for name, prompt, check in (("refused", "Check it.", self.assert_refused),
                                    ("passed", "Checked: no file claims", self.assert_passed)):
            with self.subTest(row=name):
                before = self.snapshot()
                check(self.run_tool("Agent", agent(prompt=prompt)))
                self.assertEqual(before, self.snapshot())
                self.assertFalse(os.path.exists(os.path.join(os.path.dirname(os.path.abspath(hook)), "__pycache__")))


class SettingsTests(unittest.TestCase):
    """.claude/settings.json: the committed PreToolUse entry runs the hook only for Agent (R-SCOPE)."""

    def test_the_committed_entry_runs_the_hook_only_for_agent(self):
        path = os.path.join(os.path.dirname(os.path.abspath(hook)), "..", "..", "..", "..", ".claude", "settings.json")
        with open(path, encoding="utf-8") as f:
            hooks = json.load(f)["hooks"]
        naming = [(event, entry) for event, entries in hooks.items() for entry in entries
                  if any("brief-checked" in item.get("command", "") for item in entry.get("hooks", []))]
        with self.subTest(row="entry"):
            self.assertEqual([("PreToolUse", ENTRY)], naming)
        with self.subTest(row="SendMessage"):
            matching = [entry for _, entry in naming if re.fullmatch(entry.get("matcher", ""), "SendMessage")]
            self.assertEqual([], matching)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        hook = sys.argv.pop(1)
    hook = HookCase.hook = os.path.abspath(hook)
    print("hook " + hook, file=sys.stderr)
    unittest.main(verbosity=2)
