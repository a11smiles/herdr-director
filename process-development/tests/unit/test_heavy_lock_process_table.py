import errno
import os
from pathlib import Path
import runpy
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime import settings as kit_settings

SIZE = 648


def record(pid, start=(7, 9), state=1, uids=(1, 1, 1), group=0, flag=0):
    data = bytearray(SIZE)
    struct.pack_into("qi", data, 0, *start)
    data[36] = state
    struct.pack_into("i", data, 40, pid)
    for offset, uid in zip((392, 396, 420), uids):
        struct.pack_into("I", data, offset, uid)
    struct.pack_into("i", data, 564, group)
    struct.pack_into("i", data, 612, flag)
    return bytes(data)


class HeavyLockKernelCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = Path(kit_settings.__file__).resolve().parents[1] / "scripts"
        cls.api = runpy.run_path(str(scripts / "heavy-lock.py"))
        cls.g = cls.api["main"].__globals__

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGPIPE):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, signal.pthread_sigmask(signal.SIG_BLOCK, []))
        self.addCleanup(self.api["FIRST_STOP"].clear)
        self.children = []
        self.addCleanup(self.reap)

    def reap(self):
        for child in self.children:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
            child.wait()

    @staticmethod
    def foreground():
        """A child as a foreground run starts it: default SIGINT and no inherited signal mask."""
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_SETMASK, [])

    def spawn(self, script="sleep 60", *extra):
        child = subprocess.Popen(["/bin/sh", "-c", script, *extra], start_new_session=True,
                                 preexec_fn=self.foreground)
        self.children.append(child)
        return child


