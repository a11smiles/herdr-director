"""Owned-group cleanup: Darwin's zombie-only EPERM is distinct from an unknown signal denial."""
import ctypes
import importlib.util
import itertools
import os
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

here = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("matrix_tests", os.path.join(here, "run_qa_matrix.py"))
matrix_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix_tests)
spec = importlib.util.spec_from_file_location("heavy_lock", os.path.join(here, "..", "heavy-lock.py"))
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)


class EndedGroupTests(unittest.TestCase):
    def inspection(self, views, records, size=16, count=None, error=0):
        views = iter(views)

        def listing(kind, group, data, capacity):
            if data is None:
                return size
            if count is not None:
                ctypes.set_errno(error)
                return count
            pids = next(views, [])
            for index, pid in enumerate(pids):
                data[index] = pid
            return len(pids) * ctypes.sizeof(ctypes.c_int)

        library = Mock(proc_listpids=Mock(side_effect=listing))
        with patch.object(ctypes, "CDLL", return_value=library), \
                patch.object(lock, "native_process", side_effect=itertools.chain(
                    records, itertools.repeat(ProcessLookupError()))), patch.object(lock.sys, "platform", "darwin"):
            return lock.ended_group(12345)

    def test_only_a_complete_ended_group_is_accepted(self):
        for views, records, expected in (
                ([[11, 12], [11, 12]], [ProcessLookupError(), ProcessLookupError()], True),
                ([[11, 12], [11, 12]], [ProcessLookupError(), ()], False),
                ([[11], [11]], [PermissionError()], False),
                ([[11], [11, 12]], [ProcessLookupError()], False),
                ([[], []], [], True)):
            with self.subTest(views=views, records=records):
                self.assertEqual(expected, self.inspection(views, records))

    def test_incomplete_native_lists_are_not_proof(self):
        for size, count, error in ((0, None, 0), (-1, None, 0), (16, -1, 0), (16, 20, 0), (16, 0, 1)):
            with self.subTest(size=size, count=count, error=error):
                self.assertFalse(self.inspection([], [], size=size, count=count, error=error))

    def test_other_platforms_do_not_infer_ended_groups(self):
        with patch.object(lock.sys, "platform", "linux"), patch.object(
                ctypes, "CDLL", side_effect=AssertionError("non-Darwin must not inspect Darwin groups")) as library:
            self.assertFalse(lock.ended_group(12345))
        library.assert_not_called()

    def test_stop_reaps_a_real_ended_group(self):
        child = matrix_tests.ended_process()
        self.addCleanup(child.wait)
        with patch.object(lock, "ignore_stopping"):
            try:
                lock.stop(child)
            except PermissionError as error:
                self.fail("known-ended group must be reaped without a permission failure: %s" % error)
        self.assertEqual(0, child.returncode)

    def test_a_live_group_permission_failure_is_reported(self):
        child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(10)"],
                                 start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        denial = PermissionError(1, "signal denied")
        with patch.object(lock, "ignore_stopping"), patch.object(lock.os, "killpg", side_effect=denial), \
                patch.object(child, "wait", side_effect=AssertionError("a denied live group must not be waited on")):
            with self.assertRaises(PermissionError) as raised:
                lock.stop(child)
        self.assertIs(denial, raised.exception)

    def test_failed_inspection_preserves_the_signal_denial(self):
        child = matrix_tests.ended_process()
        self.addCleanup(child.wait)
        denial = PermissionError(1, "signal denied")
        with patch.object(lock, "ignore_stopping"), patch.object(lock.os, "killpg", side_effect=denial), \
                patch.object(ctypes, "CDLL", side_effect=OSError("inspection denied")):
            with self.assertRaises(PermissionError) as raised:
                lock.stop(child)
        self.assertIs(denial, raised.exception)


if __name__ == "__main__":
    unittest.main(verbosity=2)
