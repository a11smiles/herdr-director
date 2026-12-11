import fcntl
import io
import json
import os
from pathlib import Path
import re
import runpy
import signal
import stat
import sys
import tempfile
import types
import unittest
import warnings
from unittest.mock import Mock, patch

from kit.runtime import settings as kit_settings


class HeavyLockMainCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = Path(kit_settings.__file__).resolve().parents[1] / "scripts"
        cls.api = runpy.run_path(str(scripts / "heavy-lock.py"))
        cls.g = cls.api["main"].__globals__

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.lock = self.tmp / "locks"
        self.home = self.tmp / "home"
        (self.home / ".config/director").mkdir(parents=True)
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, signal.pthread_sigmask(signal.SIG_BLOCK, []))
        self.runs = {}
        self.settings = {"lockDir": str(self.lock), "slots": 2}
        self.addCleanup(self.api["FIRST_STOP"].clear)

    def call(self, args, env=None, runs=None, settings=None, **patches):
        """(exit code, stderr text) of main(args) with project.json's heavyRuns `runs` and the machine `settings`."""
        runs = self.runs if runs is None else runs
        settings = self.settings if settings is None else settings
        folder = self.tmp / "settings"
        folder.mkdir(exist_ok=True)
        (folder / "heavy-lock.json").write_text(json.dumps(settings))
        environ = {"PATH": os.environ["PATH"], "DIRECTOR_SETTINGS_DIR": str(folder)}
        environ.update(env or {})
        fakes = dict(load_project=lambda path=None: runs, project_root=lambda: str(self.tmp), account_home=lambda: str(self.home))
        fakes.update(patches)
        err = io.StringIO()
        with patch.dict(self.g, fakes), patch("sys.stderr", err), warnings.catch_warnings():
            # a measuring interpreter runs helper threads, which makes os.fork() warn on stderr
            warnings.simplefilter("ignore", DeprecationWarning)
            # another test's unreaped child may be collected during this call
            warnings.simplefilter("ignore", ResourceWarning)
            code = self.api["main"](list(args), environ)
        return code, err.getvalue()


class HeavyLockMainRefusalTests(HeavyLockMainCase):
    def test_main_refuses_misuse_and_unusable_files_with_one_line_and_exit_2(self):
        usage = self.api["USAGE"]
        for args in ([], ["--wait"], ["--wait", "x", "make"], ["--wait", "5"], ["-x"]):
            with self.subTest(args=args):
                self.assertEqual(self.call(args), (2, usage + "\n"))
        failing = Mock(side_effect=self.api["Failure"]("project.json broke"))
        self.assertEqual(self.call(["make"], load_project=failing), (2, "heavy-lock: project.json broke\n"))
        (self.tmp / "settings").mkdir(exist_ok=True)
        code, text = self.call(["make"], settings={"nonsense": 1})
        self.assertEqual(code, 2)
        self.assertRegex(text, "heavy-lock: settings .*heavy-lock.json: unknown keys nonsense")
        self.assertEqual(self.call(["make"], runs={"orphanReclaimSeconds": 5}),
                         (2, "heavy-lock: bounded heavy runs require a disposable executor\n"))
        self.assertEqual(self.call(["--disposable", "sha256:" + "a" * 64, "x"], runs={"wrapper": "w.sh"}),
                         (2, "heavy-lock: project-wrapped commands require the managed disposable executor\n"))
        for args in (["--disposable"], ["--disposable", "sha256:" + "a" * 64], ["--disposable", "latest", "x"]):
            with self.subTest(args=args):
                self.assertEqual(self.call(args), (2, "heavy-lock: --disposable requires an immutable image ID and command\n"))
        refusal = self.tmp / "refusal.txt"
        env = {"HEAVY_LOCK_REFUSAL_FILE": str(refusal)}
        self.assertEqual(self.call([], env=env)[0], 2)
        self.assertEqual(refusal.read_text(), usage + "\n")
        for value in ("relative.txt", str(self.tmp), "", str(self.tmp / "no/such/dir/file")):
            self.assertEqual(self.call([], env={"HEAVY_LOCK_REFUSAL_FILE": value})[0], 2)
        self.assertFalse((self.tmp / "relative.txt").exists())
        (self.tmp / "target").write_text("keep")
        (self.tmp / "link").symlink_to(self.tmp / "target")
        self.assertEqual(self.call([], env={"HEAVY_LOCK_REFUSAL_FILE": str(self.tmp / "link")})[0], 2)
        self.assertEqual((self.tmp / "target").read_text(), "keep")
        with patch("sys.stderr", io.StringIO()):
            self.assertEqual(self.api["refuse"]("line é", 9, {"HEAVY_LOCK_REFUSAL_FILE": str(refusal)}), 9)
        self.assertEqual(refusal.read_text(), "line é\n")

    def test_main_reports_a_full_lock_a_bad_folder_and_interrupts_without_running_anything(self):
        ran = self.tmp / "ran"
        command = ["/bin/sh", "-c", "touch %s" % ran]
        (self.tmp / "afile").write_text("x")
        code, text = self.call(command, settings=dict(self.settings, lockDir=str(self.tmp / "afile/locks")))
        self.assertEqual((code, ran.exists()), (2, False))
        self.assertRegex(text, "heavy-lock: .*afile can't be made")
        folder = self.api["open_folder"](str(self.lock))
        os.close(folder)
        busy = open(self.lock / "slot-1", "a+")
        fcntl.flock(busy, fcntl.LOCK_EX)
        self.addCleanup(busy.close)
        code, text = self.call(["--wait", "0"] + command)
        self.assertEqual((code, ran.exists()), (3, False))
        self.assertRegex(text, "heavy-lock: refused after waiting 0 s: all 1 slots are held: slot-1 an unreadable holder record")
        busy.close()
        self.assertEqual(self.call(command, acquire_run=Mock(side_effect=KeyboardInterrupt)), (130, ""))
        self.assertEqual(self.call(command)[0], 0)
        self.assertTrue(ran.exists())

    def test_a_project_wrapper_runs_under_a_supervising_broker_unless_the_settings_path_is_not_the_pinned_one(self):
        wrapper = self.tmp / "w.sh"
        wrapper.write_text("#!/bin/sh\necho \"$@\" > %s\n" % (self.tmp / "wrapped"))
        wrapper.chmod(0o755)
        runs = {"wrapper": "w.sh", "waitSeconds": 3}
        supervised = Mock(return_value=44)
        pinned = self.home / ".config/director"
        (pinned / "heavy-lock.json").write_text(json.dumps(self.settings))
        code, _ = self.call(["--wait", "1", "arg"], env={"DIRECTOR_SETTINGS_DIR": str(pinned)}, runs=runs, supervised=supervised)
        self.assertEqual(code, 44)
        supervised.assert_called_once()
        self.assertEqual(supervised.call_args.args[0], ["--wait", "1", "arg"])
        self.assertEqual(self.call(["-x", "arg"], env={"DIRECTOR_SETTINGS_DIR": str(pinned)}, runs=runs, supervised=supervised)[0], 44)
        code, text = self.call(["--load", "arg"], runs=runs, settings=dict(self.settings, slots=3))  # not the pinned file: run in place
        self.assertEqual((code, text), (0, ""))
        self.assertEqual((self.tmp / "wrapped").read_text().strip(), "--load arg")


