import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from kit.runtime import context_meter


def turn(tokens, model="claude-opus-5-5", role="assistant"):
    return json.dumps(dict(message=dict(role=role, model=model, usage=dict(input_tokens=tokens - 30, cache_read_input_tokens=20,
                                                                         cache_creation_input_tokens=10))))


class Folders(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.panel = self.root / "herdr" / "director" / "context"
        self.panel.mkdir(parents=True)
        self.env = dict(HERDR_APP_HOME=str(self.root / "herdr"))
        self.temp = self.root / "T" / "herdr-context"
        (self.root / "T").mkdir()

    def installed_panel(self, text):
        store = self.root / "herdr" / "mods" / "director" / "lib" / "store.js"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(text)

    def panel_stamp(self, age=0):
        self.temp.mkdir(mode=0o700, exist_ok=True)
        stamp = self.temp / ".panel-reads"
        stamp.write_text("")
        os.utime(stamp, (1000.5 - age, 1000.5 - age))
        return stamp

    def hosted(self, name, *lines, log="s1"):
        home = self.root / ("process-hosted-" + name) / ".claude"
        project = home / "projects" / "session"
        project.mkdir(parents=True, exist_ok=True)
        (project / (log + ".jsonl")).write_text("\n".join(lines) + "\n")
        return home


class DiscoveryTests(Folders):
    def test_only_a_hosted_workers_claude_with_its_private_folder_and_terminal_is_found(self):
        table = "\n".join((
            " 10 1 /usr/bin/python3 -IB /s/workers/a/worker-kit/runtime/hosted_worker.py worker claude m /g",
            " 11 10 claude --dangerously-skip-permissions -- Read the brief",
            " 12 10 /usr/local/bin/docker run --cidfile /t/cid image /bin/cat",
            " 20 1 /usr/bin/python3 -IB /s/workers/b/worker-kit/runtime/hosted_worker.py worker codex m /g",
            " 21 20 codex --no-daemon -- Read the brief",
            " 30 1 /bin/zsh -lic claude",
            " 31 30 claude",
            " 40 1 /usr/bin/python3 -IB /s/workers/c/worker-kit/runtime/hosted_worker.py worker claude m /g",
            " 41 40 /opt/bin/claude --model x -- Read the brief",
            " 50 1 /usr/bin/python3 -IB /s/workers/d/worker-kit/runtime/hosted_worker.py worker claude m /g",
            " 51 50 claude -- Read the brief"))
        shown = {"11": "claude -- brief HC_TERMINAL_ID=t1 CLAUDE_CONFIG_DIR=/T/process-hosted-aa/.claude HOME=/Users/x",
                 "41": "claude -- brief CLAUDE_CONFIG_DIR=/T/process-hosted-cc/.claude HC_TERMINAL_ID=mac/t3",
                 "51": "claude -- brief HC_TERMINAL_ID=t5 CLAUDE_CONFIG_DIR=/Users/x/.claude"}
        def run(argv, **options):
            return Mock(stdout=table if argv[1] == "-axww" else shown[argv[-1]])
        self.assertEqual(context_meter.hosted_sessions(run),
                         [("t1", Path("/T/process-hosted-aa/.claude")), ("mac/t3", Path("/T/process-hosted-cc/.claude"))])

    def test_the_panel_folder_is_used_only_where_herdr_already_made_it(self):
        self.assertEqual(context_meter.panel_folder(self.env), self.panel)
        self.assertIsNone(context_meter.panel_folder(dict(HERDR_APP_HOME=str(self.root / "absent"))))
        self.assertFalse((self.root / "absent").exists())

    def test_the_temp_folder_is_the_users_own_on_a_mac_whatever_the_launcher_set(self):
        run = Mock(return_value=Mock(stdout="/var/folders/ab/T/\n"))
        self.assertEqual(context_meter.temp_folder(run, "darwin"), Path("/var/folders/ab/T/herdr-context"))
        self.assertEqual(run.call_args.args[0], ["getconf", "DARWIN_USER_TEMP_DIR"])
        fallback = Path(tempfile.gettempdir()) / "herdr-context"
        self.assertEqual(context_meter.temp_folder(Mock(side_effect=OSError("no getconf")), "darwin"), fallback)
        self.assertEqual(context_meter.temp_folder(Mock(return_value=Mock(stdout="")), "darwin"), fallback)
        other = Mock()
        self.assertEqual(context_meter.temp_folder(other, "linux"), fallback)
        other.assert_not_called()

    def test_the_temp_folder_is_made_private_and_refused_when_linked_shared_or_someone_elses(self):
        self.assertTrue(context_meter.private_folder(self.temp))
        self.assertEqual(self.temp.stat().st_mode & 0o777, 0o700)
        self.assertTrue(context_meter.private_folder(self.temp))
        with patch.object(context_meter.os, "getuid", return_value=os.getuid() + 1):
            self.assertFalse(context_meter.private_folder(self.temp))
        for mode in (0o770, 0o707):
            self.temp.chmod(mode)
            self.assertFalse(context_meter.private_folder(self.temp))
        link = self.root / "T" / "link"
        link.symlink_to(self.panel, target_is_directory=True)
        self.assertFalse(context_meter.private_folder(link))
        self.assertFalse(context_meter.private_folder(self.root / "missing" / "herdr-context"))

    def test_only_a_fresh_stamp_of_the_users_own_shows_a_panel_reading_the_temp_folder(self):
        reads = lambda: context_meter.panel_reads_temp(self.temp, lambda: 1000.5)
        self.assertFalse(reads())
        stamp = self.panel_stamp()
        self.assertTrue(reads())
        self.panel_stamp(age=179)
        self.assertTrue(reads())
        for age in (181, -5):
            self.panel_stamp(age=age)
            self.assertFalse(reads())
        self.panel_stamp()
        with patch.object(context_meter.os, "getuid", return_value=os.getuid() + 1):
            self.assertFalse(reads())
        stamp.unlink()
        stamp.symlink_to(self.panel)
        self.assertFalse(reads())

    def test_only_the_meters_own_files_are_removed_from_herdrs_folder(self):
        (self.panel / "t1.json").write_text(json.dumps(dict(pct=1, by="process")))
        (self.panel / "t2.json").write_text(json.dumps(dict(pct=1, source="claude-code")))
        (self.panel / "t3.json").write_text("[1]")
        (self.panel / "t4.json").write_text("{")
        (self.panel / "note.txt").write_text(json.dumps(dict(by="process")))
        self.assertEqual(context_meter.remove_interim(self.panel), 1)
        self.assertEqual(sorted(path.name for path in self.panel.iterdir()), ["note.txt", "t2.json", "t3.json", "t4.json"])


class ReadingTests(Folders):
    def test_the_last_assistant_turn_of_the_newest_log_gives_tokens_model_and_session(self):
        home = self.hosted("a", turn(900), "not json", turn(5000, role="user"), turn(1200, model="claude-sonnet-5-5"))
        self.assertEqual(context_meter.last_turn(home), (1200, "claude-sonnet-5-5", "s1"))
        newer = home / "projects" / "session" / "s2.jsonl"
        newer.write_text(turn(40) + "\n")
        os.utime(newer, (2_000_000_000, 2_000_000_000))
        self.assertEqual(context_meter.last_turn(home), (40, "claude-opus-5-5", "s2"))
        self.assertIsNone(context_meter.last_turn(self.hosted("b", json.dumps(dict(message=dict(role="user"))))))
        self.assertIsNone(context_meter.last_turn(self.root / "process-hosted-none" / ".claude"))

    def test_a_window_is_what_claude_code_reported_then_the_documented_one_and_never_below_what_is_held(self):
        learned = {"claude-sonnet-5-5": 1_000_000, "claude-opus-4-6": 200_000, "small": 200_000}
        for model, used, expected in (("claude-sonnet-5-5", 10, 1_000_000), ("claude-opus-5-5", 10, 1_000_000),
                                      ("claude-opus-4-6", 10, 200_000), ("claude-opus-4-6", 200_001, 1_000_000),
                                      ("claude-haiku-4-5", 10, 200_000), ("claude-haiku-4-5", 200_001, 1_000_000),
                                      ("small", 250_000, 1_000_000), ("", 10, 200_000), ("unknown", 10, 200_000)):
            with self.subTest(model=model, used=used):
                self.assertEqual(context_meter.window_of(model, used, learned), expected)

    def test_the_documented_window_is_a_million_from_claude_4_6_on_and_for_the_long_context_variant(self):
        for model, expected in (("claude-opus-5-5", 1_000_000), ("claude-sonnet-5-5", 1_000_000), ("claude-haiku-5-5", 1_000_000),
                                ("claude-fable-5-2", 1_000_000), ("claude-mythos-5-1", 1_000_000), ("claude-fable-5", 1_000_000),
                                ("claude-opus-5", 1_000_000), ("claude-opus-4-8", 1_000_000), ("claude-sonnet-4-6", 1_000_000),
                                ("claude-haiku-4-5", 200_000), ("claude-haiku-4-5-20251001", 200_000),
                                ("claude-sonnet-4-5-20250929", 200_000), ("claude-opus-4-20250514", 200_000),
                                ("claude-sonnet-4-5[1m]", 1_000_000), ("Claude-Opus-5-5", 1_000_000),
                                ("claude-3-5-sonnet-20241022", None), ("gpt-x", None), ("", None)):
            with self.subTest(model=model):
                self.assertEqual(context_meter.documented_window(model), expected)

    def test_windows_are_learned_once_from_recent_status_line_files_and_never_from_the_meters_own(self):
        home = self.root / ".claude-x"
        (home / "projects" / "p").mkdir(parents=True)
        (home / "projects" / "p" / "abc.jsonl").write_text(turn(10, model="claude-sonnet-5-5") + "\n")
        (self.panel / "t1.json").write_text(json.dumps(dict(pct=1, source="claude-code", window=1_000_000, session="abc")))
        (self.panel / "t2.json").write_text(json.dumps(dict(pct=1, source="claude-code", window=5, session="own", by="process")))
        (self.panel / "t3.json").write_text(json.dumps(dict(pct=1, source="codex", window=7, session="cdx")))
        (self.panel / "t4.json").write_text(json.dumps(dict(pct=1, source="claude-code", window=9, session="gone")))
        (self.panel / "t5.json").write_text("{")
        old = self.panel / "t6.json"
        old.write_text(json.dumps(dict(pct=1, source="claude-code", window=11, session="abc")))
        os.utime(old, (1, 1))
        seen = {}
        self.assertEqual(context_meter.learned_windows(self.panel, seen, homes=[home]), {"claude-sonnet-5-5": 1_000_000})
        self.assertEqual(seen, {"abc": ("claude-sonnet-5-5", 1_000_000), "gone": None})
        self.assertEqual(context_meter.learned_windows(self.panel, seen, homes=[]), {"claude-sonnet-5-5": 1_000_000})


class SweepTests(Folders):
    def sweep(self, seen, sessions, **options):
        return context_meter.sweep(seen, env=options.pop("env", self.env), now=lambda: 1000.5, sessions=sessions,
                                   temp=lambda run: self.temp, **options)

    def test_each_hosted_session_is_written_to_the_temp_folder_and_to_a_panel_that_cannot_read_it_yet(self):
        first = self.hosted("a", turn(50_000))
        second = self.hosted("b", turn(250_000, model="claude-haiku-4-5"))
        empty = self.root / "process-hosted-c" / ".claude"
        sessions = lambda run: [("t1", first), ("../t9", first), ("mac/t2", second), ("t3", empty)]
        self.installed_panel("an older panel")
        self.assertEqual(self.sweep({}, sessions), {"t1": 5.0, "mac/t2": 25.0})
        record = dict(pct=5.0, at=1000500, source="claude-code", tokens=50_000, window=1_000_000, session="s1", by="process")
        for folder in (self.temp, self.panel):
            self.assertEqual(sorted(path.name for path in folder.iterdir()), ["mac__t2.json", "t1.json"])
            self.assertEqual(json.loads((folder / "t1.json").read_text()), record)
            self.assertEqual((folder / "t1.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads((folder / "mac__t2.json").read_text())["window"], 1_000_000)
        self.assertEqual(self.temp.stat().st_mode & 0o777, 0o700)

    def test_an_installed_panel_that_only_names_the_temp_folder_never_ends_the_copies_in_herdrs_folder(self):
        # Herdr can keep running the panel it loaded earlier: what the installed file says is not what reads the folder.
        sessions = lambda run: [("t1", self.hosted("a", turn(50_000)))]
        self.installed_panel('export const CONTEXT_TEMP_DIR = "herdr-context"; export const CONTEXT_TEMP_FILES = ""; '
                             'export const CONTEXT_TEMP_READS = ""; export const CONTEXT_PANEL_ACK = ".panel-reads";')
        seen = {}
        for _ in range(2):
            self.assertEqual(self.sweep(seen, sessions), {"t1": 5.0})
            self.assertEqual([path.name for path in self.panel.iterdir()], ["t1.json"])
        self.panel_stamp(age=600)  # a panel that read the folder once and stopped
        self.sweep(seen, sessions)
        self.assertEqual([path.name for path in self.panel.iterdir()], ["t1.json"])

    def test_while_the_running_panel_stamps_the_temp_folder_the_copies_go_and_they_return_when_it_stops(self):
        sessions = lambda run: [("t1", self.hosted("a", turn(50_000)))]
        seen = {}
        self.sweep(seen, sessions)
        (self.panel / "host.json").write_text(json.dumps(dict(pct=3, source="claude-code")))
        self.panel_stamp()
        self.assertEqual(self.sweep(seen, sessions), {"t1": 5.0})
        self.assertEqual([path.name for path in self.panel.iterdir()], ["host.json"])
        self.assertEqual(sorted(path.name for path in self.temp.iterdir()), [".panel-reads", "t1.json"])
        (self.panel / "late.json").write_text(json.dumps(dict(pct=1, by="process")))
        self.sweep(seen, sessions)  # removed once: nothing is deleted again while the panel keeps reading
        self.assertTrue((self.panel / "late.json").exists())
        self.panel_stamp(age=181)  # the panel stopped reading: the copies come back
        self.sweep(seen, sessions)
        self.assertEqual(sorted(path.name for path in self.panel.iterdir()), ["host.json", "late.json", "t1.json"])
        self.panel_stamp()
        self.sweep(seen, sessions)
        self.assertEqual([path.name for path in self.panel.iterdir()], ["host.json"])

    def test_without_herdr_only_the_temp_folder_is_written_and_an_unsafe_one_is_never_written(self):
        sessions = lambda run: [("t1", self.hosted("a", turn(50_000)))]
        absent = dict(HERDR_APP_HOME=str(self.root / "absent"))
        self.assertEqual(self.sweep({}, sessions, env=absent), {"t1": 5.0})
        self.assertFalse((self.root / "absent").exists())
        (self.temp / "t1.json").unlink()
        self.temp.chmod(0o777)
        unused = Mock()
        self.assertEqual(self.sweep({}, unused, env=absent), {})
        unused.assert_not_called()
        self.assertEqual(self.sweep({}, sessions), {"t1": 5.0})
        self.assertEqual(list(self.temp.iterdir()), [])
        self.assertEqual([path.name for path in self.panel.iterdir()], ["t1.json"])

    def test_a_write_replaces_the_file_whole_and_leaves_no_temporary_file(self):
        context_meter.write(self.panel, "t1", dict(pct=1))
        context_meter.write(self.panel, "t1", dict(pct=2))
        self.assertEqual([path.name for path in self.panel.iterdir()], ["t1.json"])
        self.assertEqual(json.loads((self.panel / "t1.json").read_text()), dict(pct=2))


class MeterTests(unittest.TestCase):
    def test_a_sweep_runs_off_the_serving_loop_at_its_interval_and_its_failure_stays_inside(self):
        clock = [0.0]
        ran, release = [], threading.Event()
        def work(seen):
            ran.append(seen)
            release.wait(5)
            raise RuntimeError("panel unavailable")
        meter = context_meter.ContextMeter(interval=20, clock=lambda: clock[0], work=work)
        meter.poll()
        clock[0] = 100
        meter.poll()  # the first sweep is still running: no second thread
        self.assertEqual(len(ran), 1)
        release.set()
        meter.thread.join(5)
        meter.poll()
        meter.thread.join(5)
        self.assertEqual(len(ran), 2)
        meter.poll()  # not due yet
        self.assertEqual(len(ran), 2)
        self.assertIs(ran[0], meter.seen)


if __name__ == "__main__":
    unittest.main()
