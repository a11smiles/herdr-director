import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import process_is_gone
from test_heavy_lane_ledger import RunCase


class HeavyLaneRunTests(RunCase):
    def held(self, slot=1):
        held, _ = self.api["try_slot"](self.fd, slot)
        self.addCleanup(held.close)
        return held

    def ledger(self):
        return [json.loads(path.read_text()) for path in sorted((self.lock / "runs").glob("*.json"))]

    def test_run_group_records_the_group_before_the_command_runs_and_returns_its_status(self):
        lane = self.api
        held = self.held()
        self.assertEqual(lane["run_group"](["/bin/sh", "-c", "exit 7"], [held], ["make", "all"]), 7)
        [entry] = self.ledger()
        self.assertEqual((entry["command"], entry["slot"], entry["outer"], entry["ports"]), (["make", "all"], "slot-1", False, []))
        slot = json.loads((self.lock / "slot-1").read_text())
        self.assertEqual((slot["pid"], slot["group"], slot["command"]), (os.getpid(), entry["group"], ["make", "all"]))
        self.assertEqual(lane["run_group"](["/bin/sh", "-c", "kill -9 $$"], [held], ["x"]), -9)
        self.assertEqual(lane["run_group"](["/bin/sh", "-c", "echo $0 > out"], [], ["x"], cwd=str(self.root)), 0)
        self.assertEqual((self.root / "out").read_text().strip(), "/bin/sh")
        self.assertEqual(len(self.ledger()), 2)
        self.assertEqual(lane["run_group"](["/bin/sh", "-c", "exit 0"], [held], ["x"], outer=True), 0)  # no record rewrite
        with self.assertRaises(OSError):
            lane["run_group"](["/nonexistent/command"], [held], ["x"])
        self.assertEqual(lane["run"](["/nonexistent/command"], 1), 127)

    def test_a_ledger_that_cannot_be_written_never_stops_the_command(self):
        lane, held = self.api, self.held()
        with patch.dict(self.g, write_entry=Mock(side_effect=OSError(28, "No space left on device"))):
            read, write = os.pipe()
            saved = os.dup(2)
            os.dup2(write, 2)
            try:
                code = lane["run_group"](["/bin/sh", "-c", "exit 4"], [held], ["x"])
            finally:
                os.dup2(saved, 2)
                os.close(saved)
                os.close(write)
            self.assertEqual(code, 4)
            # Other tests' garbage collection may also write to fd 2 while it is redirected; the message must be present.
            self.assertIn("heavy-lane: the run ledger can't be written: No space left on device\n", os.read(read, 65536).decode())
            os.close(read)

    def test_an_interrupted_wait_kills_the_whole_group_and_reaps_it(self):
        lane, held = self.api, self.held()
        marker = self.lock / "member.pid"
        real_wait = subprocess.Popen.wait
        calls = []

        def interrupted(process, *args, **kwargs):
            if not calls:
                calls.append(process.pid)
                while True:  # the group is running: let it show its pid
                    time.sleep(0.05)
                    if (self.lock / "runs" / ("%d.json" % process.pid)).exists():
                        break
                raise KeyboardInterrupt
            return real_wait(process, *args, **kwargs)
        with patch.object(subprocess.Popen, "wait", interrupted), self.assertRaises(KeyboardInterrupt):
            lane["run_group"](["/bin/sh", "-c", "sleep 60 & echo $! > '%s'; wait" % marker], [held], ["x"])
        # the group leader is reaped; its member may linger as an unreaped zombie where nothing adopts orphans
        self.assertTrue(process_is_gone(int(marker.read_text())))
        process = Mock(pid=2 ** 22 - 7)
        lane["cancel_group"](process, False)
        process.wait.assert_called_once_with()
        process = Mock(pid=2 ** 22 - 7)
        with patch("os.killpg", side_effect=ProcessLookupError) as killpg, \
                patch("signal.pthread_sigmask", side_effect=[("old",), None]) as mask:
            lane["cancel_group"](process, True)
        self.assertEqual([call.args[1] for call in killpg.call_args_list], [signal.SIGTERM, signal.SIGKILL])
        process.wait.assert_any_call(timeout=2)
        self.assertEqual(mask.call_args_list[-1].args, (signal.SIG_SETMASK, ("old",)))
        process = Mock(pid=2 ** 22 - 7)
        process.wait.side_effect = [subprocess.TimeoutExpired("x", 2), 0]
        with patch("os.killpg"), patch("signal.pthread_sigmask", return_value=None):
            lane["cancel_group"](process, True)
        self.assertEqual(process.wait.call_count, 2)

    def test_a_graceful_project_selects_its_cancellation_before_launch(self):
        lane, held = self.api, self.held()
        seen = []
        self.g.update(SCRIPT="project/h.py", HOOKS={"graceful_cancellation": lambda command: seen.append(command) or True})
        with patch.dict(self.g, cancel_group=Mock()):
            started, wait = [], subprocess.Popen.wait

            def interrupted(process, *args, **kwargs):
                started.append(process)
                raise KeyboardInterrupt

            with patch.object(subprocess.Popen, "wait", interrupted), self.assertRaises(KeyboardInterrupt):
                lane["run_group"](["/bin/sh", "-c", "exit 0"], [held], ["x"])
            for process in started:  # cancel_group is a mock here: reap the real child so no Popen is dropped running
                wait(process)
            self.g["cancel_group"].assert_called_once()
            self.assertIs(self.g["cancel_group"].call_args.args[1], True)
        self.assertEqual(seen, [["/bin/sh", "-c", "exit 0"]])
        with patch.object(subprocess, "Popen", side_effect=OSError(2, "no")), self.assertRaises(OSError):
            lane["run_group"](["x"], [], ["x"])

    def test_run_holds_a_slot_or_every_slot_with_load_loops_and_reports_signal_exits(self):
        lane = self.api
        self.assertEqual(lane["run"](["/bin/sh", "-c", "exit 3"], 1), 3)
        self.assertEqual(lane["run"](["/bin/sh", "-c", "kill -9 $$"], 1), 128 + 9)
        with open(self.lock / "slot-1", "a+") as probe:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released after the run
        self.assertEqual(lane["loader"](0)[:2], [sys.executable, "-I"])
        self.assertEqual(lane["loader"](0)[-1], str(os.getpid()))
        started = []
        real = subprocess.Popen

        def recording(command, *args, **kwargs):
            process = real(command, *args, **kwargs)
            if command[0] == "/bin/sleep":
                started.append(process)
            return process
        self.g.update(SLOTS=1, LOADERS=3)
        with patch.dict(self.g, loader=lambda number: ["/bin/sleep", "30"]), patch.object(subprocess, "Popen", recording):
            self.assertEqual(lane["run"](["/bin/sh", "-c", "exit 0"], 1, load=True), 0)
        self.assertEqual(len(started), 3)
        self.assertTrue(all(process.returncode is not None for process in started))
        self.assertIn("--load", json.loads((self.lock / "slot-1").read_text())["command"])
        with patch.dict(self.g, inherited_slots=lambda load=False: contextlib.nullcontext([]), run_group=lambda *a, **k: -15):
            self.assertEqual(lane["run"](["x"], 1, outer=True), 128 + 15)
        with self.assertRaises(lane["Refused"]):
            held = self.held()
            lane["run"](["x"], 0)
        with self.assertRaises(SystemExit) as stop:
            lane["terminated"](signal.SIGTERM, None)
        self.assertEqual(stop.exception.code, 128 + signal.SIGTERM)


