"""Tests for ../save-report.sh. Each test runs the real save-report.sh (or, for the audit tests, save_report.py under a
runner that records every open, mkdir, rename and remove) against a copy of the scripts folder and the hook library in a
temporary folder, with a fixture transcript under a temporary CLAUDE_CONFIG_DIR and a fixture project under
CLAUDE_PROJECT_DIR. In the copy, state.sh is a wrapper that runs the real state.py under the same runner, so both
processes are recorded. Each TestCase class covers one rule of the plan for #2479, named in its docstring.

Usage: python3 -I run_save_report.py [path/to/save-report.sh]   (default: ../save-report.sh)
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as save-report.sh's -B
import run_state  # noqa: E402  (document and the running table's header)

script = os.path.join(here, "..", "save-report.sh")
USAGE = "usage: save-report.sh <agent-id> [--turn <k>]"
SCRIPT_FILES = ("save-report.sh", "save_report.py", "state.sh", "state.py")
FIXED_TIME = 1700000000
FIXED_STAMP = "20231114T221320Z"
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
CHANGING_EVENTS = ("os.mkdir", "os.rename", "os.remove", "os.rmdir")
# Fixture text: non-ASCII, a fenced block with backticks and indentation, trailing spaces, a tab, \r\n, no final newline.
FIDELITY = ("Café — \U0001F600 日本語\n\n```python\n    def f():\n\treturn `x`\n```\n"
            "trailing spaces   \nnext\r\nlast line without newline")

# The runner: python3 -I -B runner.py <record folder> <tag> <script> <arguments>. It records every open event (path,
# mode, flags) and every mkdir, rename, remove and rmdir, wraps builtins.open and io.open so a whole-file read() or a
# readlines() on a file opened by path is recorded, records the digest of stdin for the "state" tag, and, for that tag,
# patches time.time, time.gmtime and secrets.token_hex from <record folder>/config.json. It then runs the script with
# runpy and writes <tag>-<pid>.json into the record folder after the script finishes.
RUNNER = r'''
import builtins, hashlib, io, json, os, runpy, secrets, sys, time

folder, tag, script = sys.argv[1:4]
arguments = sys.argv[4:]
real_open = builtins.open
events, wholes, stdin_record = [], [], {}


def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        events.append({"event": event, "path": os.fsdecode(args[0]), "mode": args[1], "flags": args[2]})
    elif event in ("os.mkdir", "os.rename", "os.remove", "os.rmdir"):
        events.append({"event": event, "path": os.fsdecode(args[0]), "mode": None, "flags": None})


class Watched:
    def __init__(self, file, path):
        self.__dict__["_file"], self.__dict__["_path"] = file, os.fsdecode(path)

    def __getattr__(self, name):
        return getattr(self._file, name)

    def __iter__(self):
        return iter(self._file)

    def __next__(self):
        return next(self._file)

    def __enter__(self):
        self._file.__enter__()
        return self

    def __exit__(self, *exc):
        return self._file.__exit__(*exc)

    def read(self, size=-1):
        if size is None or size < 0:
            wholes.append({"call": "read", "path": self._path})
        return self._file.read(size)

    def readlines(self, *a):
        wholes.append({"call": "readlines", "path": self._path})
        return self._file.readlines(*a)


def watched_open(file, *a, **k):
    opened = real_open(file, *a, **k)
    return Watched(opened, file) if isinstance(file, (str, bytes, os.PathLike)) else opened


config = {}
config_path = os.path.join(folder, "config.json")
if tag == "state" and os.path.exists(config_path):
    with real_open(config_path) as f:
        config = json.load(f)
if "time" in config:
    real_gmtime, fixed = time.gmtime, config["time"]
    time.time = lambda: fixed
    time.gmtime = lambda seconds=None: real_gmtime(fixed if seconds is None else seconds)
if "tokens" in config:
    tokens = iter(config["tokens"])
    secrets.token_hex = lambda nbytes=None: next(tokens)
if tag == "state" and sys.stdin is not None and not sys.stdin.isatty():
    data = sys.stdin.buffer.read()
    stdin_record = {"sha256": hashlib.sha256(data).hexdigest(), "length": len(data)}
    sys.stdin = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8")
sys.addaudithook(hook)
builtins.open = io.open = watched_open
code = 0
try:
    if not os.path.exists(script):
        print("runner: no such script " + script, file=sys.stderr)
        code = 127
    else:
        sys.argv = [script] + arguments
        runpy.run_path(script, run_name="__main__")
except SystemExit as exit:
    code = exit.code if isinstance(exit.code, int) else (0 if exit.code is None else 1)
sys.stdout.flush()
record = {"arguments": arguments, "events": events, "wholes": wholes, "stdin": stdin_record}
with real_open(os.path.join(folder, "%s-%d.json" % (tag, os.getpid())), "w") as f:
    json.dump(record, f)
sys.exit(code)
'''
STATE_WRAPPER = '#!/usr/bin/env bash\nexec python3 -I -B "{runner}" "{records}" state "{state}" "$@"\n'


class Result:
    def __init__(self, code, out, err):
        self.code, self.out, self.err = code, out, err


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def tool_result(call_id):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call_id, "content": "done"}]}}


def assistant(message_id, blocks, stop_reason):
    return {"type": "assistant", "message": {"id": message_id, "role": "assistant", "stop_reason": stop_reason,
                                             "content": blocks}}


def handback(call_id, report, message_id=None):
    block = {"type": "tool_use", "id": call_id, "name": "SubagentHandback", "input": {"message": report}}
    return assistant(message_id or "msg_" + call_id, [block], "tool_use")


def end_turn(message_id, *texts):
    return assistant(message_id, [{"type": "text", "text": text} for text in texts], "end_turn")


class SaveCase(unittest.TestCase):
    AGENT = "a1b2c3"

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="save-report-tests-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.copy = os.path.join(self.tmp, "kit", ".claude", "scripts")
        self.records = os.path.join(self.tmp, "records")
        self.config = os.path.join(self.tmp, "config")
        self.project = os.path.join(self.tmp, "project")
        self.elsewhere = os.path.join(self.tmp, "elsewhere")
        for folder in (self.copy, self.records, self.config, os.path.join(self.project, ".plans"), self.elsewhere,
                       os.path.join(self.tmp, "bin")):
            os.makedirs(folder)
        source = os.path.dirname(os.path.abspath(script))
        shutil.copytree(os.path.join(source, "..", "hooks", "lib"),
                        os.path.join(self.tmp, "kit", ".claude", "hooks", "lib"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in SCRIPT_FILES:
            if os.path.exists(os.path.join(source, name)):
                shutil.copy2(os.path.join(source, name), self.copy)
        self.runner = os.path.join(self.tmp, "runner.py")
        with open(self.runner, "w") as f:
            f.write(RUNNER)
        with open(os.path.join(self.copy, "state.sh"), "w") as f:
            f.write(STATE_WRAPPER.format(runner=self.runner, records=self.records,
                                         state=os.path.join(self.copy, "state.py")))
        os.chmod(os.path.join(self.copy, "state.sh"), 0o755)
        os.symlink(sys.executable, os.path.join(self.tmp, "bin", "python3"))
        self.state = os.path.join(self.project, ".plans", "STATE.md")
        self.log = os.path.join(self.project, ".plans", "state-events.log")
        self.write_state(self.AGENT)
        self.counter = 0

    def write_state(self, running=None, retired=None):
        with open(self.state, "w", encoding="utf-8") as f:
            f.write(run_state.document(running=run_state.RUNNING_HEADER + ["| %s | qa | #1 | 01:02:03 EST |" % running]
                                       if running else [],
                                       retired=run_state.RETIRED_HEADER + ["| %s | qa | #1 | 01:02:03 EST | 02:03:04"
                                                                           " EST |" % retired] if retired else []))

    def env(self, **extra):
        env = {"PATH": os.pathsep.join([os.path.join(self.tmp, "bin"), "/usr/bin", "/bin"]), "HOME": self.tmp,
               "CLAUDE_CONFIG_DIR": self.config, "CLAUDE_PROJECT_DIR": self.project, "GIT_CONFIG_GLOBAL": os.devnull}
        env.update(extra)
        return env

    def transcript(self, entries, agent=None, session="sess-1", project="proj", ensure_ascii=True, tail=""):
        """Write the agent's transcript, one JSON line per entry plus the raw tail; return its path."""
        folder = os.path.join(self.config, "projects", project, session, "subagents")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "agent-%s.jsonl" % (agent or self.AGENT))
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(json.dumps(entry, ensure_ascii=ensure_ascii) + "\n" for entry in entries) + tail)
        return path

    def two_turns(self, first="first report", second="second report"):
        return [user("brief 1"), handback("toolu_1", first), tool_result("toolu_1"), user("brief 2"),
                handback("toolu_2", second)]

    def run_save(self, *args, audited=False, cwd=None, **env):
        command = [sys.executable, "-I", "-B", self.runner, self.records, "save", os.path.join(self.copy,
                   "save_report.py")] if audited else ["bash", os.path.join(self.copy, "save-report.sh")]
        done = subprocess.run(command + list(args), capture_output=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                              env=self.env(**env), cwd=cwd or self.elsewhere, timeout=60)
        return Result(done.returncode, done.stdout, done.stderr)

    def recorded(self, tag):
        found = []
        for name in sorted(os.listdir(self.records)):
            if name.startswith(tag + "-"):
                with open(os.path.join(self.records, name)) as f:
                    found.append(json.load(f))
        return found

    def configure(self, **settings):
        with open(os.path.join(self.records, "config.json"), "w") as f:
            json.dump(settings, f)

    def snapshot(self, *extra):
        """STATE.md's and the event log's bytes and mode, and the listing of the project tree and any extra folder."""
        def stamp(path):
            if not os.path.exists(path):
                return None
            with open(path, "rb") as f:
                return f.read(), stat.S_IMODE(os.stat(path).st_mode)
        tree = []
        for folder in (self.project,) + extra:
            for root, folders, files in os.walk(folder):
                tree.extend(os.path.join(root, name) for name in folders + files)
        return stamp(self.state), stamp(self.log), sorted(tree)

    def saved(self, result, turn, report, folder=None):
        """The path after checking stdout (the path, then the file's digest), the mode, the bytes and the name."""
        self.assertEqual(0, result.code, result.err)
        lines = result.out.split("\n")
        self.assertEqual(3, len(lines), result.out)
        self.assertEqual("", lines[2])
        path, digest = lines[0], lines[1]
        with open(path, "rb") as f:
            data = f.read()
        self.assertEqual(report.encode("utf-8"), data)
        self.assertEqual("sha256 " + hashlib.sha256(data).hexdigest(), digest)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        self.assertEqual(os.path.join(folder or os.path.join(self.project, ".plans", "reports")),
                         os.path.dirname(path))
        self.assertRegex(os.path.basename(path), r"^%s-turn%d-\d{8}T\d{6}Z-[0-9a-f]{8}\.md$" % (self.AGENT, turn))
        return path, digest

    def pointer_lines(self):
        done = subprocess.run(["bash", os.path.join(self.copy, "state.sh"), "show"], capture_output=True,
                              encoding="utf-8", env=self.env(), cwd=self.elsewhere, timeout=60,
                              stdin=subprocess.DEVNULL)
        return [line for line in done.stdout.splitlines() if line.startswith("- Report of ")]

    def assertRefused(self, result, code, *phrases):
        """The exit code, one stderr line with the phrases and the agent ID, and nothing on stdout."""
        self.assertEqual(code, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        for phrase in phrases:
            self.assertIn(phrase, result.err)
        self.assertNotIn("Traceback", result.err)

    def assertNothingWritten(self, before, *args, **env):
        """Run the script audited: the same exit code is checked by the caller, and no process wrote, created, renamed
        or removed anything, and the snapshot is unchanged."""
        for tag in ("save", "state"):
            for record in self.recorded(tag):
                # The runner's own record file, written after the script finishes, is the one path excluded.
                for event in [e for e in record["events"] if os.path.dirname(e["path"]) != self.records]:
                    if event["event"] == "open":
                        self.assertFalse(event["flags"] & WRITE_FLAGS, event)
                    else:
                        self.fail(event)
        self.assertEqual(before, self.snapshot())

    def refuse(self, code, phrases, *args, **env):
        """Run the script twice, plain and audited: both refuse as required, and the audited run wrote nothing."""
        before = self.snapshot()
        for audited in (False, True):
            for name in os.listdir(self.records):
                os.unlink(os.path.join(self.records, name))
            result = self.run_save(*args, audited=audited, **env)
            self.assertRefused(result, code, *phrases)
            if audited:
                self.assertNothingWritten(before)
            self.assertEqual(before, self.snapshot())


class SaveTests(SaveCase):
    """save_report: the final or chosen turn's report is saved to a new 0600 file and recorded through state.sh."""

    def test_the_final_report_is_the_last_turns_report(self):
        self.transcript(self.two_turns())
        result = self.run_save(self.AGENT)
        path, digest = self.saved(result, 2, "second report")
        self.assertIn("-turn2-", os.path.basename(path))

    def test_turn_one_saves_the_first_turns_report(self):
        self.transcript(self.two_turns())
        self.saved(self.run_save(self.AGENT, "--turn", "1"), 1, "first report")

    def test_the_registry_has_one_report_line_naming_the_path_and_digest(self):
        self.transcript(self.two_turns())
        self.run_save(self.AGENT, "--turn", "1")
        path, digest = self.saved(self.run_save(self.AGENT), 2, "second report")
        self.assertEqual(["- Report of %s: %s (%s)" % (self.AGENT, path, digest)], self.pointer_lines())

    def test_the_text_of_a_turn_that_ended_without_a_handback_is_saved(self):
        self.transcript([user("brief"), end_turn("msg_1", "Hello ", "world\n")])
        self.saved(self.run_save(self.AGENT), 1, "Hello world\n")

    def test_a_repeated_handback_entry_is_one_report(self):
        entry = handback("toolu_1", "only report")
        self.transcript([user("brief"), entry, entry])
        self.saved(self.run_save(self.AGENT), 1, "only report")

    def test_state_sh_report_is_called_once_with_the_agent_and_turn_and_the_reports_bytes_on_stdin(self):
        self.transcript(self.two_turns())
        self.saved(self.run_save(self.AGENT, audited=True), 2, "second report")
        calls = self.recorded("state")
        self.assertEqual([["report", self.AGENT, "2"]], [call["arguments"] for call in calls])
        data = "second report".encode("utf-8")
        self.assertEqual({"sha256": hashlib.sha256(data).hexdigest(), "length": len(data)}, calls[0]["stdin"])

    def test_a_compact_summary_record_does_not_start_a_turn(self):
        self.metadata_record_stays_in_the_turn({"isCompactSummary": True})

    def test_a_meta_stop_feedback_record_does_not_start_a_turn(self):
        self.metadata_record_stays_in_the_turn({"isMeta": True})

    def metadata_record_stays_in_the_turn(self, flags):
        record = dict(user("summary or stop feedback"), **flags)
        self.transcript([user("brief"), record, handback("toolu_1", "the report")])
        self.saved(self.run_save(self.AGENT, "--turn", "1"), 1, "the report")
        self.saved(self.run_save(self.AGENT), 1, "the report")

    def test_the_session_id_limits_the_search_to_that_sessions_folder(self):
        self.transcript(self.two_turns(), session="sess-1")
        self.transcript(self.two_turns("other first", "other second"), session="sess-2")
        self.saved(self.run_save(self.AGENT, CLAUDE_CODE_SESSION_ID="sess-2"), 2, "other second")


class DestinationTests(SaveCase):
    """A project scratch directory receives reports when configured."""

    def test_a_project_scratch_folder_receives_the_file_in_its_reports_folder(self):
        scratch = os.path.join(self.tmp, "scratch")
        os.mkdir(scratch)
        self.transcript(self.two_turns())
        result = self.run_save(self.AGENT, PROCESS_SCRATCH_DIR=scratch)
        self.saved(result, 2, "second report", folder=os.path.join(scratch, "reports"))
        self.assertFalse(os.path.lexists(os.path.join(self.project, ".plans", "reports")))

    def test_a_missing_scratch_folder_is_refused_before_anything_is_written(self):
        self.transcript(self.two_turns())
        before = self.snapshot()
        result = self.run_save(self.AGENT, PROCESS_SCRATCH_DIR=os.path.join(self.tmp, "missing"))
        self.assertRefused(result, 2, "PROCESS_SCRATCH_DIR")
        self.assertEqual(before, self.snapshot())
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, "missing")))

    def test_an_empty_scratch_variable_falls_back_to_the_project_folder(self):
        self.transcript(self.two_turns())
        self.saved(self.run_save(self.AGENT, PROCESS_SCRATCH_DIR=""), 2, "second report")

    def test_a_relative_scratch_folder_gives_an_absolute_path_recorded_in_the_registry(self):
        os.mkdir(os.path.join(self.elsewhere, "scratch"))
        self.transcript(self.two_turns())
        result = self.run_save(self.AGENT, PROCESS_SCRATCH_DIR="scratch")
        path, digest = self.saved(result, 2, "second report", folder=os.path.join(self.elsewhere, "scratch", "reports"))
        self.assertEqual(["- Report of %s: %s (%s)" % (self.AGENT, path, digest)], self.pointer_lines())


    def test_a_relative_project_folder_gives_an_absolute_path_recorded_in_the_registry(self):
        self.transcript(self.two_turns())
        result = self.run_save(self.AGENT, CLAUDE_PROJECT_DIR="project", cwd=self.tmp)
        path, digest = self.saved(result, 2, "second report")
        self.assertEqual(["- Report of %s: %s (%s)" % (self.AGENT, path, digest)], self.pointer_lines())


