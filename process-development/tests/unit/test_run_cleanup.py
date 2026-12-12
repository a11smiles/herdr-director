import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tests import process_is_gone
from kit.runtime import settings

KIT = Path(settings.__file__).resolve().parents[1]
FILE_KIND = {"remove": ["rm", "-rf", "{name}"],
             "check": ["sh", "-c", 'test -e "$0" || { echo missing thing >&2; exit 7; }', "{name}"],
             "absent": {"exit": 7, "stderr": "missing"}}


class CleanupCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "project/.process").mkdir(parents=True)
        self.tmpdir = self.root / "tmp"
        self.tmpdir.mkdir()
        self.scratch = self.tmpdir / "scratch"
        self.scratch.mkdir()
        self.cleanup = {"kinds": {"scratch-folder": {"builtin": "scratch-folder"}, "file": FILE_KIND}}
        self.extra = {}
        env = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root / "project"), "TMPDIR": str(self.tmpdir)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("PROCESS_RUN_ID", None)
        handlers = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        self.addCleanup(lambda: [signal.signal(n, h) for n, h in handlers.items()])
        self.write_project()
        path, modules = patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules)
        path.start(), modules.start()
        self.addCleanup(modules.stop)
        self.addCleanup(path.stop)
        self.tool = runpy.run_path(str(KIT / "scripts/run-cleanup.py"))

    def write_project(self, **more):
        project = {"cleanup": self.cleanup, **self.extra, **more}
        (self.root / "project/.process/project.json").write_text(json.dumps(project))

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.tool["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def start(self):
        code, out, err = self.main("start")
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(out, r"^PROCESS_RUN_ID=\d{8}T\d{6}Z-[0-9a-f]{8}\n$")
        os.environ["PROCESS_RUN_ID"] = out.strip().split("=")[1]
        return os.environ["PROCESS_RUN_ID"]

    def register(self, kind, name, by="test"):
        self.assertEqual(self.main("register", kind, name, "--by", by), (0, "", ""))

    def registry(self, *lines):
        folder = self.tool["run_resources"].runs_folder(os.environ["PROCESS_RUN_ID"])
        with open(os.path.join(folder, "resources.jsonl"), "a", encoding="utf-8") as f:
            f.write("".join(line + "\n" for line in lines))

    def finish(self, *flags):
        code, out, err = self.main("finish", *flags)
        return code, out.splitlines(), err


class SmallPieceTests(CleanupCase):
    def test_parse_args_accepts_only_the_three_subcommands(self):
        parse, Stop = self.tool["parse_args"], self.tool["Stop"]
        self.assertEqual(parse(["start"]), ("start",))
        self.assertEqual((parse(["finish"]), parse(["finish", "--json"])), (("finish", False), ("finish", True)))
        self.assertEqual(parse(["register", "file", "n", "--by", "me"]), ("register", "file", "n", "me"))
        for bad in ([], ["start", "x"], ["finish", "--yaml"], ["register", "a", "b"], ["register", "a", "b", "--x", "c"], ["x"]):
            with self.subTest(bad=bad), self.assertRaises(Stop) as caught:
                parse(bad)
            self.assertEqual((caught.exception.code, caught.exception.message), (1, self.tool["USAGE"]))

    def test_parse_time_is_exact_and_rejects_impossible_times_and_offsets(self):
        parse = self.tool["parse_time"]
        self.assertEqual(parse("2026-11-20T10:00:00Z"), (1795168800, 0))
        self.assertEqual(parse("2026-11-20T10:00:00.5Z"), (1795168800, 500000000))
        self.assertEqual(parse("2026-11-20T10:00:00.123456789Z"), (1795168800, 123456789))
        self.assertEqual(parse("2026-11-20T12:00:00+02:00"), (1795168800, 0))
        self.assertEqual(parse("2026-11-20T08:30:00-01:30"), (1795168800, 0))
        for bad in ("", "2026-11-20 10:00:00Z", "2026-02-30T10:00:00Z", "2026-11-20T10:00:00", "2026-11-20T10:00:00+24:00",
                    "2026-11-20T10:00:00+01:60", "2026-11-20T10:00:00.1234567890Z", "2026-13-20T10:00:00Z"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse(bad))

    def test_escaped_shows_each_line_ending_character_as_text(self):
        self.assertEqual(self.tool["escaped"]("a\nb\r\tc\x1b\x7fd\u2028e\u2029 plain é"), "a\\nb\\r\\tc\\x1b\\x7fd\\u2028e\\u2029 plain é")

    def test_the_validators_name_the_key_they_refuse(self):
        Stop = self.tool["Stop"]
        self.assertEqual(self.tool["named"]({}, dict, "k", "x"), {})
        self.assertEqual(self.tool["named"](True, bool, "k", "x"), True)
        for value, kind in ((1, dict), (True, int), (1, bool)):
            with self.subTest(value=value, kind=kind), self.assertRaisesRegex(Stop, "run-cleanup: k must be x"):
                self.tool["named"](value, kind, "k", "x")
        self.assertEqual(self.tool["strings"](["a"], "k"), ["a"])
        self.assertEqual(self.tool["strings"]([], "k", empty_ok=True), [])
        with self.assertRaisesRegex(Stop, "k must be a non-empty list"):
            self.tool["strings"]([], "k")
        with self.assertRaisesRegex(Stop, "k must be a list of non-empty strings"):
            self.tool["strings"]([""], "k", empty_ok=True)
        self.assertEqual(self.tool["argv_of"](["rm", "{name}"], "k"), ["rm", "{name}"])
        with self.assertRaisesRegex(Stop, r"k refuses a \{name\} inside a longer element \(x\{name\}\)"):
            self.tool["argv_of"](["x{name}"], "k")
        self.assertEqual(self.tool["pattern_of"]("a+", "k"), "a+")
        with self.assertRaisesRegex(Stop, "k is not a regular expression"):
            self.tool["pattern_of"]("(", "k")
        with self.assertRaisesRegex(Stop, "k must be a regular expression"):
            self.tool["pattern_of"](5, "k")

    def test_interrupt_removes_partial_files_and_exits_130(self):
        partial = self.root / "finish.json.tmp"
        partial.write_text("{")
        self.tool["PARTIAL"][:] = [str(partial), str(self.root / "absent")]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            self.tool["interrupt"](signal.SIGHUP, None)
        self.assertEqual((caught.exception.code, err.getvalue(), partial.exists()), (130, "run-cleanup: interrupted by SIGHUP\n", False))
        self.tool["PARTIAL"][:] = []
        self.tool["install_interrupt"]()
        self.assertIs(signal.getsignal(signal.SIGINT), self.tool["interrupt"])

    def test_commands_run_in_their_own_group_and_a_timeout_kills_every_descendant(self):
        run, Ran = self.tool["run_in_group"], self.tool["Ran"]
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            self.assertEqual(run(["sh", "-c", "exit 4"], out, err, dict(os.environ), 5), 4)
            marker = self.root / "grandchild.pid"
            started = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                run(["sh", "-c", "sleep 30 & echo $! > %s; wait" % marker], out, err, dict(os.environ), 0.3)
            # Shorter than the grandchild's 30 s sleep, so it was killed; where nothing reaps orphans (a PID namespace's init)
            # its zombie keeps the group visible and stop_group waits out its own 10 s bound.
            self.assertLess(time.monotonic() - started, 20)
            self.assertTrue(process_is_gone(int(marker.read_text())))
            with self.assertRaises(KeyboardInterrupt), patch.object(subprocess.Popen, "wait", side_effect=[KeyboardInterrupt, 0]):
                run(["sh", "-c", "sleep 30"], out, err, dict(os.environ), 5)
        refused = patch.object(os, "killpg", side_effect=PermissionError)
        with tempfile.TemporaryFile() as out, refused:
            self.assertEqual(run(["true"], out, out, dict(os.environ), 5), 0)
            with self.assertRaises(subprocess.TimeoutExpired):
                run(["sleep", "0.5"], out, out, dict(os.environ), 0.05)
        self.assertEqual([Ran("exit", 3, "", "", "l").outcome(), Ran("timeout after 2 s", None, "", "", "l").outcome(),
                          Ran("cannot start", None, "", "cannot start: x", "l").outcome()],
                         ["exit 3", "timeout after 2 s", "cannot start: x"])
        self.assertEqual((Ran("exit", 0, "", "", "l").clean, Ran("exit", 1, "", "", "l").clean, Ran("timeout", 0, "", "", "l").clean),
                         (True, False, False))


    def test_a_group_whose_members_are_zombies_is_gone_at_once(self):
        # The grandchild exits unreaped by this process, as under a PID 1 that never reaps: a zombie keeps the group visible
        # to killpg, yet nothing in it runs.
        marker = self.root / "child.pid"
        proc = subprocess.Popen(["sh", "-c", "sleep 30 & echo $! > %s; wait" % marker], start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.monotonic() + 5
        while not (marker.exists() and marker.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.tool["group_alive"](proc.pid))
        started = time.monotonic()
        self.tool["stop_group"](proc)
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(self.tool["group_alive"](proc.pid))


class ConfigurationTests(CleanupCase):
    def read(self, cleanup=None, **more):
        self.cleanup = cleanup if cleanup is not None else self.cleanup
        self.write_project(**more)
        return self.tool["read_cleanup"]()

    def test_a_project_without_cleanup_is_off_and_valid_configuration_is_resolved(self):
        (self.root / "project/.process/project.json").write_text("{}")
        self.assertIsNone(self.tool["read_cleanup"]())
        code, out, err = self.main("start")
        self.assertEqual((code, out, err), (0, self.tool["OFF"] + "\n", ""))
        self.assertEqual(list(self.tmpdir.glob("process*")), [])
        config = self.read({"kinds": {"file": {**FILE_KIND, "poolEnvironment": True}, "scratch-folder": {"builtin": "scratch-folder"}},
                            "protected": ["keep"], "timeoutSeconds": 3,
                            "discover": {"file": {"list": ["ls"], "created": ["date", "{name}"], "patterns": ["a.*", "b"]}}},
                           sqlPools={"variable": "POOL", "reviewerPool": "rp"})
        self.assertEqual((config["timeout"], config["protected"], config["pool"]), (3, ["keep"], ("POOL", "rp")))
        self.assertEqual(config["kinds"]["scratch-folder"], {"builtin": "scratch-folder"})
        self.assertEqual((config["kinds"]["file"]["pool"], config["discover"]["file"]["patterns"]), (True, ["a.*", "b"]))
        defaults = self.read({"kinds": {"file": FILE_KIND}})
        self.assertEqual((defaults["timeout"], defaults["pool"], defaults["protected"], defaults["discover"]), (60, None, [], {}))

    def test_malformed_configuration_is_exit_1_naming_the_key(self):
        Stop = self.tool["Stop"]
        kinds = lambda **k: {"kinds": k}
        bad = {
            "cleanup is not an object": ([], "cleanup must be an object"),
            "no kinds": ({}, "cleanup.kinds must be an object"),
            "kind not object": (kinds(a=5), "cleanup.kinds.a must be an object"),
            "builtin unknown": (kinds(a={"builtin": "other"}), "cleanup.kinds.a.builtin must be scratch-folder"),
            "absent missing": (kinds(a={"remove": ["x"], "check": ["y"]}), "cleanup.kinds.a.absent must be an object"),
            "absent exit": (kinds(a={"remove": ["x"], "check": ["y"], "absent": {"exit": "1", "stderr": "x"}}), "absent.exit must be an integer"),
            "remove missing": (kinds(a={"check": ["y"], "absent": {"exit": 1, "stderr": "x"}}), "cleanup.kinds.a.remove must be a list of non-empty strings"),
            "bad regex": (kinds(a={**FILE_KIND, "absent": {"exit": 1, "stderr": "("}}), "absent.stderr is not a regular expression"),
            "pool flag": (kinds(a={**FILE_KIND, "poolEnvironment": "yes"}), "poolEnvironment must be true or false"),
            "protected": ({"kinds": {}, "protected": "x"}, "cleanup.protected must be a list"),
            "protected item": ({"kinds": {}, "protected": [""]}, "cleanup.protected must be a list of non-empty strings"),
            "discover": ({"kinds": {}, "discover": []}, "cleanup.discover must be an object"),
            "discover entry": ({"kinds": {}, "discover": {"a": 1}}, "cleanup.discover.a must be an object"),
            "no patterns": ({"kinds": {}, "discover": {"a": {"patterns": [], "list": ["x"], "created": ["y"]}}}, "patterns must be a non-empty list"),
            "timeout zero": ({"kinds": {}, "timeoutSeconds": 0}, "timeoutSeconds must be a positive number"),
            "timeout bool": ({"kinds": {}, "timeoutSeconds": True}, "timeoutSeconds must be a positive number"),
            "shared settings": ({"kinds": {}, "protectConfiguredPools": 3}, "invalid cleanup configuration"),
        }
        for label, (cleanup, message) in bad.items():
            with self.subTest(label), self.assertRaisesRegex(Stop, message) as caught:
                self.read(cleanup)
            self.assertEqual(caught.exception.code, 1)
        with self.assertRaisesRegex(Stop, "sqlPools must be an object"):
            self.read({"kinds": {"a": {**FILE_KIND, "poolEnvironment": True}}})
        with self.assertRaisesRegex(Stop, "sqlPools.reviewerPool must be a non-empty string"):
            self.read({"kinds": {"a": {**FILE_KIND, "poolEnvironment": True}}}, sqlPools={"variable": "V"})
        (self.root / "project/.process/project.json").write_text("[1]")
        with self.assertRaisesRegex(Stop, "must be a JSON object"):
            self.tool["read_cleanup"]()
        (self.root / "project/.process/project.json").write_text("{bad")
        code, _, err = self.main("finish")
        self.assertEqual(code, 1)
        self.assertIn("can't be read as JSON", err)


class RunLifecycleTests(CleanupCase):
    def test_start_makes_a_private_run_folder_and_register_appends_validated_lines(self):
        run_id = self.start()
        folder = self.tmpdir / "process/runs" / run_id
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        record = json.loads((folder / "run.json").read_text())
        self.assertEqual(record["runId"], run_id)
        self.assertRegex(record["startedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")
        self.assertEqual(set(record["start"]), {"seconds", "nanoseconds"})
        self.assertEqual((folder / "resources.jsonl").read_text(), "")
        self.register("file", "a name", "tester")
        line = json.loads((folder / "resources.jsonl").read_text())
        self.assertEqual((line["kind"], line["name"], line["created_by"]), ("file", "a name", "tester"))
        for kind, name, by, message in (("nokind", "n", "b", "kind is not configured"), ("file", "", "b", "name must be"),
                                        ("file", "x\ny", "b", "name holds a control"), ("file", "n", "b" * 600, "by is over 512")):
            code, out, err = self.main("register", kind, name, "--by", by)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("run-cleanup: ", err)
            self.assertIn(message, err)
        self.assertEqual(len((folder / "resources.jsonl").read_text().splitlines()), 1)
        del os.environ["PROCESS_RUN_ID"]
        code, _, err = self.main("register", "file", "n", "--by", "b")
        self.assertEqual((code, err), (1, "run-cleanup: PROCESS_RUN_ID is not set; run `run-cleanup start` and export its output\n"))

    def test_finish_refuses_a_missing_or_broken_run(self):
        code, _, err = self.main("finish")
        self.assertEqual((code, err), (1, "run-cleanup: PROCESS_RUN_ID is not set; run `run-cleanup start` and export its output\n"))
        os.environ["PROCESS_RUN_ID"] = "not a run id!"
        self.assertEqual(self.main("finish")[2], "run-cleanup: PROCESS_RUN_ID is not a run id\n")
        os.environ["PROCESS_RUN_ID"] = "20260101T000000Z-deadbeef"
        self.assertIn("names no started run", self.main("finish")[2])
        folder = self.tmpdir / "process/runs/20260101T000000Z-deadbeef"
        folder.mkdir(parents=True)
        for content in ('{"start":{"seconds":1,"nanoseconds":true}}', '{"start":{"seconds":1}}', "{bad", '{"start":5}'):
            (folder / "run.json").write_text(content)
            self.assertIn("names no started run", self.main("finish")[2], content)
        (folder / "run.json").write_text('{"start":{"seconds":1,"nanoseconds":2}}')
        code, _, err = self.main("finish")
        self.assertEqual(code, 1)
        self.assertIn("the registry can't be read", err)

    def test_registry_lines_that_are_not_complete_records_are_reported_and_duplicates_collapse(self):
        self.start()
        target = self.scratch / "dup"
        target.mkdir()
        record = lambda **o: json.dumps({"kind": "scratch-folder", "name": str(target), "created_by": "t", "at": "x", **o})
        self.registry("garbage", record(), "[1]", '{"kind":"scratch-folder"}', record(created_by=5), "", record())
        entries = self.tool["read_registry"](self.tool["run_resources"].runs_folder(os.environ["PROCESS_RUN_ID"]))
        self.assertEqual(entries, [1, ("scratch-folder", str(target)), 3, 4, 5, ("scratch-folder", str(target))])
        code, lines, _ = self.finish()
        self.assertEqual(code, 3)
        self.assertEqual(lines[:4], ["removed scratch-folder %s" % target, "FAILED unreadable registry line 5",
                                     "FAILED unreadable registry line 4", "FAILED unreadable registry line 3"])
        self.assertEqual(lines[4], "FAILED unreadable registry line 1")
        self.assertIn("1 removed, 0 already gone, 0 protected, 0 unregistered, 4 failed; detail in", lines[5])
        self.assertFalse(target.exists())


class ResourceTests(CleanupCase):
    def test_builtin_scratch_folders_are_removed_only_under_tmpdir_and_never_when_protected(self):
        self.start()
        inside, gone, protected = self.scratch / "inside", self.scratch / "gone", self.scratch / "keep"
        outside = self.root / "outside"
        link = self.scratch / "link"
        for path in (inside, protected, outside):
            path.mkdir()
        (inside / "child").write_text("x")
        link.symlink_to(outside)
        for path in (inside, gone, protected, outside, self.tmpdir):
            self.register("scratch-folder", str(path))
        self.register("scratch-folder", str(link))
        self.cleanup["protected"] = [str(protected)]
        self.write_project()
        code, lines, _ = self.finish()
        self.assertEqual(code, 3)
        expected = ["FAILED scratch-folder %s: not under $TMPDIR" % link, "FAILED scratch-folder %s: not under $TMPDIR" % self.tmpdir,
                    "FAILED scratch-folder %s: not under $TMPDIR" % outside, "protected scratch-folder %s" % protected,
                    "already gone scratch-folder %s" % gone, "removed scratch-folder %s" % inside]
        self.assertEqual(lines[:6], expected)
        self.assertEqual((inside.exists(), protected.exists(), outside.exists(), link.is_symlink()), (False, True, True, True))
        self.assertIn("1 removed, 1 already gone, 1 protected, 0 unregistered, 3 failed", lines[6])
        detail = json.loads(Path(lines[6].split("detail in ")[1]).read_text())
        self.assertEqual((detail["complete"], detail["exit"], detail["counts"]["failed"]), (True, 3, 3))
        self.assertEqual(self.main("finish", "--json")[0], 3)

    def test_a_symlink_inside_tmpdir_is_unlinked_and_the_protected_real_path_is_honoured(self):
        self.start()
        target, link, keep = self.scratch / "target", self.scratch / "link", self.scratch / "real-keep"
        target.mkdir()
        keep.mkdir()
        link.symlink_to(target)
        alias = self.scratch / "alias"
        alias.symlink_to(keep)
        self.cleanup["protected"] = [str(keep)]
        self.write_project()
        self.register("scratch-folder", str(link))
        self.register("scratch-folder", str(alias))
        code, lines, _ = self.finish()
        self.assertEqual((code, lines[0], lines[1]), (0, "protected scratch-folder %s" % alias, "removed scratch-folder %s" % link))
        self.assertEqual((link.exists() or link.is_symlink(), target.exists()), (False, True))
        with patch.object(os, "lstat", side_effect=PermissionError(13, "Permission denied")):
            state = self.tool["Finish"]({"kinds": {}, "protected": [], "discover": {}, "timeout": 5, "pool": None}, "r", (0, 0))
            self.assertEqual(state.check("scratch-folder", {"builtin": "scratch-folder"}, "/x/y"),
                             ("failed", "PermissionError: Permission denied", []))
        with patch.object(self.tool["shutil"], "rmtree", side_effect=OSError("busy")):
            self.assertEqual(state.remove({"builtin": "scratch-folder"}, str(target)), (False, "cannot remove: busy", None, False))

    def test_command_kinds_report_removed_gone_failed_and_still_present_after_checking_again(self):
        self.start()
        flaky = self.root / "flaky"
        self.cleanup["kinds"].update({
            "failing-remove": {**FILE_KIND, "remove": ["sh", "-c", 'rm -rf "$0"; exit 5', "{name}"]},
            "noop-remove": {**FILE_KIND, "remove": ["true"]},
            "broken-check": {**FILE_KIND, "check": ["sh", "-c", "echo oops >&2; exit 9"]},
            "wrong-text": {**FILE_KIND, "check": ["sh", "-c", "echo other >&2; exit 7"]},
            "late-check": {**FILE_KIND, "check": ["sh", "-c", 'if [ -e %s ]; then exit 9; else touch %s; exit 0; fi' % (flaky, flaky)]},
            "unstartable": {**FILE_KIND, "remove": ["/nonexistent/program", "{name}"]},
            "slow": {**FILE_KIND, "remove": ["sleep", "30"]}})
        self.cleanup["timeoutSeconds"] = 0.4
        self.write_project()
        files = {}
        for kind in ("failing-remove", "noop-remove", "unstartable", "slow"):
            files[kind] = self.root / ("thing-" + kind)
            files[kind].write_text("x")
            self.register(kind, str(files[kind]))
        gone = self.root / "never-existed"
        self.register("file", str(gone))
        for kind in ("broken-check", "wrong-text", "late-check"):
            self.register(kind, str(self.root / ("c-" + kind)))
        self.registry(json.dumps({"kind": "ghost", "name": "n", "created_by": "t", "at": "x"}))
        code, lines, _ = self.finish()
        self.assertEqual(code, 2)
        by_kind = {line.split()[1] if line.startswith(("FAILED", "removed", "already")) else line: line for line in lines}
        self.assertEqual(lines[0], "FAILED ghost n: unknown kind")
        self.assertRegex(by_kind["late-check"], r"^FAILED late-check .*c-late-check: verification failed after remove: exit 9 \(log ")
        self.assertRegex(by_kind["wrong-text"], r"^FAILED wrong-text .*: check failed: exit 7 \(log .*-check\.log\)$")
        self.assertRegex(by_kind["broken-check"], r"^FAILED broken-check .*: check failed: exit 9 \(log ")
        self.assertIn("already gone file %s" % gone, lines)
        self.assertRegex(by_kind["failing-remove"], r"^removed failing-remove .* \(remove failed: exit 5, log .*-remove\.log\)$")
        self.assertRegex(by_kind["noop-remove"], r"^FAILED noop-remove .*: still present after remove: exit 0 \(log ")
        self.assertRegex(by_kind["unstartable"], r"still present after remove: cannot start: .*\(log ")
        self.assertRegex(by_kind["slow"], r"still present after remove: timeout after 0.4 s \(log ")
        self.assertFalse(files["failing-remove"].exists())
        self.assertTrue(files["noop-remove"].exists())
        self.assertRegex(lines[-1], r"^run-cleanup: 1 removed, 1 already gone, 0 protected, 0 unregistered, 7 failed; detail in ")
        logs = list((self.tmpdir / "process/run-cleanup" / os.environ["PROCESS_RUN_ID"]).glob("*-remove.log"))
        self.assertTrue(logs)

    def test_a_remove_that_fails_on_a_resource_that_is_gone_exits_3_and_pool_variables_reach_the_command(self):
        self.start()
        proof = self.root / "pool-seen"
        self.cleanup["kinds"].update({
            "failing-remove": {**FILE_KIND, "remove": ["sh", "-c", 'rm -rf "$0"; exit 5', "{name}"]},
            "pooled": {**FILE_KIND, "poolEnvironment": True, "remove": ["sh", "-c", 'echo "$POOLVAR" > %s; rm -rf "$0"' % proof, "{name}"]}})
        self.extra = {"sqlPools": {"variable": "POOLVAR", "reviewerPool": "reviewer-pool"}}
        self.write_project()
        first, second = self.root / "one", self.root / "two"
        first.write_text("x")
        second.write_text("x")
        self.register("failing-remove", str(first))
        self.register("pooled", str(second))
        code, lines, _ = self.finish()
        self.assertEqual(code, 3)
        self.assertEqual(lines[0], "removed pooled %s" % second)
        self.assertEqual(proof.read_text().strip(), "reviewer-pool")
        self.assertIn("remove failed: exit 5", lines[1])
        code, again, _ = self.finish()
        self.assertEqual((code, again[:2]), (0, ["already gone pooled %s" % second, "already gone failing-remove %s" % first]))

    def test_a_kit_script_marker_runs_the_installed_script_and_a_missing_one_cannot_start(self):
        self.start()
        shown = self.root / "shown"
        probe = ["python3", "-I", "-B", "@process/scripts/train_project.py"]
        self.cleanup["kinds"].update({
            "kit": {**FILE_KIND, "remove": ["sh", "-c", 'rm -rf "$0"', "{name}"], "check": probe + ["{name}"]},
            "missing": {**FILE_KIND, "remove": ["python3", "@process/scripts/absent-script.py", "{name}"]}})
        self.write_project()
        shown.write_text("x")
        self.register("kit", str(shown))
        self.register("missing", str(shown))
        code, lines, _ = self.finish()
        self.assertEqual(code, 2)
        self.assertRegex("\n".join(lines), r"missing invalid installed script|cannot start: .*absent-script")

    def test_more_than_thirty_eight_items_are_folded_into_the_detail_file(self):
        self.start()
        for number in range(41):
            self.register("scratch-folder", str(self.scratch / ("n%02d" % number)))
        code, out, _ = self.main("finish")
        lines = out.splitlines()
        self.assertEqual((code, len(lines)), (0, 40))
        self.assertTrue(lines[38].startswith("... 3 more in "))
        self.assertIn("0 removed, 41 already gone", lines[39])
        document = json.loads(self.main("finish", "--json")[1])
        self.assertEqual((document["complete"], len(document["items"]), document["counts"]["already gone"]), (True, 41, 41))


class DiscoveryTests(CleanupCase):
    def configure(self, listing, created, patterns=("[ab]\\d",)):
        self.cleanup["discover"] = {"file": {"list": listing, "created": created, "patterns": list(patterns)}}
        self.write_project()

    def test_names_created_after_the_start_and_not_registered_are_reported_unregistered(self):
        self.start()
        self.configure(["sh", "-c", "printf 'a1\\nb2\\nc3\\nd4\\n\\nreg1\\n'"],
                       ["sh", "-c", 'case "$0" in a1) echo 2999-01-01T00:00:00Z;; b2) echo 2000-01-01T00:00:00Z;; '
                                    'reg1) echo 2999-01-01T00:00:00Z;; *) echo 2999-01-01T00:00:00.5+00:00;; esac', "{name}"],
                       patterns=("[ab]\\d", "d\\d", "reg\\d"))
        self.register("file", "reg1")
        code, lines, _ = self.finish()
        self.assertEqual(code, 2)
        self.assertEqual(lines[1:3], ["unregistered file a1", "unregistered file d4"])
        self.assertIn("1 already gone, 0 protected, 2 unregistered, 0 failed", lines[3])
        self.assertEqual(lines[0], "already gone file reg1")

    def test_the_run_start_is_exclusive_when_a_creation_time_equals_it(self):
        self.start()
        folder = self.tool["run_resources"].runs_folder(os.environ["PROCESS_RUN_ID"])
        Path(folder, "run.json").write_text(json.dumps({"start": {"seconds": 1795168800, "nanoseconds": 500}}))
        times = {"a1": "2026-11-20T10:00:00.0000005Z", "b2": "2026-11-20T10:00:00.000000501Z",
                 "c3": "2026-11-20T10:00:01Z", "d4": "2026-11-20T09:59:59.999999999Z", "a5": "2026-11-20T12:00:00.0000005+02:00"}
        script = "case \"$0\" in " + ";; ".join("%s) echo %s" % pair for pair in times.items()) + ";; esac"
        self.configure(["sh", "-c", "echo a1; echo b2; echo c3; echo d4; echo a5"], ["sh", "-c", script, "{name}"],
                       patterns=("[a-d]\\d",))
        code, lines, _ = self.finish()
        self.assertEqual((code, lines[:2]), (2, ["unregistered file b2", "unregistered file c3"]))
        self.assertIn("2 unregistered", lines[2])

    def test_a_discovery_that_cannot_be_read_is_one_failed_line_naming_the_reason(self):
        self.start()
        big = [sys.executable, "-c", "print('a1\\n' * 400000)"]
        cases = {
            "list exits non-zero": (["sh", "-c", "exit 3"], ["echo"], "list command: exit 3 (log "),
            "list cannot start": (["/nonexistent/lister"], ["echo"], "list command: cannot start: "),
            "list not a name": (["sh", "-c", "echo 'a b'"], ["echo"], "list output has a line that is not a name (log "),
            "list too long": (big, ["echo"], "list output is longer than 1 MiB, so it is not read as the whole listing (log "),
            "created fails": (["sh", "-c", "echo a1"], ["sh", "-c", "exit 4"], "created command for a1: exit 4 (log "),
            "created wrong shape": (["sh", "-c", "echo a1"], ["sh", "-c", "echo yesterday"], "created command for a1: not one RFC 3339 time (log "),
            "created two lines": (["sh", "-c", "echo a1"], ["sh", "-c", "echo 2999-01-01T00:00:00Z; echo x"], "not one RFC 3339 time"),
        }
        for label, (listing, created, message) in cases.items():
            with self.subTest(label):
                self.configure(listing, created)
                code, lines, _ = self.finish()
                self.assertEqual(code, 3)
                self.assertTrue(lines[0].startswith("FAILED discover file: "), lines[0])
                self.assertIn(message, lines[0])
                self.assertIn("0 unregistered, 1 failed", lines[-1])

    def test_a_timed_out_creation_command_is_a_failed_discovery(self):
        self.start()
        self.cleanup["timeoutSeconds"] = 0.3
        self.configure(["sh", "-c", "echo a1"], ["sleep", "30"])
        code, lines, _ = self.finish()
        self.assertEqual(code, 3)
        self.assertIn("created command for a1: timeout after 0.3 s", lines[0])


if __name__ == "__main__":
    unittest.main()
