"""Deterministic timing contracts for qa-matrix; fake tools and a patched UTC clock.

Usage: python3 -I -B .process/scripts/tests/run_qa_matrix_timing.py
"""
import contextlib
import datetime
import importlib.util
import io
import os
import unittest
import unittest.mock as mock


HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("matrix_tests", os.path.join(HERE, "run_qa_matrix.py"))
matrix_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix_tests)
KitCase = matrix_tests.KitCase
row = matrix_tests.row
HEADER = "| Row | Start | End | Minutes waited | Minutes run | Result |"


class TimingCase(KitCase):
    """Existing matrix fake tools with deterministic UTC timing."""
# G5: L28 -> L29-L36
    @contextlib.contextmanager
    def refusing_wrapper(self, code, output, reason):
        """Model a wrapper that writes its refusal file and diagnostics and exits before running the workload."""
        records = {"LOCK_EXIT": str(code), "LOCK_OUTPUT": output, "LOCK_MARKER": reason}
        for name, text in records.items():
            self.fake_file(name, text)
        try:
            yield
        finally:
            for name in records:
                os.remove(os.path.join(self.fake, name))

    def timed_run(self, minutes):
        module = matrix_tests.load_module(self.script)
        origin = datetime.datetime(2026, 11, 16, 23, 58, tzinfo=datetime.timezone.utc)
        instants = [origin + datetime.timedelta(minutes=value) for value in minutes]
        output = io.StringIO()
        with mock.patch.dict(os.environ, self.env(), clear=True), \
                mock.patch.object(module, "current_time", side_effect=instants, create=True), \
                contextlib.redirect_stdout(output):
            code = module.run("12", os.environ)
        with open(os.path.join(self.evidence, "evidence.md")) as evidence:
            saved = evidence.read()
        return code, output.getvalue(), saved

    def assert_timing(self, output, saved, rows):
        table = "\n".join([HEADER, "| --- | --- | --- | --- | --- | --- |"] + rows)
        self.assertIn(table, output)
        self.assertIn(table, saved)


class TimingTests(TimingCase):
    """Row timing survives every existing result and is shared by both evidence surfaces."""

    def test_wait_is_removed_from_run_and_round_wall_includes_nonrow_overhead(self):
        self.matrix([row("wait", "0", "heavy-lock: waited 120.0 s for a slot (waiting time, not working time)\nOK",
                         heavy=True), row("plain", "0", "OK")])
        code, output, saved = self.timed_run([0, 1, 6, 6, 8, 10])
        self.assertEqual(0, code)
        self.assert_timing(output, saved, [
            "| wait | 2026-11-16T23:59:00+00:00 | 2026-11-17T00:04:00+00:00 | 2.000 | 3.000 | PASS |",
            "| plain | 2026-11-17T00:04:00+00:00 | 2026-11-17T00:06:00+00:00 | 0.000 | 2.000 | PASS |",
            "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:08:00+00:00 | 2.000 | 5.000 | Wall: 10.000 minutes |",
        ])

    def test_nonpassing_and_exempt_rows_keep_the_available_attempt_times(self):
        cases = [
            (row("case", "1", "bad"), None, "FAIL"),
            (row("case", "0", cwd="missing"), None, "BLOCKED: folder missing isn't at the head"),
            ({"id": "case", "command": ["absent-command"]}, None,
             "BLOCKED: can't start absent-command: No such file or directory"),
            (row("case", "2", "heavy-lock: invalid settings", heavy=True), None,
             "BLOCKED: heavy-lock: invalid settings"),
            ({"id": "case", "command": ["gh", "pr", "checks", "<pr number>"]}, None, "PENDING: CodeQL"),
            (row("case", "1", "bad"), "| case | ruling | tomorrow | approved |",
             "FAIL; EXEMPT: ruling, until tomorrow (approved)"),
        ]
        for entry, exemption, result in cases:
            with self.subTest(result=result):
                self.fresh_run()
                self.matrix([entry])
                self.fake_file("GH_CHECKS", "CodeQL\tpending\n")
                self.fake_file("GH_CHECKS_EXIT", "8")
                if exemption:
                    self.exemptions([exemption])
                refused = "heavy-lock: invalid settings"
                with self.refusing_wrapper(2, refused + "\n", refused) if entry.get("heavy") else contextlib.nullcontext():
                    code, output, saved = self.timed_run([0, 1, 3, 4])
                self.assertEqual(1, code)
                self.assert_timing(output, saved, [
                    "| case | 2026-11-16T23:59:00+00:00 | 2026-11-17T00:01:00+00:00 | 0.000 | 2.000 | %s |" % result,
                    "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:02:00+00:00 | 0.000 | 2.000 | Wall: 4.000 minutes |",
                ])

    def test_only_exact_heavy_wrapper_wait_records_contribute(self):
        exact = "heavy-lock: waited 30.0 s for a slot (waiting time, not working time)"
        cases = [
            (True, exact + "\r\n" + exact, "unknown", "unknown"),
            (True, "heavy-lock: waited 0.6 s for a slot (waiting time, not working time)", "0.010", "1.990"),
            (False, exact, "0.500", "1.500"),
            (True, "prefix " + exact, "0.000", "2.000"),
            (True, " " + exact, "0.000", "2.000"),
            (True, exact + " suffix", "0.000", "2.000"),
            (True, exact + " ", "0.000", "2.000"),
            (True, "heavy-lock: waited 30.00 s for a slot (waiting time, not working time)", "0.000", "2.000"),
            (True, "heavy-lock: waited -30.0 s for a slot (waiting time, not working time)", "0.000", "2.000"),
            (True, "heavy-lock: waited 30x0 s for a slot (waiting time, not working time)", "0.000", "2.000"),
            (True, "tool waited 30.0 s", "0.000", "2.000"),
        ]
        for heavy, text, waited, running in cases:
            with self.subTest(heavy=heavy, text=text):
                self.fresh_run()
                self.matrix([row("case", "0", text + "\nOK", heavy=heavy)])
                code, output, saved = self.timed_run([0, 1, 3, 4])
                self.assertEqual(0, code)
                self.assert_timing(output, saved, [
                    "| case | 2026-11-16T23:59:00+00:00 | 2026-11-17T00:01:00+00:00 | %s | %s | PASS |" % (waited, running),
                    "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:02:00+00:00 | %s | %s | Wall: 4.000 minutes |" % (waited, running),
                ])


