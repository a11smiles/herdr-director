import errno
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_heavy_lock_process_table import HeavyLockKernelCase


class HeavyLockStopTests(HeavyLockKernelCase):
    def test_a_stop_signal_is_recorded_once_and_a_nested_one_changes_nothing(self):
        terminated, ignored = self.api["terminated"], self.api["ignored"]
        self.assertIsNone(ignored(1, None))
        with patch.dict(self.g, ignore_stopping=lambda: terminated(signal.SIGINT, None)):
            with self.assertRaises(SystemExit) as stop:
                terminated(signal.SIGTERM, None)
        self.assertEqual(stop.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(self.api["FIRST_STOP"], {"signal": [signal.SIGTERM]})
        self.assertIsNone(terminated(signal.SIGHUP, None))  # a later stop returns at once; the first owns the exit code
        self.assertEqual(self.api["FIRST_STOP"], {"signal": [signal.SIGTERM]})
        self.api["FIRST_STOP"].clear()
        self.api["ignore_stopping"]()
        self.assertTrue(all(signal.getsignal(n) is ignored for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)))
        self.assertTrue({signal.SIGINT, signal.SIGTERM, signal.SIGHUP} <= signal.pthread_sigmask(signal.SIG_BLOCK, []))

    def test_the_start_of_a_native_admission_is_claimed_by_exactly_one_party(self):
        claim = self.api["claim_start"]
        witness = str(self.tmp / "broker")
        self.assertTrue(claim(witness))
        self.assertTrue(os.path.isdir(witness + ".started"))
        self.assertFalse(claim(witness))

    def test_stop_ends_the_group_with_term_then_kill_and_a_broker_with_kill_or_int(self):
        stop = self.api["stop"]
        quick = self.spawn()
        with patch.dict(self.g, GRACE=5):
            stop(quick)
        self.assertEqual(quick.returncode, -signal.SIGTERM)
        stubborn = self.spawn("trap '' TERM; while :; do sleep 1; done")
        time.sleep(0.2)
        with patch.dict(self.g, GRACE=0.3):
            stop(stubborn)
        self.assertEqual(stubborn.returncode, -signal.SIGKILL)
        gone = Mock(pid=2 ** 22 - 13, wait=Mock(return_value=0))
        stop(gone)  # a group already gone is no error
        self.assertEqual(gone.wait.call_count, 1)
        witness = str(self.tmp / "witness")
        broker = self.spawn("sleep 60", "a", witness)
        stop(broker, broker=True)
        self.assertEqual(broker.returncode, -signal.SIGKILL)  # cancellation won the start decision
        self.assertTrue(os.path.isdir(witness + ".started"))
        started = self.spawn("trap 'exit 7' INT; while :; do sleep 0.1; done", "a", witness)
        time.sleep(0.3)
        stop(started, broker=True)  # the admission already claimed: the supervisor sends SIGINT and waits
        self.assertEqual(started.returncode, 7)

    def test_a_denied_signal_is_an_error_unless_native_inspection_proves_the_group_has_ended(self):
        signal_group, ended_group = self.api["signal_group"], self.api["ended_group"]
        process = Mock(pid=2 ** 22 - 15)
        with patch("os.killpg", side_effect=PermissionError(1, "no")):
            with patch.dict(self.g, ended_group=lambda group: True):
                self.assertIsNone(signal_group(process, signal.SIGTERM))
            with patch.dict(self.g, ended_group=lambda group: False), self.assertRaises(PermissionError):
                signal_group(process, signal.SIGTERM)
        with patch("os.killpg") as killpg:
            signal_group(process, signal.SIGKILL)
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        with patch("sys.platform", "linux"):
            self.assertFalse(ended_group(5))
        with patch("ctypes.CDLL", side_effect=OSError):
            self.assertFalse(ended_group(5))

    @unittest.skipUnless(sys.platform == "darwin", "macOS libproc")
    def test_a_darwin_group_has_ended_only_when_every_listed_member_is_a_zombie_or_gone(self):
        ended_group = self.api["ended_group"]
        zombie = subprocess.Popen(["/usr/bin/true"], start_new_session=True)
        self.children.append(zombie)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not ended_group(zombie.pid):
            time.sleep(0.05)
        self.assertTrue(ended_group(zombie.pid))
        self.assertTrue(ended_group(2 ** 22 - 17))  # a group with no member listed has ended
        live = self.spawn()
        self.assertFalse(ended_group(live.pid))
        with patch.dict(self.g, native_process=Mock(side_effect=ProcessLookupError)):
            self.assertTrue(ended_group(live.pid))
        with patch.dict(self.g, native_process=Mock(side_effect=ProcessLookupError)), patch("ctypes.CDLL") as cdll:
            lib = cdll.return_value
            sizes = iter([8, 8, 8, 12])
            lib.proc_listpids.side_effect = lambda *a: next(sizes)
            self.assertFalse(ended_group(live.pid))  # a record that fills its buffer is incomplete
            lib.proc_listpids.side_effect = lambda *a: 0
            self.assertFalse(ended_group(live.pid))