class HeavyLockMainRunTests(HeavyLockMainCase):
    def test_the_command_runs_with_its_proof_and_without_the_refusal_variable_and_the_slot_is_released(self):
        out = self.tmp / "out"
        script = 'echo "$HEAVY_LOCK_HOLDER" > %s; echo "${HEAVY_LOCK_REFUSAL_FILE-unset}" >> %s; cat "${HEAVY_LOCK_HOLDER#*:*:}" >> %s; exit 5' % ((out,) * 3)
        code, text = self.call(["/bin/sh", "-c", script], env={"HEAVY_LOCK_REFUSAL_FILE": str(self.tmp / "ref")})
        self.assertEqual((code, text), (5, ""))
        proof, refusal, record = out.read_text().splitlines()
        self.assertRegex(proof, r"^\d+:\d+:%s$" % re.escape(str(self.lock / "slot-1")))
        self.assertEqual(refusal, "unset")
        self.assertEqual(json.loads(record)["command"][:2], ["/bin/sh", "-c"])
        self.assertEqual((self.lock / "slot-1").read_text(), "")
        self.assertEqual(self.call(["/bin/sh", "-c", "kill -9 $$"])[0], 137)
        code, text = self.call(["/nonexistent/tool"])
        self.assertEqual(code, 127)
        self.assertEqual(text, "heavy-lock: /nonexistent/tool can't be run: No such file or directory\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.lock).st_mode), 0o700)

    def test_a_stale_holder_a_wait_and_a_vanished_slot_file_are_reported_before_or_instead_of_running(self):
        lane = self.api
        folder = lane["open_folder"](str(self.lock))
        self.addCleanup(os.close, folder)
        (self.lock / "slot-1").write_text(json.dumps({"pid": 99, "command": ["old", "job"]}))
        code, text = self.call(["/bin/sh", "-c", "exit 0"])
        self.assertEqual(code, 0)
        self.assertEqual(text, "heavy-lock: reclaimed slot-1 pid 99 running old job from a stale holder whose process is gone\n")
        code, text = self.call(["/bin/sh", "-c", "exit 0"], is_reviewer=lambda runs, environ: True)
        self.assertEqual((code, text), (0, "heavy-lock: waited 0.0 s for a slot (waiting time, not working time)\n"))
        def taking(waited):
            def take(*args, **kwargs):
                held, _ = lane["try_slot"](folder, 1, str(self.lock))
                return [held], None, waited
            return take
        command = ["/bin/sh", "-c", "exit 0"]
        code, text = self.call(command, acquire_run=taking(2.25))
        self.assertEqual((code, text), (0, "heavy-lock: waited 2.2 s for a slot (waiting time, not working time)\n"))
        code, text = self.call(command, acquire_run=taking(None), slot_path=lambda h, p: None)
        self.assertEqual((code, text), (2, "heavy-lock: the held slot file is gone from %s\n" % self.lock))
        calls = []
        code, text = self.call(command, acquire_run=taking(None),
                               slot_path=lambda h, p: calls.append(1) or (str(self.lock / "slot-1") if len(calls) < 2 else None))
        self.assertEqual((code, text), (2, "heavy-lock: the held slot file is gone from %s\n" % self.lock))
        self.assertEqual(self.call(command, acquire_run=taking(None), run=Mock(side_effect=KeyboardInterrupt))[0], 130)

    def test_a_load_run_holds_every_development_slot_and_a_slot_kept_by_a_survivor_keeps_its_record(self):
        wrapper = self.tmp / "w.sh"
        wrapper.write_text('#!/bin/sh\ncat "${HEAVY_LOCK_HOLDER#*:*:}" > %s\n' % (self.tmp / "record"))
        wrapper.chmod(0o755)
        runs = {"wrapper": "w.sh"}
        code, text = self.call(["--load", "go"], runs=runs, settings=dict(self.settings, slots=3))
        self.assertEqual((code, text), (0, ""))
        record = json.loads((self.tmp / "record").read_text())
        self.assertEqual(len(record["holders"]), 2)
        self.assertEqual([json.loads(Path(self.lock / name).read_text() or "{}") for name in ("slot-1", "slot-2")], [{}, {}])
        self.assertEqual(record["command"], [str(self.tmp / "w.sh"), "--load", "go"])

        def survivor(command, environ, keep=(), broker=False, kept=None):
            kept.append(True)
            return 0
        code, text = self.call(["/bin/sh", "-c", "exit 0"], run=survivor)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.lock / "slot-1").read_text())["command"], ["/bin/sh", "-c", "exit 0"])
        self.assertTrue(self.api["load_requested"](["--wait", "3", "--load", "x"], {"wrapper": "w"}))
        self.assertFalse(self.api["load_requested"](["--load", "x"], {}))
        self.assertFalse(self.api["load_requested"](["x"], {"wrapper": "w"}))