class AdmissionTimingTests(TimingCase):
    """Admission failures use the wrapper's terminal wait evidence."""

    def test_admission_timeout_keeps_unmeasured_wait_and_run_unknown(self):
        for ending in ["", "\r\n\r\n"]:
            with self.subTest(ending=repr(ending)):
                self.fresh_run()
                self.matrix([row("timeout", "0", heavy=True)])
                reason = "heavy-lock: refused after waiting 60 s: all slots busy"
                with self.refusing_wrapper(3, "heavy-lock: waiting up to 60 s: busy\n" + reason + ending, reason):
                    code, output, saved = self.timed_run([0, 1, 2, 3])
                self.assertEqual(1, code)
                self.assert_timing(output, saved, [
                    "| timeout | 2026-11-16T23:59:00+00:00 | 2026-11-17T00:00:00+00:00 | unknown | unknown | BLOCKED: heavy-lock: refused after waiting 60 s: all slots busy |",
                    "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:01:00+00:00 | unknown | unknown | Wall: 3.000 minutes |",
                ])

    def test_only_exact_timeout_records_indicate_unavailable_wait(self):
        record = "heavy-lock: refused after waiting 60 s: all slots busy"
        for code, text, waited, running in [(0, record, "unknown", "unknown"), (2, record, "unknown", "unknown"),
                           (3, record + "\nother refusal", "unknown", "unknown"),
                           (3, "prefix " + record, "0.000", "1.000"), (3, " " + record, "0.000", "1.000"),
                           (3, "heavy-lock: refused after waiting -60 s: all slots busy", "0.000", "1.000"),
                           (3, "heavy-lock: refused after waiting 60.0 s: all slots busy", "0.000", "1.000")]:
            with self.subTest(code=code, text=text):
                self.fresh_run()
                self.matrix([row("case", str(code), text, heavy=True)])
                _, output, saved = self.timed_run([0, 1, 2, 3])
                for found in (output, saved):
                    self.assertIn("| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:01:00+00:00 | %s | %s | Wall: 3.000 minutes |" % (waited, running), found)

    def test_silent_exit_three_has_no_recorded_wait(self):
        self.matrix([row("quiet", "3", heavy=True)])
        code, output, saved = self.timed_run([0, 1, 2, 3])
        self.assertEqual(1, code)
        self.assert_timing(output, saved, [
            "| quiet | 2026-11-16T23:59:00+00:00 | 2026-11-17T00:00:00+00:00 | 0.000 | 1.000 | FAIL |",
            "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:01:00+00:00 | 0.000 | 1.000 | Wall: 3.000 minutes |",
        ])


