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


def pipe_with(data):
    read, write = os.pipe()
    os.write(write, data)
    os.close(write)
    return os.fdopen(read, "rb", buffering=0)


class HeavyLockKeeperReportTests(HeavyLockKernelCase):
    @staticmethod
    def close(descriptor):
        try:
            os.close(descriptor)
        except OSError:
            pass

    def command(self, data, keeper=None):
        status = pipe_with(data)
        self.addCleanup(status.close)
        return self.api["KeptCommand"](keeper or Mock(wait=Mock(return_value=9)), None, status)

    def test_the_keepers_reports_are_read_a_line_at_a_time_and_a_start_failure_is_an_oserror(self):
        proc = self.command(b"C42\nR\nS17\nG\nK\n")
        self.assertEqual(proc.line(), b"C42")
        self.assertEqual((proc.line(), proc.line()), (b"R", b"S17"))
        self.assertEqual(proc.returncode, 17)
        self.assertEqual((proc.line(), proc.line(), proc.line()), (b"G", b"K", b""))
        proc = self.command(b"C42\nR\n")
        proc.launched()
        self.assertEqual(proc.pid, 42)
        for data, errno_value in ((b"C5\nE13\n", 13), (b"E2\n", 2), (b"C5\n", errno.ECHILD), (b"R\n", errno.ECHILD), (b"", errno.ECHILD)):
            with self.subTest(data=data), self.assertRaises(OSError) as caught:
                self.command(data).launched()
            self.assertEqual(caught.exception.errno, errno_value)
        read, write = os.pipe()
        self.addCleanup(self.close, write)
        quiet = self.api["KeptCommand"](Mock(), 5, os.fdopen(read, "rb", buffering=0))
        self.addCleanup(quiet.status.close)
        with self.assertRaises(subprocess.TimeoutExpired):
            quiet.line(0.01)
        os.write(write, b"S")
        with self.assertRaises(subprocess.TimeoutExpired):
            quiet.line(0.01)  # a part of a line is not a line
        os.write(write, b"3\n")
        self.assertEqual(quiet.line(1), b"S3")

    def test_the_exit_status_and_whether_descendants_outlived_the_command_come_from_the_reports(self):
        self.assertEqual(self.command(b"S17\n").wait(), 17)
        proc = self.command(b"")
        self.assertEqual(proc.wait(), 9)  # the keeper ended first: its own status
        self.assertEqual(proc.wait(), 9)
        table = [(b"S0\nK\n", False, True), (b"S0\n", False, False), (b"S0\nG\nK\n", False, True), (b"S0\nG\n", False, False),
                 (b"S0\nK\nG\nK\n", True, True), (b"S0\nK\nG\n", True, False), (b"S0\nK\n", True, False), (b"S0\nX\nG\nK\n", True, True)]
        for data, stopped, expected in table:
            with self.subTest(data=data, stopped=stopped):
                self.assertEqual(self.command(data).outlived(stopped), expected)
        # hold the Popen: a dropped one is collected into subprocess's reaper list, and any later Popen can reap this child first
        child = subprocess.Popen(["/bin/sh", "-c", "exit 4"])
        keeper = self.api["ForkedKeeper"](child.pid)
        self.assertEqual((keeper.wait(), keeper.wait()), (4, 4))
        child.returncode = 4  # the keeper reaped it

    def test_the_keeper_reports_the_command_status_then_group_gone_then_children_left(self):
        report_for, group_gone, remain = (self.api[n] for n in ("status_report", "group_gone", "children_remain"))
        read, write = os.pipe()
        self.addCleanup(self.close, read)
        self.addCleanup(self.close, write)

        def reports(events, gone, remaining):
            outputs = []
            with patch.dict(report_for.__globals__, group_gone=lambda group: gone.pop(0), children_remain=lambda: remaining.pop(0)), \
                    patch.object(os, "waitid", create=True):
                report = report_for(write, 7)
                for pid, status in events:
                    report(pid, status)
                    os.set_blocking(read, False)
                    try:
                        outputs.append(os.read(read, 100))
                    except BlockingIOError:
                        outputs.append(b"")
            return outputs
        self.assertEqual(reports([(7, 3 << 8)], [False], [True]), [b"S3\nK\n"])
        self.assertEqual(reports([(7, 0)], [True], [False]), [b"S0\nG\n"])
        self.assertEqual(reports([(8, 0), (7, 256), (9, 0), (0, 0)], [False, True], [True, True]),
                         [b"", b"S1\nK\n", b"G\nK\n", b""])
        self.assertEqual(reports([(7, 0), (0, 0)], [True, True], [False, True]), [b"S0\nG\n", b""])
        os.close(read)
        broken = report_for(write, 7)
        with patch.dict(report_for.__globals__, group_gone=lambda g: True), patch.object(os, "waitid", create=True):
            broken(7, 0)  # the reader is gone: a failed write is dropped
        read, write = os.pipe()
        self.addCleanup(self.close, read)
        self.addCleanup(self.close, write)
        self.assertTrue(group_gone(2 ** 22 - 9))
        child = self.spawn()
        self.assertFalse(group_gone(child.pid))
        with patch("os.killpg", side_effect=PermissionError):
            self.assertFalse(group_gone(5))
        with patch("os.killpg", side_effect=ProcessLookupError):
            self.assertTrue(group_gone(5))
        with patch.object(os, "waitid", create=True, side_effect=ChildProcessError):
            self.assertFalse(remain())
        with patch.object(os, "waitid", create=True, return_value=None), patch.object(os, "P_ALL", 0, create=True), \
                patch.object(os, "WEXITED", 4, create=True), patch.object(os, "WNOHANG", 1, create=True), \
                patch.object(os, "WNOWAIT", 2, create=True):
            self.assertTrue(remain())
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGPIPE):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.api["keeper_signals"]()
        self.assertTrue(all(signal.getsignal(n) == signal.SIG_IGN for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGPIPE)))

    def test_the_reaping_loop_polls_until_the_command_group_is_gone_and_ends_on_echild(self):
        loop = self.api["reap_until_empty"]
        waits = [(0, 0), (7, 0), (0, 0), (0, 0), ChildProcessError()]
        calls, slept = [], []

        def waitpid(pid, flags):
            calls.append(flags)
            item = waits.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        report = Mock()
        gone = iter([False, False, True])
        with patch.dict(loop.__globals__, group_gone=lambda group: next(gone), KEEP_POLL=0.0):
            loop(waitpid, report, 7)
        self.assertEqual([call.args for call in report.call_args_list], [(7, 0), (0, 0)])
        self.assertEqual(calls, [0, 0, os.WNOHANG, os.WNOHANG, 0])
        report = Mock()
        with patch.dict(loop.__globals__, KEEP_POLL=0.0):
            loop(Mock(side_effect=[(5, 0), ChildProcessError()]), report)
        report.assert_called_once_with(5, 0)