class HeavyLockAdmissionEntryTests(HeavyLockMainCase):
    def test_an_admitted_entry_uses_the_account_settings_and_yields_to_a_supervisor_cancel(self):
        lane = self.api
        prefix = lane["native_prefix"]()
        witness = str(self.tmp / "witness")
        parent = (os.path.realpath(prefix[0]), prefix + [witness, "py"], 1, (1, 1), None)
        (self.home / ".config/director/heavy-lock.json").write_text(json.dumps(self.settings))
        env = {"HEAVY_LOCK_HOLDER": "9:9:x", "DIRECTOR_SETTINGS_DIR": "/nonexistent"}
        code, text = self.call([lane["ADMISSION"], "/bin/sh", "-c", "exit 4"], env=env, native_process=lambda pid: parent)
        self.assertEqual((code, text), (4, ""))
        self.assertTrue(os.path.isdir(witness + ".started"))
        code, text = self.call([lane["ADMISSION"], "/bin/sh", "-c", "exit 4"], env=env, native_process=lambda pid: parent)
        self.assertEqual((code, text), (128 + signal.SIGINT, ""))
        stranger = ("/bin/sh", ["sh"], 1, (1, 1), None)
        code, _ = self.call([lane["ADMISSION"], "/bin/sh", "-c", "exit 6"], env=env, native_process=lambda pid: stranger)
        self.assertEqual(code, 6)

    def test_a_disposable_run_hands_the_slots_to_the_container_executor_and_reports_its_output(self):
        lane = self.api
        image = "sha256:" + "b" * 64
        seen = {}

        class ExecutorRefused(Exception):
            pass

        def run_container(argv, image_id, command, reservation):
            seen.update(argv=argv, image=image_id, command=command, reservation=reservation)
            if command[-1] == "refuse":
                raise ExecutorRefused("no engine")
            return 3, b"container output"
        modules = {"runtime.build_checks": types.SimpleNamespace(run_container=run_container),
                   "runtime.dispatch": types.SimpleNamespace(Refused=ExecutorRefused),
                   "runtime.worker": types.SimpleNamespace(worker_argv=lambda image_id, command: ["docker", image_id] + command)}
        stdout = io.TextIOWrapper(io.BytesIO())
        with patch.dict(sys.modules, modules), patch("sys.stdout", stdout), patch("sys.path", sys.path[:]):
            code, text = self.call(["--disposable", image, "build", "now"], runs={"orphanReclaimSeconds": 1800})
            self.assertEqual((code, text), (3, ""))
            self.assertEqual(seen["argv"], ["docker", image, "build", "now"])
            self.assertEqual((seen["image"], seen["command"], seen["reservation"][2]), (image, ["build", "now"], 1800))
            self.assertEqual(len(seen["reservation"][1]), 1)
            code, text = self.call(["--disposable", image, "refuse"], runs={})
            self.assertEqual((code, text), (2, "heavy-lock: no engine\n"))
            self.assertEqual(seen["reservation"][2], 3600)
        self.assertEqual(stdout.buffer.getvalue() if hasattr(stdout.buffer, "getvalue") else b"", b"container output")


if __name__ == "__main__":
    unittest.main()