class TimingIntegrityTests(TimingCase):
    """Automatic totals preserve precision and identify unusable measurements."""

    def test_totals_sum_unrounded_row_durations(self):
        self.matrix([row("first", "0", "OK"), row("second", "0", "OK")])
        code, output, saved = self.timed_run([0, 0, 0.0004, 0.0004, 0.0008, 0.001])
        self.assertEqual(0, code)
        self.assert_timing(output, saved, [
            "| first | 2026-11-16T23:58:00+00:00 | 2026-11-16T23:58:00.024000+00:00 | 0.000 | 0.000 | PASS |",
            "| second | 2026-11-16T23:58:00.024000+00:00 | 2026-11-16T23:58:00.048000+00:00 | 0.000 | 0.000 | PASS |",
            "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-16T23:58:00.060000+00:00 | 0.000 | 0.001 | Wall: 0.001 minutes |",
        ])

    def test_wait_exceeding_measured_wall_is_unknown_not_negative_or_clamped(self):
        self.matrix([row("invalid", "0", "heavy-lock: waited 180.0 s for a slot (waiting time, not working time)", heavy=True)])
        code, output, saved = self.timed_run([0, 1, 2, 3])
        self.assertEqual(0, code)
        self.assert_timing(output, saved, [
            "| invalid | 2026-11-16T23:59:00+00:00 | 2026-11-17T00:00:00+00:00 | unknown | unknown | PASS |",
            "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:01:00+00:00 | unknown | unknown | Wall: 3.000 minutes |",
        ])
        for text in (output, saved):
            self.assertIn("Timing unavailable for invalid: wrapper wait exceeds measured row wall.", text)

    def test_external_wait_guidance_excludes_manual_times_from_automatic_totals(self):
        self.matrix([row("plain", "0", "OK")])
        code, output, saved = self.timed_run([0, 1, 2, 3])
        self.assertEqual(0, code)
        for text in (output, saved):
            self.assertIn("External waits", text)
            self.assertIn("Record manual waits separately with reason, observed start/end and time zone, duration, and evidence source.", text)
            self.assertIn("Unknown times remain unknown; external waits are excluded from automatic totals.", text)


class ClockTests(unittest.TestCase):
    """The real clock must return measured, timezone-aware UTC instants."""

    def test_current_time_returns_an_observed_utc_instant(self):
        module = matrix_tests.load_module()
        before = datetime.datetime.now(datetime.timezone.utc)
        found = module.current_time()
        after = datetime.datetime.now(datetime.timezone.utc)
        self.assertEqual(datetime.timedelta(0), found.utcoffset())
        self.assertLessEqual(before, found)
        self.assertLessEqual(found, after)


class TimingBoundaryTests(TimingCase):
    """Completed measurements at the row-wall boundary must never create negative work."""

    def test_wait_below_equal_and_above_wall(self):
        for seconds, waited, running in [("59.9", "0.998", "0.002"), ("60.0", "1.000", "0.000"),
                                         ("60.1", "unknown", "unknown")]:
            with self.subTest(seconds=seconds):
                self.fresh_run()
                self.matrix([row("case", "0", "heavy-lock: waited %s s for a slot (waiting time, not working time)" % seconds,
                                 heavy=True)])
                code, output, saved = self.timed_run([0, 0, 1, 1])
                self.assertEqual(0, code)
                self.assert_timing(output, saved, [
                    "| case | 2026-11-16T23:58:00+00:00 | 2026-11-16T23:59:00+00:00 | %s | %s | PASS |" % (waited, running),
                    "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-16T23:59:00+00:00 | %s | %s | Wall: 1.000 minutes |" % (waited, running),
                ])