class HeavyLaneProofTests(RunCase):
    def setUp(self):
        super().setUp()
        self.parent = os.getppid()
        self.held, _ = self.api["try_slot"](self.fd, 1)
        self.addCleanup(self.held.close)
        self.api["record"](self.held, ["make", "all"], self.parent)
        self.proof = "%d:%d:%s" % (self.held.fileno(), self.parent, self.lock / "slot-1")
        self.issuer = SimpleNamespace(proves_launch=Mock(return_value=True), expected_slots=Mock(return_value=None),
                                      native_process_info=lambda pid: (1, 1, False), Failure=ValueError)
        patcher = patch.dict(self.g, lock_folder=lambda: str(self.lock), lock_module=lambda: self.issuer)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_holder_proof_needs_the_inherited_slot_an_ancestor_the_issuers_launch_and_its_own_record(self):
        proves = self.api["holds_proof"]
        self.assertTrue(proves(self.proof))
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": self.proof}):
            self.assertTrue(self.api["holds_lock"]())
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HEAVY_LOCK_HOLDER", None)
            self.assertFalse(self.api["holds_lock"]())
        fd, path = self.held.fileno(), str(self.lock / "slot-1")
        os.mkfifo(self.lock / "slot-9")
        (self.lock / "reviewer-1").write_text("")
        (self.lock / "notslot").write_text("")
        elsewhere = self.root / "slot-4"
        elsewhere.write_text("")
        cases = {"no match": "x", "eleven digits": "12345678901:1:" + path, "other folder": "%d:%d:%s" % (fd, self.parent, elsewhere),
                 "bad name": "%d:%d:%s" % (fd, self.parent, self.lock / "notslot"), "missing": "%d:%d:%s" % (fd, self.parent, self.lock / "slot-8"),
                 "fifo": "%d:%d:%s" % (fd, self.parent, self.lock / "slot-9"),
                 "other file": "%d:%d:%s" % (fd, self.parent, self.lock / "reviewer-1"),
                 "closed descriptor": "999:%d:%s" % (self.parent, path),
                 "not an ancestor": "%d:%d:%s" % (fd, 4242, path), "not the record's pid": "%d:%d:%s" % (fd, 1, path)}
        for label, value in cases.items():
            with self.subTest(label):
                self.assertFalse(proves(value))
        self.issuer.proves_launch.return_value = False
        self.assertFalse(proves(self.proof))
        self.issuer.proves_launch.return_value = True
        with patch.dict(self.g, lock_module=lambda: None):
            self.assertFalse(proves(self.proof))
        other = open(self.lock / "slot-1", "r+")  # another description than the one that holds the slot
        self.addCleanup(other.close)
        self.assertFalse(proves("%d:%d:%s" % (other.fileno(), self.parent, path)))
        self.held.close()
        free = open(self.lock / "slot-1", "r+")
        self.addCleanup(free.close)
        self.assertFalse(proves("%d:%d:%s" % (free.fileno(), self.parent, path)))  # a free slot proves nothing
        self.assertTrue(isinstance(self.api["holds_proof"].__doc__, str))

    def test_ancestry_is_read_one_native_parent_at_a_time_and_gives_up_on_bad_data(self):
        is_ancestor = self.api["is_ancestor"]
        parents = {self.parent: 500, 500: 40, 40: 1}
        self.issuer.native_process_info = lambda pid: (parents[pid], 1, False)
        self.assertTrue(is_ancestor(self.parent))
        self.assertTrue(is_ancestor(500))
        self.assertTrue(is_ancestor(40))
        self.assertFalse(is_ancestor(77))
        for error in (OSError, ValueError, IndexError, TypeError, OverflowError, ValueError):
            self.issuer.native_process_info = Mock(side_effect=error)
            self.assertFalse(is_ancestor(77))
        self.issuer.native_process_info = lambda pid: ("x", 1, False)
        self.assertFalse(is_ancestor(77))
        self.issuer.native_process_info = lambda pid: (self.parent, 1, False)  # a cycle
        with patch.dict(self.g, MAX_STEPS=5):
            self.assertFalse(is_ancestor(77))
        with patch.dict(self.g, lock_module=lambda: None):
            self.assertFalse(is_ancestor(77))
            self.assertTrue(is_ancestor(self.parent))

    def test_inherited_slots_are_retained_only_for_a_complete_issuer_authenticated_collection(self):
        lane = self.api
        fd = self.held.fileno()
        names = {"slot-1"}

        def inherit(load=False, env=None):
            with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": env or self.proof}), \
                    patch.dict(self.g, holds_proof=lambda value: True):
                with lane["inherited_slots"](load=load) as opened:
                    self.assertEqual([f.fileno() for f in opened], [fd] * len(opened))
                    return len(opened)
        self.assertEqual(inherit(), 1)
        os.fstat(fd)  # the descriptor itself is left open
        self.issuer.expected_slots.return_value = names
        self.assertEqual(inherit(load=True), 1)
        self.issuer.expected_slots.assert_called_with(self.parent, require_load=True)
        failures = {
            "issuer wants more": lambda: setattr(self.issuer.expected_slots, "return_value", {"slot-1", "slot-2"}),
            "issuer failure": lambda: setattr(self.issuer.expected_slots, "side_effect", ValueError("no")),
            "issuer os error": lambda: setattr(self.issuer.expected_slots, "side_effect", OSError("no")),
        }
        for label, arrange in failures.items():
            with self.subTest(label):
                self.issuer.expected_slots = Mock(return_value=names)
                arrange()
                with self.assertRaisesRegex(lane["Failure"], "not complete for the issuer"):
                    inherit()
        self.issuer.expected_slots = Mock(return_value=None)
        for holders, text in (([self.proof, self.proof], "collection is invalid"), (["other"], "collection is invalid"),
                              ([self.proof, 5], "collection is invalid"), ("no", "collection is invalid"), ([], "collection is invalid")):
            with self.subTest(holders=holders):
                self.api["record"](self.held, ["x"], self.parent, None, None)
                self.held.seek(0)
                self.held.truncate(0)
                self.held.write(json.dumps({"pid": self.parent, "holders": holders}))
                self.held.flush()
                with self.assertRaisesRegex(lane["Failure"], text):
                    inherit()
        self.held.seek(0)
        self.held.truncate(0)
        self.held.write(json.dumps({"pid": self.parent, "holders": [self.proof, "%d:%d:%s" % (fd, self.parent + 1, self.lock / "slot-1")]}))
        self.held.flush()
        with self.assertRaisesRegex(lane["Failure"], "collection is invalid"):
            inherit()
        self.held.seek(0)
        self.held.truncate(0)
        self.held.write("[")
        self.held.flush()
        with self.assertRaisesRegex(lane["Failure"], "can't be read: JSONDecodeError"):
            inherit()
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "junk"}), self.assertRaisesRegex(lane["Failure"], "proof is unavailable"):
            with lane["inherited_slots"]():
                pass
        with patch.dict(self.g, lock_module=lambda: None, holds_proof=lambda value: True):
            self.held.seek(0)
            self.held.truncate(0)
            self.held.write(json.dumps({"pid": self.parent}))
            self.held.flush()
            with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": self.proof}), self.assertRaisesRegex(lane["Failure"], "not complete"):
                with lane["inherited_slots"]():
                    pass