class HeavyLockProcessTableTests(HeavyLockKernelCase):
    def test_a_kernel_snapshot_is_complete_sized_again_on_enomem_and_free_of_zombies(self):
        running, snapshot_records, snapshot = (self.api[n] for n in ("running", "snapshot_records", "snapshot"))
        table = record(10) + record(11, state=5) + record(12, start=(3, 4))
        self.assertEqual(running(table), [(10, (7, 9)), (12, (3, 4))])
        self.assertEqual(running(b""), [])
        key = self.api["KERN_PROC_ALL"]
        calls = []

        def sysctl(mib, size):
            calls.append(size)
            if size is None:
                return len(table)
            if len([c for c in calls if c is not None]) == 1:
                raise OSError(errno.ENOMEM, "Cannot allocate memory")
            return table
        self.assertEqual(snapshot_records(sysctl), table)
        self.assertEqual(calls, [None, 2430, None, 2430])
        self.assertEqual(snapshot(sysctl), [(10, (7, 9)), (12, (3, 4))])
        with self.assertRaisesRegex(ValueError, "partial record"):
            snapshot_records(lambda mib, size: 5 if size is None else b"x" * 5)
        with self.assertRaises(PermissionError):
            snapshot_records(Mock(side_effect=[8, PermissionError(1, "no")]))
        enomem = Mock(side_effect=lambda mib, size: 8 if size is None else (_ for _ in ()).throw(OSError(errno.ENOMEM, "x")))
        with self.assertRaises(OSError) as caught:
            snapshot_records(enomem)
        self.assertEqual(caught.exception.errno, errno.ENOMEM)
        self.assertEqual(enomem.call_count, 2 * self.api["SNAPSHOT_TRIES"])

    @unittest.skipUnless(sys.platform == "darwin", "the kernel process table is macOS's")
    def test_the_real_process_table_lists_this_process_with_its_session_and_start_time(self):
        found = dict(self.api["snapshot"]())
        self.assertIn(os.getpid(), found)
        session, started = self.api["inspect_process"](os.getpid())
        self.assertEqual((session, started), (os.getsid(0), found[os.getpid()]))
        with patch.dict(self.g, libc=lambda: Mock(sysctl=Mock(return_value=-1))), self.assertRaises(OSError):
            self.api["kernel_sysctl"]((1, 14, 1, -1), 8)
        with self.assertRaises(ProcessLookupError):
            self.api["inspect_process"](2 ** 22 - 11)

    def test_a_foreign_process_is_placed_by_its_leader_or_group_and_a_partial_record_means_it_ended(self):
        inspect = self.api["inspect_process"]
        me, other = os.getuid(), os.getuid() + 1
        denied = Mock(side_effect=PermissionError(1, "no"))
        rows = lambda *records: (lambda _: b"".join(records))
        with patch.dict(inspect.__globals__, kernel_sysctl=lambda mib, size: record(5)[:100]), patch("os.getsid", return_value=3):
            with self.assertRaises(ProcessLookupError):
                inspect(5)
        with patch.dict(inspect.__globals__, kernel_sysctl=lambda mib, size: record(5, start=(2, 3))), patch("os.getsid", return_value=3):
            self.assertEqual(inspect(5), (3, (2, 3)))
        cases = {
            "own uid": (record(5, uids=(me, me, me)), None, PermissionError),
            "absent": (record(6), None, PermissionError),
            "leader": (record(5, uids=(other,) * 3, flag=2), None, (5, (7, 9))),
            "group without a leader session": (record(5, uids=(other,) * 3, group=0), None, PermissionError),
            "group is itself": (record(5, uids=(other,) * 3, group=5), None, PermissionError),
        }
        for label, (table, session, expected) in cases.items():
            with self.subTest(label), patch.dict(inspect.__globals__, kernel_sysctl=denied, snapshot_records=rows(table)), \
                    patch("os.getsid", side_effect=PermissionError(1, "no")):
                if expected is PermissionError:
                    with self.assertRaises(PermissionError):
                        inspect(5)
                else:
                    self.assertEqual(inspect(5), expected)
        member = record(5, uids=(other,) * 3, group=40)
        with patch.dict(inspect.__globals__, kernel_sysctl=denied, snapshot_records=rows(member)):
            with patch("os.getsid", side_effect=[PermissionError(1, "no"), 77]), patch("os.getpgid", return_value=40):
                self.assertEqual(inspect(5), (77, (7, 9)))
            with patch("os.getsid", side_effect=[PermissionError(1, "no"), 77]), patch("os.getpgid", return_value=41), \
                    self.assertRaises(PermissionError):
                inspect(5)
            with patch("os.getsid", side_effect=[PermissionError(1, "no"), ProcessLookupError()]), \
                    self.assertRaisesRegex(PermissionError, "cannot establish member's session"):
                inspect(5)

    def test_a_session_is_empty_only_on_clean_scans_of_a_stable_table(self):
        scan, empty, alive = self.api["scan_session"], self.api["session_empty"], self.api["session_alive"]
        inspect = {1: (50, (1, 1)), 2: (60, (2, 2))}.__getitem__
        self.assertTrue(scan(50, [(2, (2, 2))], inspect))
        self.assertFalse(scan(50, [(1, (1, 1))], inspect))  # a member of the session
        self.assertFalse(scan(50, [(2, (9, 9))], inspect))  # its pid was reused
        for error in (OSError, ValueError):
            self.assertFalse(scan(50, [(1, (1, 1))], Mock(side_effect=error)))
        snaps = [[(2, (2, 2))], [(2, (2, 2))]]
        self.assertTrue(empty(50, lambda: snaps.pop(0), inspect))
        ended = {4}
        gone = lambda found: (_ for _ in ()).throw(ProcessLookupError()) if found in ended else inspect(found)
        snaps = [[(2, (2, 2)), (4, (4, 4))], [(2, (2, 2)), (4, (4, 4))]]
        self.assertTrue(empty(50, lambda: snaps.pop(0), gone))  # one that ended before inspection counts as inspected
        snaps = [[(1, (1, 1))]]
        self.assertFalse(empty(50, lambda: snaps[0], inspect))
        fresh = iter(range(100, 200))
        self.assertFalse(empty(50, lambda: [(next(fresh), (1, 1))], lambda found: (60, (1, 1))))  # never stabilizes
        grown = [[(2, (2, 2))], [(2, (2, 2)), (3, (3, 3))], [(2, (2, 2)), (3, (3, 3))]]
        self.assertFalse(empty(50, lambda: grown.pop(0), lambda found: (50, (3, 3)) if found == 3 else inspect(found)))
        with patch.dict(alive.__globals__, session_empty=lambda *a: True), patch("os.kill", side_effect=ProcessLookupError):
            self.assertFalse(alive(77))
        with patch.dict(alive.__globals__, session_empty=lambda *a: False), patch("os.kill", side_effect=ProcessLookupError):
            self.assertTrue(alive(77))
        with patch.dict(alive.__globals__, session_empty=Mock(side_effect=OSError)), patch("os.kill", side_effect=ProcessLookupError):
            self.assertTrue(alive(77))
        with patch.dict(alive.__globals__, session_empty=Mock(side_effect=ValueError)), patch("os.kill", side_effect=ProcessLookupError):
            self.assertTrue(alive(77))
        with patch("os.kill", side_effect=PermissionError(1, "zombie group")):
            self.assertTrue(alive(77))
        with patch("os.kill", return_value=None):
            self.assertTrue(alive(77))
        child = self.spawn()
        self.assertTrue(alive(child.pid))

    def test_ended_checks_repeat_and_the_keeper_watches_until_the_session_has_gone(self):
        ended, watch, hand_off = self.api["session_ended"], self.api["watch"], self.api["hand_off"]
        states = iter([True, True, False])
        with patch.dict(ended.__globals__, session_alive=lambda pid: next(states), KEEP_POLL=0, SNAPSHOT_TRIES=5):
            self.assertTrue(ended(3))
        with patch.dict(ended.__globals__, session_alive=lambda pid: True, KEEP_POLL=0, SNAPSHOT_TRIES=3):
            self.assertFalse(ended(3))
        read, write = os.pipe()
        os.write(write, b"no pid yet")
        os.close(write)
        self.assertIsNone(watch(read, 0))  # no command exists: it returns at once
        os.close(read)
        for payload, alive_states, expected_checks in ((b"C7\nD", [], 0), (b"C7\n", [True, True, False], 3)):
            read, write = os.pipe()
            os.write(write, payload)
            os.close(write)
            seen = []
            states = iter(alive_states)
            with patch.dict(watch.__globals__, session_ended=lambda pid: True, session_alive=lambda pid: seen.append(pid) or next(states)):
                watch(read, 0)
            os.close(read)
            self.assertEqual(len(seen), expected_checks)
        read, write = os.pipe()
        os.write(write, b"C9\nD")
        os.close(write)
        calls = []
        with patch.dict(watch.__globals__, session_ended=lambda pid: False, session_alive=lambda pid: not calls.append(pid) and len(calls) < 2):
            watch(read, 0)
        os.close(read)
        self.assertEqual(calls, [9, 9])
        keeper = subprocess.Popen(["/usr/bin/true"])
        kept = []
        reader, writer = os.pipe()
        with patch.dict(hand_off.__globals__, session_ended=lambda pid: False):
            hand_off(keeper.pid, writer, 5, kept)
        self.assertEqual((kept, os.read(reader, 5)), ([True], b"D"))
        os.close(reader)
        reader, writer = os.pipe()
        os.close(reader)
        with patch.dict(hand_off.__globals__, session_ended=lambda pid: True):
            hand_off(keeper.pid, writer, 5, kept)  # the keeper's pipe is gone: no error, and the reaped keeper is waited for
        self.assertEqual(kept, [True])

    def test_descriptors_are_closed_or_nulled_for_a_keeper_that_holds_nothing_else(self):
        close_others, quiet = self.api["close_others"], self.api["quiet_descriptors"]
        pid = os.fork()
        if pid == 0:
            try:
                keep = os.open(os.devnull, os.O_RDONLY)
                dropped = os.open(os.devnull, os.O_RDONLY)
                close_others({keep})
                os.fstat(keep)
                try:
                    os.fstat(dropped)
                    os._exit(1)
                except OSError:
                    pass
                quiet()
                os.write(1, b"swallowed")
                os._exit(0)
            except BaseException:
                os._exit(3)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 0)