class IncompleteTimingTests(TimingCase):
    """Incomplete admissions and ambiguous repeated records never become measured work."""

    def test_unfinished_wait_and_repeated_records_make_totals_unknown(self):
        waited = "heavy-lock: waited 30.0 s for a slot (waiting time, not working time)"
        for text in ["heavy-lock: waiting up to 60 s: busy", waited + "\n" + waited,
                     waited + "\nheavy-lock: waiting up to 60 s: busy",
                     "heavy-lock: waiting up to 60 s: busy\n" + waited + "\nheavy-lock: waiting up to 60 s: busy"]:
            with self.subTest(text=text):
                self.fresh_run()
                self.matrix([row("case", "0", text), row("next", "0", "OK")])
                code, output, saved = self.timed_run([0, 0, 1.5, 1.5, 2, 3])
                self.assertEqual(0, code)
                self.assert_timing(output, saved, [
                    "| case | 2026-11-16T23:58:00+00:00 | 2026-11-16T23:59:30+00:00 | unknown | unknown | PASS |",
                    "| next | 2026-11-16T23:59:30+00:00 | 2026-11-17T00:00:00+00:00 | 0.000 | 0.500 | PASS |",
                    "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:01:00+00:00 | unknown | unknown | Wall: 3.000 minutes |",
                ])
                for found in (output, saved):
                    self.assertIn("Timing unavailable for case: wrapper wait is incomplete or ambiguous.", found)

    def test_completed_admission_remains_measured_when_command_cannot_start(self):
        self.matrix([row("case", "0", heavy=True)])
        reason = "heavy-lock: command can't be run: missing"
        text = "heavy-lock: waiting up to 60 s: busy\nheavy-lock: waited 30.0 s for a slot (waiting time, not working time)\n"
        with self.refusing_wrapper(127, text + reason, reason):
            code, output, saved = self.timed_run([0, 0, 1, 1])
        self.assertEqual(1, code)
        self.assert_timing(output, saved, [
            "| case | 2026-11-16T23:58:00+00:00 | 2026-11-16T23:59:00+00:00 | 0.500 | 0.500 | BLOCKED: heavy-lock: command can't be run: missing |",
            "| Total | 2026-11-16T23:58:00+00:00 | 2026-11-16T23:59:00+00:00 | 0.500 | 0.500 | Wall: 1.000 minutes |",
        ])


class RoundTimingTests(TimingCase):
    """Round totals cover actual lifecycle boundaries and unrounded waiting."""

    def test_totals_sum_unrounded_waits(self):
        record = "heavy-lock: waited 0.1 s for a slot (waiting time, not working time)"
        self.matrix([row("first", "0", record, heavy=True), row("second", "0", record, heavy=True)])
        code, output, saved = self.timed_run([0, 1, 2, 2, 3, 4])
        self.assertEqual(0, code)
        for text in (output, saved):
            self.assertIn("| Total | 2026-11-16T23:58:00+00:00 | 2026-11-17T00:02:00+00:00 | 0.003 | 1.997 | Wall: 4.000 minutes |", text)

    def test_round_wall_spans_checkout_and_cleanup(self):
        self.matrix([row("case", "0", "OK")])
        module = matrix_tests.load_module(self.script)
        clock = [datetime.datetime(2026, 11, 16, 12, 0, tzinfo=datetime.timezone.utc)]
        original_checkout, original_row, original_cleanup = module.check_out, module.run_row, module.remove_clone

        def checkout(*args):
            result = original_checkout(*args)
            clock[0] += datetime.timedelta(minutes=1)
            return result

        def run_row(*args, **kwargs):
            result = original_row(*args, **kwargs)
            clock[0] += datetime.timedelta(minutes=5)
            return result

        def cleanup(*args):
            result = original_cleanup(*args)
            clock[0] += datetime.timedelta(minutes=2)
            return result

        output = io.StringIO()
        with mock.patch.dict(os.environ, self.env(), clear=True), \
                mock.patch.object(module, "current_time", side_effect=lambda: clock[0]), \
                mock.patch.object(module, "check_out", checkout), \
                mock.patch.object(module, "run_row", run_row), \
                mock.patch.object(module, "remove_clone", cleanup), contextlib.redirect_stdout(output):
            self.assertEqual(0, module.run("12", os.environ))
        with open(os.path.join(self.evidence, "evidence.md")) as evidence:
            saved = evidence.read()
        self.assert_timing(output.getvalue(), saved, [
            "| case | 2026-11-16T12:01:00+00:00 | 2026-11-16T12:06:00+00:00 | 0.000 | 5.000 | PASS |",
            "| Total | 2026-11-16T12:00:00+00:00 | 2026-11-16T12:08:00+00:00 | 0.000 | 5.000 | Wall: 8.000 minutes |",
        ])