class HeavyLockKeeperLaunchTests(HeavyLockKernelCase):
    close = staticmethod(HeavyLockKeeperReportTests.close)

    def fake_keeper(self, lines, code=0):
        def keep_session(args, environ=None, mask=None):
            os.write(int(args[0]), lines)
            return code
        return keep_session

    def test_run_kept_forks_the_keeper_and_returns_the_reported_status_and_whether_descendants_remain(self):
        run_kept = self.api["run_kept"]
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        for lines, expected, kept_expected in ((b"C%d\nR\nS3\nG\nK\n", 3, [True]), (b"C%d\nR\nS9\n", 9, []), (b"C%d\nR\nS-9\n", 128 + 9, [])):
            kept = []
            keep = self.fake_keeper(lines % os.getpid() if b"%d" in lines else lines)
            with self.subTest(lines=lines), patch.dict(self.g, keep_session=keep):
                self.assertEqual(run_kept(["x"], {}, (3, 4), mask, kept), expected)
                self.assertEqual(kept, kept_expected)
        with patch.dict(self.g, keep_session=self.fake_keeper(b"E13\n", 127)), self.assertRaises(OSError) as caught:
            run_kept(["x"], {}, (), mask, [])
        self.assertEqual(caught.exception.errno, 13)
        with patch("os.fork", side_effect=OSError(11, "no")), self.assertRaises(OSError):
            run_kept(["x"], {}, (), mask, None)
        stops = []
        interrupted = Mock(side_effect=[KeyboardInterrupt, 3])
        with patch.dict(self.g, keep_session=self.fake_keeper(b"C5\nR\nS3\nG\n"), stop=lambda p: stops.append(p.pid)), \
                patch.object(self.api["KeptCommand"], "wait", interrupted), self.assertRaises(KeyboardInterrupt):
            run_kept(["x"], {}, (), mask, None)
        self.assertEqual(stops, [5])

    def test_keep_session_becomes_the_subreaper_and_reports_start_or_the_reason_it_could_not(self):
        keep_session = self.api["keep_session"]
        read, write = os.pipe()
        self.addCleanup(self.close, read)
        noisy = patch.dict(self.g, quiet_descriptors=lambda: None, keeper_signals=lambda: None, libc=lambda: Mock(prctl=Mock(return_value=1)))
        with noisy, patch("os.setsid"):
            self.assertEqual(keep_session([str(write), "", "--", "x"]), 127)
        self.assertEqual(os.read(read, 100), b"E%d\n" % errno.EPERM)
        reaped = []
        ok = dict(quiet_descriptors=lambda: None, keeper_signals=lambda: None, libc=lambda: Mock(prctl=Mock(return_value=0)),
                  launch_kept=lambda command, environ, keep, status: (321, os.open(os.devnull, os.O_RDONLY)),
                  reap_until_empty=lambda waitpid, report, child: reaped.append(child))
        with patch.dict(self.g, ok), patch("os.setsid"):
            self.assertEqual(keep_session([str(write), "3,4", "--", "x", "y"], {"E": "1"}, signal.pthread_sigmask(signal.SIG_BLOCK, [])), 0)
        self.assertEqual((os.read(read, 100), reaped), (b"R\n", [321]))
        failing = dict(ok, launch_kept=Mock(side_effect=OSError(errno.ENOENT, "no")))
        with patch.dict(self.g, failing), patch("os.setsid"):
            self.assertEqual(keep_session([str(write), "", "--", "x"]), 127)
        self.assertEqual(os.read(read, 100), b"E2\n")
        failing = dict(ok, launch_kept=Mock(side_effect=OSError()))
        with patch.dict(self.g, failing), patch("os.setsid"):
            keep_session([str(write), "", "--", "x"])
        self.assertEqual(os.read(read, 100), b"E%d\n" % errno.ENOEXEC)
        os.close(read)
        read, write2 = os.pipe()
        os.close(read)
        with patch.dict(self.g, ok), patch("os.setsid"):
            self.assertEqual(keep_session([str(write2), "", "--", "x"]), 0)  # heavy-lock is gone: the report is dropped
        os.close(write2)

    def test_launch_kept_needs_pidfd_support_and_a_forkable_process(self):
        launch = self.api["launch_kept"]
        status_read, status = os.pipe()
        self.addCleanup(self.close, status_read)
        self.addCleanup(self.close, status)
        with patch("os.fork", side_effect=OSError(11, "no")), self.assertRaises(OSError):
            launch(["x"], None, (), status)
        if hasattr(os, "pidfd_open"):
            self.skipTest("this platform has pidfd: the missing-support refusal is for the others")
        with self.assertRaisesRegex(OSError, "pidfd support is required") as caught:
            launch(["/bin/true"], None, (), status)
        self.assertEqual(caught.exception.errno, errno.ENOTSUP)

    @unittest.skipUnless(sys.platform == "darwin", "no /proc: the child's exec preparation fails on macOS only")
    def test_launch_kept_reports_the_errno_of_a_child_that_cannot_prepare_its_exec(self):
        status_read, status = os.pipe()
        self.addCleanup(self.close, status_read)
        self.addCleanup(self.close, status)
        handle = os.dup(0)
        with patch.object(os, "pidfd_open", lambda pid: handle, create=True), self.assertRaises(OSError) as caught:
            self.api["launch_kept"](["/bin/true"], {"A": "1"}, (status,), status)
        self.assertEqual(caught.exception.errno, errno.ENOENT)
        self.assertEqual(os.read(status_read, 100).startswith(b"C"), True)


if __name__ == "__main__":
    unittest.main()