class LocaleTests(SaveCase):
    """save_report: the reply is forwarded as UTF-8 bytes whatever the locale of stdout."""

    def test_a_path_outside_latin_1_is_printed_as_utf8_under_a_latin_1_locale(self):
        locale = {"LC_ALL": "en_US.ISO8859-1"}
        done = subprocess.run([sys.executable, "-I", "-c", "import sys; print(sys.stdout.encoding)"],
                              capture_output=True, text=True, env=self.env(**locale), check=True)
        self.assertEqual("iso8859-1", done.stdout.strip().lower(), "the en_US.ISO8859-1 locale isn't in effect")
        scratch = os.path.join(self.tmp, "scratch-日本")
        os.mkdir(scratch)
        self.transcript(self.two_turns())
        result = self.run_save(self.AGENT, PROCESS_SCRATCH_DIR=scratch, **locale)
        self.saved(result, 2, "second report", folder=os.path.join(scratch, "reports"))


class CollisionTests(SaveCase):
    """state.py report: a name that exists is never overwritten; the writer retries with a new suffix."""

    def test_two_saves_in_the_same_second_make_two_files_and_the_registry_names_the_second(self):
        self.transcript(self.two_turns())
        self.configure(time=FIXED_TIME)
        first, _ = self.saved(self.run_save(self.AGENT), 2, "second report")
        second, digest = self.saved(self.run_save(self.AGENT), 2, "second report")
        self.assertNotEqual(first, second)
        self.assertIn(FIXED_STAMP, first)
        self.assertIn(FIXED_STAMP, second)
        self.assertEqual(["- Report of %s: %s (%s)" % (self.AGENT, second, digest)], self.pointer_lines())

    def test_a_suffix_that_already_exists_is_retried_and_the_first_file_is_unchanged(self):
        self.transcript(self.two_turns())
        self.configure(time=FIXED_TIME, tokens=["aaaaaaaa"])
        first, _ = self.saved(self.run_save(self.AGENT), 2, "second report")
        with open(first, "rb") as f:
            before = f.read()
        self.configure(time=FIXED_TIME, tokens=["aaaaaaaa", "aaaaaaaa", "bbbbbbbb"])
        second, _ = self.saved(self.run_save(self.AGENT), 2, "second report")
        self.assertTrue(second.endswith("-bbbbbbbb.md"), second)
        with open(first, "rb") as f:
            self.assertEqual(before, f.read())
        self.assertEqual(0o600, stat.S_IMODE(os.stat(first).st_mode))