class HeavyLaneModuleTests(RunCase):
    def test_the_admission_module_is_loaded_from_the_kit_once_and_never_by_import(self):
        lane = self.api
        lane["lock_module"].cache_clear()
        module = lane["lock_module"]()
        self.assertIs(module, lane["lock_module"]())
        self.assertEqual(module.__file__, str(self.kit / "scripts/heavy-lock.py"))
        self.assertTrue(callable(module.native_process_info))
        self.assertNotIn("heavy_lock", sys.modules)
        lane["lock_module"].cache_clear()
        (self.kit / "scripts/heavy-lock.py").write_text("def broken(:\n")
        self.assertIsNone(lane["lock_module"]())
        lane["lock_module"].cache_clear()
        (self.kit / "scripts/heavy-lock.py").unlink()
        self.assertIsNone(lane["lock_module"]())
        lane["lock_module"].cache_clear()

    def test_lock_folder_follows_heavy_locks_own_derivation_from_the_account_settings(self):
        lane = self.api
        seen = {}

        def load_settings(environ):
            seen.update(environ)
            return {"lockDir": "/chosen"}
        issuer = SimpleNamespace(load_project=lambda: {"p": 1}, load_settings=load_settings, Failure=ValueError,
                                 lock_path=lambda runs, settings: "%s|%s" % (runs, settings["lockDir"]))
        with patch.dict(self.g, lock_module=lambda: issuer, user_home=lambda: "/home/acct"):
            self.assertEqual(lane["lock_folder"](), "{'p': 1}|/chosen")
            self.assertEqual(seen["DIRECTOR_SETTINGS_DIR"], "/home/acct/.config/director")
            issuer.load_project = Mock(side_effect=ValueError("bad"))
            self.assertIsNone(lane["lock_folder"]())
        with patch.dict(self.g, lock_module=lambda: None):
            self.assertIsNone(lane["lock_folder"]())


if __name__ == "__main__":
    unittest.main()