class InheritedWrapperTests(KitCase):
    """Real wrapper control flow emits one measurement for inherited admission."""

    def test_inherited_wrapper_does_not_repeat_outer_admission(self):
        scripts = os.path.dirname(HERE)
        outer = matrix_tests.load_module(os.path.join(scripts, "heavy-lock.py"))
        configured_wrapper = os.path.basename(outer.load_project()["wrapper"])
        configured_script = os.path.splitext(configured_wrapper)[0].replace("-", "_") + ".py"
        inner = matrix_tests.load_module(os.path.join(scripts, configured_script))
        matrix = matrix_tests.load_module()
        clock = mock.Mock()
        clock.monotonic.side_effect = [0, 0, 30]
        path = os.path.join(self.tmp, "locks")
        folder = outer.open_folder(path)
        try:
            held, _ = outer.try_slot(folder, 1, path)
        finally:
            os.close(folder)
        self.addCleanup(held.close)
        original_acquire = outer.acquire_run

        def acquire_run(folder, settings, path, wait, announce, reviewer, load):
            return original_acquire(folder, settings, path, wait, announce, clock=clock, reviewer=reviewer, load=load)

        def inherited(command, environ, keep=(), broker=False, kept=None):
            with mock.patch.dict(os.environ, environ, clear=True):
                return inner.main(command, lock=True)

        output = io.StringIO()
        with mock.patch.object(outer, "load_project", return_value={"lockDir": path}), \
                mock.patch.object(outer, "load_settings", return_value={}), \
                mock.patch.object(outer, "attempt", side_effect=[(None, None, "busy"), (held, None, None)]), \
                mock.patch.object(outer, "acquire_run", acquire_run), \
                mock.patch.object(outer, "release", wraps=outer.release) as release, \
                mock.patch.object(outer, "run", inherited), \
                mock.patch.object(inner, "lock_folder", return_value=path), \
                mock.patch.object(inner, "is_ancestor", return_value=True), \
                mock.patch.object(inner, "lock_module", return_value=outer), \
                mock.patch.object(outer, "proves_launch", return_value=True), \
                mock.patch.object(outer.signal, "signal"), mock.patch.object(inner, "ERROR", None), \
                mock.patch.object(inner, "SKIPPED", []), mock.patch.object(inner, "heavy", return_value=True), \
                mock.patch.object(inner, "protection_refusal", return_value=None), \
                mock.patch.object(inner, "check_tools"), mock.patch.object(inner, "run", return_value=0), \
                mock.patch.object(inner, "through_lock") as through_lock, contextlib.redirect_stderr(output):
            self.assertEqual(0, outer.main(["synthetic-command"], {}))
        through_lock.assert_not_called()
        release.assert_called_once_with(held, keep_record=False)
        lines = output.getvalue().splitlines()
        self.assertEqual(["heavy-lock: waiting up to 1800 s: busy",
                          "heavy-lock: waited 30.0 s for a slot (waiting time, not working time)"], lines)
        self.assertEqual(30, matrix.wait_seconds(lines))


class UnknownTimingTests(unittest.TestCase):
    def test_unattempted_timing_formatter_keeps_observed_wall(self):
        module = matrix_tests.load_module()
        start = datetime.datetime(2026, 11, 17, tzinfo=datetime.timezone.utc)
        try:
            lines = module.timing_table([("sql-last", None, None, None, "BLOCKED: fixture unavailable")],
                                        start, start + datetime.timedelta(minutes=6))
        except TypeError as error:
            self.fail("formatter must accept unknown attempt times: " + str(error))
        self.assertIn("| sql-last | unknown | unknown | unknown | unknown | BLOCKED: fixture unavailable |", lines)
        self.assertIn("| Total | 2026-11-17T00:00:00+00:00 | 2026-11-17T00:06:00+00:00 | unknown | unknown | Wall: 6.000 minutes |", lines)
        self.assertIn("Timing unavailable for sql-last: row was not attempted.", lines)


if __name__ == "__main__":
    unittest.main()