class FidelityTests(SaveCase):
    """save_report: the saved bytes are the transcript's text, UTF-8 encoded, however the JSON line escapes it."""

    def check(self, ensure_ascii):
        self.transcript([user("brief"), handback("toolu_1", FIDELITY)], ensure_ascii=ensure_ascii)
        self.saved(self.run_save(self.AGENT), 1, FIDELITY)

    def test_a_report_with_unicode_fences_and_trailing_spaces_is_saved_byte_for_byte_from_escaped_json(self):
        self.check(True)

    def test_a_report_with_unicode_fences_and_trailing_spaces_is_saved_byte_for_byte_from_unescaped_json(self):
        self.check(False)


class RefusalTests(SaveCase):
    """save_report: an unknown agent, a report not yet arrived, two candidates or a bad transcript write nothing."""

    def test_an_agent_without_a_transcript_is_refused(self):
        self.refuse(2, [self.AGENT, "unknown agent %s: no transcript" % self.AGENT], self.AGENT)

    def test_an_id_that_could_name_a_path_is_refused_before_any_lookup(self):
        self.refuse(2, ["unknown agent ../evil: no transcript"], "../evil")

    def test_an_agent_that_is_not_in_the_registry_is_refused_without_a_lock_file(self):
        self.transcript(self.two_turns())
        self.write_state()
        self.assertFalse(os.path.lexists(self.state + ".lock"))
        self.refuse(2, ["report refused: %s is not in the registry" % self.AGENT], self.AGENT)
        self.assertFalse(os.path.lexists(self.state + ".lock"))

    def test_a_transcript_without_a_report_has_not_arrived(self):
        self.transcript([user("brief"), assistant("msg_1", [{"type": "text", "text": "working"}], "tool_use")])
        self.refuse(2, [self.AGENT, "report not yet arrived"], self.AGENT)

    def test_a_prompt_after_the_last_report_means_the_agent_is_still_working(self):
        self.transcript(self.two_turns() + [tool_result("toolu_2"), user("brief 3")])
        self.refuse(2, [self.AGENT, "report not yet arrived"], self.AGENT)

    def test_a_turn_beyond_the_last_has_not_arrived(self):
        self.transcript(self.two_turns())
        self.refuse(2, [self.AGENT, "report not yet arrived"], self.AGENT, "--turn", "3")

    def test_a_turn_without_a_report_has_not_arrived(self):
        self.transcript([user("brief 1"), assistant("msg_1", [{"type": "text", "text": "working"}], "tool_use"),
                         user("brief 2"), handback("toolu_2", "second report")])
        self.refuse(2, [self.AGENT, "report not yet arrived"], self.AGENT, "--turn", "1")

    def test_two_handbacks_with_different_ids_in_the_selected_turn_are_two_candidates(self):
        self.transcript([user("brief"), handback("toolu_1", "one"), handback("toolu_2", "two")])
        self.refuse(2, [self.AGENT, "two candidate reports"], self.AGENT)

    def test_two_end_of_turn_messages_without_a_handback_are_two_candidates(self):
        self.transcript([user("brief"), end_turn("msg_1", "one"), end_turn("msg_2", "two")])
        self.refuse(2, [self.AGENT, "two candidate reports"], self.AGENT)

    def test_the_same_agent_file_in_two_sessions_is_two_candidates(self):
        self.transcript(self.two_turns(), session="sess-1")
        self.transcript(self.two_turns(), session="sess-2")
        self.refuse(2, [self.AGENT, "two candidate reports"], self.AGENT)

    def test_a_truncated_last_line_after_a_complete_report_saves_no_stale_report(self):
        self.transcript(self.two_turns(), tail='{"type": "user", "message": {"role": "us')
        self.refuse(3, [self.AGENT, "transcript line 6 is incomplete or not JSON"], self.AGENT)

    def test_a_malformed_middle_line_is_refused_with_its_number(self):
        path = self.transcript(self.two_turns())
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines[:2] + ["not json"] + lines[2:]) + "\n")
        self.refuse(3, [self.AGENT, "transcript line 3 is incomplete or not JSON"], self.AGENT)

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        self.transcript(self.two_turns())
        for args in ([], [self.AGENT, "--turn"], [self.AGENT, "--turn", "0"], [self.AGENT, "--turn", "x"],
                     [self.AGENT, "--turn", "1", "extra"], [self.AGENT, "extra"]):
            with self.subTest(args=args):
                self.refuse(1, [USAGE], *args)