class HeavyLockCommandRunTests(HeavyLockKernelCase):
    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def run_command(self, script, keep=(), broker=False, kept=None, **extra):
        return self.api["run"](["/bin/sh", "-c", script], dict(os.environ), keep=keep, broker=broker, kept=kept)

    def test_run_gives_the_exit_status_and_the_keeper_holds_a_slot_for_a_survivor(self):
        self.assertEqual(self.run_command("exit 3"), 3)
        self.assertEqual(self.run_command("kill -9 $$"), 137)
        self.assertEqual(self.run_command("exit 0", broker=True), 0)
        with self.assertRaises(OSError):
            self.api["run"](["/nonexistent"], dict(os.environ))
        slot = open(self.tmp / "slot", "a+")
        self.addCleanup(slot.close)
        kept = []
        self.assertEqual(self.run_command("exit 0", keep=(slot.fileno(),), kept=kept), 0)
        self.assertEqual(kept, [])
        if sys.platform != "darwin":
            return
        pidfile = self.tmp / "survivor"
        with patch.dict(self.g, SNAPSHOT_TRIES=2, KEEP_POLL=0.05):
            self.assertEqual(self.run_command("sleep 30 & echo $! > %s; exit 0" % pidfile, keep=(slot.fileno(),), kept=kept), 0)
        survivor = int(pidfile.read_text())
        self.addCleanup(lambda: os.kill(survivor, signal.SIGKILL) if self.alive(survivor) else None)
        self.assertEqual(kept, [True])
        self.assertTrue(self.alive(survivor))
        os.kill(survivor, signal.SIGKILL)
        self.assertEqual(self.run_command("exit 0", keep=(slot.fileno(),), kept=[]), 0)
        with patch.object(self.api["subprocess"], "Popen", side_effect=OSError(2, "gone")), self.assertRaises(OSError):
            self.api["run"](["x"], dict(os.environ), keep=(slot.fileno(),))

    @unittest.skipUnless(sys.platform == "darwin", "macOS slot keeper")
    def test_a_keeper_that_ends_before_it_is_ready_means_no_command_starts(self):
        stale = Mock(side_effect=OSError(errno.ECHILD, "x"))
        with patch.dict(self.g, keep_slots=stale), self.assertRaises(OSError):
            self.api["run"](["/bin/true"], dict(os.environ), keep=(3,))
        with patch.dict(self.g, quiet_descriptors=Mock(side_effect=RuntimeError)), \
                self.assertRaisesRegex(OSError, "ended before it was ready"):
            self.api["keep_slots"]((3,))


if __name__ == "__main__":
    unittest.main()