class HeavyLockDisposableTests(HeavyLockKernelCase):
    def test_removal_of_a_disposable_container_is_proven_by_rm_or_by_an_empty_inventory_of_the_right_engine(self):
        remove = self.api["remove_disposable"]
        done = lambda code, out=b"": subprocess.CompletedProcess([], code, out, b"")
        identity = "a" * 64

        def outcome(*results):
            with patch.object(subprocess, "run", side_effect=list(results)) as run:
                value = remove(identity, 5, b"engine-1", ("docker", "--host", "h"))
            return value, [call.args[0] for call in run.call_args_list]
        self.assertEqual(outcome(done(0)), (True, [["docker", "--host", "h", "rm", "--force", "--volumes", identity]]))
        self.assertEqual(outcome(done(1), done(0, b"engine-1\n"), done(0, b""))[0], True)
        self.assertEqual(outcome(done(1), done(0, b"engine-1\n"), done(0, identity.encode()))[0], False)
        self.assertEqual(outcome(done(1), done(0, b"engine-2\n"))[0], False)
        self.assertEqual(outcome(done(1), done(1))[0], False)
        self.assertEqual(outcome(done(1), done(0, b"engine-1"), done(1))[0], False)
        self.assertEqual(outcome(OSError("no docker"))[0], False)
        self.assertEqual(outcome(subprocess.TimeoutExpired("docker", 1))[0], False)
        self.assertFalse(remove(identity, 0, b"engine-1"))  # no time left to ask

    def test_retiring_waits_for_the_bound_and_confirms_removal_until_it_is_proven(self):
        retire = self.api["retire_disposable"]

        class Clock:
            def __init__(self):
                self.now, self.slept = 0.0, []

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.slept.append(seconds)
                self.now += seconds
        clock, asked = Clock(), []
        self.assertTrue(retire("id", 100, lambda i, t: asked.append(t) or True, clock))
        self.assertEqual((clock.slept, asked), ([70], [30.0]))
        clock, answers, missed = Clock(), [False, False, True], []
        self.assertTrue(retire("id", 10, lambda i, t: answers.pop(0), clock, missed=lambda: missed.append(1)))
        self.assertEqual(missed, [])
        clock, calls, missed = Clock(), [], []
        late = retire("id", 1, lambda i, t: calls.append(t) or len(calls) >= 8, clock, missed=lambda: missed.append(1))
        self.assertFalse(late)  # confirmed, but after the bound
        self.assertEqual(calls[-1], 30)
        self.assertEqual(missed, [1])

    def test_a_reservation_is_refused_when_invalid_and_otherwise_kept_by_an_independent_keeper(self):
        guard, finish = self.api["guard_disposable"], self.api["finish_disposable"]
        slot = open(self.tmp / "slot-1", "a+")
        self.addCleanup(slot.close)
        identity = "c" * 64
        for args in (("short", [slot], 5, b"e", ("docker",)), (identity, [], 5, b"e", ("docker",)), (identity, [slot], 0, b"e", ("docker",)),
                     (identity, [slot], 5, b"", ("docker",)), (identity, [slot], True, b"e", ("docker",))):
            with self.subTest(args=args[:1] + args[2:3]), self.assertRaisesRegex(self.api["Failure"], "invalid disposable slot reservation"):
                guard(*args)
        with patch("os.fork", side_effect=OSError(11, "no")), self.assertRaises(OSError):
            guard(identity, [slot], 5, "engine", ("docker",))
        removed = []
        fakes = dict(remove_disposable=lambda key, timeout, engine, docker: removed.append((key, engine)) or True,
                     ignore_stopping=lambda: None)
        with patch.dict(self.g, fakes):
            keeper, writer = guard(identity, [slot], 1, b"engine", ("docker",))
            self.assertEqual(self.api["json"].loads((self.tmp / "slot-1").read_text())["command"], ["disposable container", identity])
            finish((keeper, writer), True)  # removed by the caller: the keeper is told and exits
        self.assertEqual(self.api["json"].loads((self.tmp / "slot-1").read_text()),
                         {"pid": os.getpid(), "command": ["disposable container", identity]})

    def test_a_keeper_never_told_of_removal_removes_the_container_itself_and_records_how_it_went(self):
        guard, finish = self.api["guard_disposable"], self.api["finish_disposable"]
        slot = open(self.tmp / "slot-1", "a+")
        self.addCleanup(slot.close)
        identity = "d" * 64
        fakes = dict(remove_disposable=lambda key, timeout, engine, docker: True, ignore_stopping=lambda: None)
        with patch.dict(self.g, fakes):
            keeper, writer = guard(identity, [slot], 1, b"engine", ("docker",))
            with patch.object(threading, "Thread", wraps=threading.Thread) as thread:
                finish((keeper, writer), False)  # not removed: nobody tells the keeper, which cleans up and exits by itself
            thread.assert_called_once()
            self.assertIs(thread.call_args.kwargs["target"], os.waitpid)
        deadline = time.monotonic() + 8
        text = ""
        while time.monotonic() < deadline:
            text = (self.tmp / "slot-1").read_text()
            if "retired disposable container" in text:
                break
            time.sleep(0.1)
        self.assertEqual(self.api["json"].loads(text)["command"], ["retired disposable container", identity, "within bound"])


if __name__ == "__main__":
    unittest.main()