class StreamTests(SaveCase):
    """save_report: only the selected agent's file is opened, line by line, and no transcript text is printed."""

    def audited_save(self):
        path = self.transcript(self.two_turns())
        result = self.run_save(self.AGENT, audited=True)
        self.saved(result, 2, "second report")
        return path, result

    def test_the_selected_transcript_is_opened_once_for_reading_and_never_read_whole(self):
        path, _ = self.audited_save()
        [record] = self.recorded("save")
        opened = [event for event in record["events"] if event["path"] == path]
        self.assertEqual(1, len(opened), opened)
        self.assertFalse(opened[0]["flags"] & WRITE_FLAGS)
        self.assertEqual([], [whole for whole in record["wholes"] if whole["path"] == path])

    def test_no_other_agent_file_and_no_parent_transcript_is_opened(self):
        others = [self.transcript([user("OTHER-MARKER-%d" % n)], agent="other%d" % n, session="sess-1")
                  for n in (1, 2)]
        parent = os.path.join(self.config, "projects", "proj", "sess-1.jsonl")
        with open(parent, "w") as f:
            f.write(json.dumps(user("PARENT-MARKER")) + "\n")
        self.audited_save()
        opened = {event["path"] for tag in ("save", "state") for record in self.recorded(tag)
                  for event in record["events"]}
        for other in others + [parent]:
            self.assertNotIn(other, opened)

    def test_neither_the_report_nor_other_transcript_lines_reach_stdout_or_stderr(self):
        self.transcript([user("brief"), assistant("msg_1", [{"type": "text", "text": "NONREPORT-MARKER"},
                         {"type": "tool_use", "id": "toolu_0", "name": "Bash", "input": {"command": "true"}}],
                         "tool_use"), tool_result("toolu_0"), handback("toolu_1", "REPORT-MARKER text")])
        result = self.run_save(self.AGENT, audited=True)
        path, digest = self.saved(result, 1, "REPORT-MARKER text")
        self.assertEqual("%s\n%s\n" % (path, digest), result.out)
        for marker in ("REPORT-MARKER", "NONREPORT-MARKER"):
            self.assertNotIn(marker, result.out + result.err)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
