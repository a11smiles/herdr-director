"""Exercise gate-time parsing, local clock transitions, and broker handoff through a temporary worker grant.

Usage: python3 -I -B run_rate_limit_wakeup.py
"""
import contextlib
import datetime
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

os.environ["TZ"] = "EST5"
time.tzset()
sys.dont_write_bytecode = True

here = os.path.dirname(os.path.abspath(__file__))
scripts = os.path.abspath(os.path.join(here, ".."))
root = os.path.abspath(os.path.join(here, "..", "..", ".."))
script = os.path.join(scripts, "rate-limit-wakeup.sh")
spec = importlib.util.spec_from_file_location("rate_limit_wakeup", os.path.join(scripts, "rate_limit_wakeup.py"))
wakeup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wakeup)

SKILLS = (os.path.join(root, ".claude", "skills", "team-orchestration", "SKILL.md"),
          os.path.join(root, ".github", "skills", "team-orchestration", "SKILL.md"))
GRAPHQL_LINE = "gh-gate: GitHub graphql budget 12 under floor 50 until 14:05:12 EST; retry then."
REST_LINE = "gh-gate: GitHub rest budget 3 under floor 50 until 14:05:12 EST; retry then."
RECOVERY = "no gate time in %s: make the single recovery read for GitHub %s: %s, then run this script on its refusal line"


def at(year, month, day, hour, minute, second=0):
    """An aware time in the fixed zone."""
    return datetime.datetime(year, month, day, hour, minute, second, tzinfo=datetime.timezone(
        datetime.timedelta(hours=-5), "EST"))


def at_start_output(folder, line, captured, current):
    """(exit code, stdout) of main --at-start on a line file saved at the epoch captured, read at the epoch current."""
    path = os.path.join(folder, "lines.txt")
    with open(path, "w") as f:
        f.write(line + "\n")
    os.utime(path, (captured, captured))
    moment = datetime.datetime.fromtimestamp(current, datetime.timezone.utc).astimezone()
    out = io.StringIO()
    with unittest.mock.patch.object(wakeup, "now", return_value=moment), contextlib.redirect_stdout(out):
        code = wakeup.main(["--at-start", path])
    return code, out.getvalue()


def gate(clock, bucket="graphql"):
    return "gh-gate: GitHub %s budget 12 under floor 50 until %s EST; retry then." % (bucket, clock)


class ParseTests(unittest.TestCase):
    """parse: the last gate refusal line in the text, or None when there is none."""

    def test_a_gate_line_gives_its_bucket_line_and_time(self):
        for line, bucket in ((GRAPHQL_LINE, "graphql"), (REST_LINE, "rest")):
            with self.subTest(bucket=bucket):
                found = wakeup.parse("noise\n" + line + "\n")
                self.assertEqual((bucket, line, "14:05:12"), (found.bucket, found.line, found.clock))

    def test_the_last_gate_line_wins(self):
        found = wakeup.parse(gate("13:00:01", "rest") + "\nother\n" + GRAPHQL_LINE + "\n")
        self.assertEqual(("graphql", "14:05:12"), (found.bucket, found.clock))

    def test_a_trip_text_or_an_empty_text_has_no_gate_line(self):
        for text in ("", "API rate limit exceeded for user\n", "You have exceeded a secondary rate limit\n"):
            with self.subTest(text=text):
                self.assertIsNone(wakeup.parse(text))


class WakeTimeTests(unittest.TestCase):
    """wake_time: the later of the gate time and now, rounded up to the minute, :00 and :30 moved one minute on."""

    def wake(self, clock, now):
        wake, passed = wakeup.wake_time(clock, now)
        return wake.strftime("%Y-%m-%d %H:%M"), passed

    def test_seconds_round_up_and_an_exact_minute_is_kept(self):
        now = at(2026, 11, 24, 14, 0, 0)
        for clock, expected in (("14:05:12", "2026-11-24 14:06"), ("14:05:00", "2026-11-24 14:05")):
            with self.subTest(clock=clock):
                self.assertEqual((expected, False), self.wake(clock, now))

    def test_a_wake_up_on_the_hour_or_half_hour_moves_one_minute_later(self):
        now = at(2026, 11, 24, 13, 0, 0)
        for clock, expected in (("13:59:30", "2026-11-24 14:01"), ("14:29:01", "2026-11-24 14:31"),
                                ("14:30:00", "2026-11-24 14:31"), ("14:00:00", "2026-11-24 14:01")):
            with self.subTest(clock=clock):
                self.assertEqual((expected, False), self.wake(clock, now))

    def test_the_hour_day_month_and_year_roll_over(self):
        for now, clock, expected in ((at(2026, 11, 24, 14, 50), "14:59:30", "2026-11-24 15:01"),
                                     (at(2026, 11, 24, 23, 50), "23:59:30", "2026-11-25 00:01"),
                                     (at(2026, 11, 30, 23, 50), "23:59:30", "2026-12-01 00:01"),
                                     (at(2026, 12, 31, 23, 50), "23:59:30", "2027-01-01 00:01")):
            with self.subTest(expected=expected):
                self.assertEqual((expected, False), self.wake(clock, now))

    def test_a_gate_time_just_passed_wakes_at_the_next_allowed_minute_after_now(self):
        self.assertEqual(("2026-11-24 14:06", True), self.wake("14:05:12", at(2026, 11, 24, 14, 5, 13)))

    def test_the_date_is_the_nearest_of_yesterday_today_and_tomorrow(self):
        self.assertEqual(("2026-11-25 00:01", True), self.wake("23:59:40", at(2026, 11, 25, 0, 0, 5)))
        self.assertEqual(("2026-11-25 00:01", False), self.wake("00:00:20", at(2026, 11, 24, 23, 59, 50)))


class FallbackTests(unittest.TestCase):
    """main: the gate's zone picks which pass of the repeated hour at the daylight-saving fallback it means."""

    def setUp(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        self.addCleanup(self.restore_zone)
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    @staticmethod
    def restore_zone():
        os.environ["TZ"] = "EST5"
        time.tzset()

    def test_a_gate_time_in_est_read_during_edt_waits_for_the_second_pass(self):
        # 1793512500 is 01:55 EDT on 2026-11-01; the hour repeats at 01:00 EST, so 01:05:12 EST is 10 minutes ahead.
        captured = 1793512500 - 60
        out = at_start_output(self.tmp, gate("01:05:12"), captured, 1793512500)
        self.assertEqual((0, "wake-up: 01:06 EST on 2026-11-01 (gate time 01:05:12 EST, GitHub graphql)\n"), out)


    def test_a_wake_up_in_the_repeated_hour_that_is_still_ahead_moves_after_the_hour(self):
        # 1793509200 is 01:00 EDT on 2026-11-01: a cron for 01:06 would fire at 01:06 EDT, before the hold ends.
        now = datetime.datetime.fromtimestamp(1793509200, datetime.timezone.utc).astimezone()
        wake, passed = wakeup.wake_time("01:05:12", now, "EST", now)
        self.assertEqual(("2026-11-01 02:01 EST", False), (wake.strftime("%Y-%m-%d %H:%M %Z"), passed))
        self.assertEqual(wake.isoformat(),"2026-11-01T02:01:00-05:00")


    def test_a_wake_up_in_the_first_pass_of_the_repeated_hour_stays(self):
        now = datetime.datetime.fromtimestamp(1793509200, datetime.timezone.utc).astimezone()
        wake, passed = wakeup.wake_time("01:05:12", now, "EDT", now)
        self.assertEqual(("2026-11-01 01:06 EDT", False), (wake.strftime("%Y-%m-%d %H:%M %Z"), passed))
        self.assertEqual(wake.isoformat(),"2026-11-01T01:06:00-04:00")


class ZoneTests(unittest.TestCase):
    """main: a gate time in a zone the reader isn't in is refused, not read in the reader's zone."""

    def setUp(self):
        os.environ["TZ"] = "UTC0"
        time.tzset()
        self.addCleanup(self.restore_zone)
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    @staticmethod
    def restore_zone():
        os.environ["TZ"] = "EST5"
        time.tzset()

    def test_a_gate_zone_that_is_not_the_readers_exits_2_and_logs_nothing(self):
        moment = datetime.datetime(2026, 11, 24, 19, 0, tzinfo=datetime.timezone.utc)
        path = os.path.join(self.tmp, "lines.txt")
        with open(path, "w") as f:
            f.write(gate("14:05:12") + "\n")
        os.utime(path, (moment.timestamp(), moment.timestamp()))
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.object(wakeup, "now", return_value=moment.astimezone()), \
                unittest.mock.patch.object(wakeup, "wait_for_release") as log_trip, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wakeup.main([path])
        self.assertEqual((2, "", False), (code, out.getvalue(), log_trip.called))
        self.assertEqual(1, len(err.getvalue().splitlines()), err.getvalue())
        for text in ("EST", "UTC", "gate's zone"):
            self.assertIn(text, err.getvalue())


class CaptureDateTests(unittest.TestCase):
    """main: the gate time is dated from when the line file was saved, never from when it is read."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_a_hold_that_ended_the_evening_before_is_passed_and_wakes_after_now(self):
        out = at_start_output(self.tmp, gate("20:05:12"), at(2026, 11, 23, 20, 0, 0).timestamp(),
                              at(2026, 11, 24, 8, 6, 13).timestamp())
        self.assertEqual((0, "wake-up: 08:07 EST on 2026-11-24 (gate time passed, was 20:05:12 EST, GitHub graphql)\n"),
                         out)

    def test_a_line_saved_just_before_midnight_dates_the_gate_on_the_next_day(self):
        out = at_start_output(self.tmp, gate("00:00:20"), at(2026, 11, 23, 23, 59, 50).timestamp(),
                              at(2026, 11, 24, 12, 30, 0).timestamp())
        self.assertEqual((0, "wake-up: 12:31 EST on 2026-11-24 (gate time passed, was 00:00:20 EST, GitHub graphql)\n"),
                         out)




class ScriptCase(unittest.TestCase):
    """Runs rate-limit-wakeup.sh in a temporary project folder with its own event log."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.log = os.path.join(self.tmp, "events.log")
        self.env = dict(os.environ, PROCESS_WORKER_GRANT=self.tmp, WORKER_LOG=self.log, TZ="EST5")
        worker = os.path.join(self.tmp, "process-worker")
        with open(worker, "w") as stream:
            stream.write("#!" + sys.executable + "\nimport os,sys\nfrom pathlib import Path\n"
                         "assert sys.argv[1]=='rate-limit'\n"
                         "Path(os.environ['WORKER_LOG']).write_bytes(Path(sys.argv[2]).read_bytes())\n")
        os.chmod(worker, 0o700)

    def lines_file(self, text):
        path = os.path.join(self.tmp, "lines.txt")
        with open(path, "w") as f:
            f.write(text)
        return path

    def run_script(self, text, *options, env=None):
        path = self.lines_file(text)
        done = subprocess.run([script] + list(options) + [path], encoding="utf-8", capture_output=True,
                              env=env or self.env, cwd=self.tmp, timeout=60)
        return done.returncode, done.stdout, done.stderr, path

    def events(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def soon(self):
        """The clock ten minutes ahead of the real one, and that time rounded as the script must."""
        gate_time = int(time.time()) + 600
        clock = time.strftime("%H:%M:%S", time.localtime(gate_time))
        wake = gate_time if gate_time % 60 == 0 else (gate_time // 60 + 1) * 60
        if time.localtime(wake).tm_min in (0, 30):
            wake += 60
        return clock, time.strftime("%H:%M", time.localtime(wake))


class SoonTests(ScriptCase):
    """soon: the gate clock and the expected wake-up come from the same whole second."""

    def test_a_clock_at_second_zero_plus_a_fraction_keeps_the_exact_minute(self):
        # 1700000040 is 17:14:00 EST, so the gate is 17:24:00, not a :00 or :30 minute.
        with unittest.mock.patch.object(time, "time",return_value=1700000040.4):
            clock, wake = self.soon()
        self.assertEqual(("17:24:00", "17:24"), (clock, wake))


class MainTripTests(ScriptCase):
    """The captured gate line determines the bucket and deadline supplied to the worker."""

    def test_both_buckets_wait_on_the_worker_and_print_the_wake_time(self):
        import json
        clock, wake = self.soon()
        for bucket in ("graphql", "rest"):
            with self.subTest(bucket=bucket):
                code, out, err, _ = self.run_script(gate(clock, bucket) + "\n")
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(len(out.splitlines()), 1)
                self.assertTrue(out.startswith("wake-up: %s EST on " % wake), out)
                self.assertEqual(json.loads(self.events()[0])["bucket"], bucket)

    def test_the_gate_lines_bucket_wins_over_the_bucket_option(self):
        clock, _ = self.soon()
        code, out, _, _ = self.run_script(gate(clock, "rest") + "\n", "--bucket", "graphql")
        self.assertEqual(0, code)
        self.assertIn("GitHub rest)", out)

    def test_the_last_gate_line_in_the_file_is_used(self):
        clock, _ = self.soon()
        code, out, _, _ = self.run_script(GRAPHQL_LINE + "\nnoise\n" + gate(clock) + "\n")
        self.assertEqual(0, code)
        self.assertIn("gate time %s EST" % clock, out)


class WorkerFailureTests(ScriptCase):
    def test_missing_grant_exits_one_and_names_the_worker(self):
        clock, _ = self.soon()
        env = dict(self.env, PROCESS_WORKER_GRANT=os.path.join(self.tmp, "absent"))
        code, _, err, _ = self.run_script(gate(clock) + "\n", env=env)
        self.assertEqual(code, 1)
        self.assertIn("worker rate-limit handoff failed", err)


class RecoveryTests(ScriptCase):
    """main: with no gate line it names the recovery read for the bucket, exits 3 and logs nothing."""

    def test_the_bucket_option_picks_the_recovery_read(self):
        for bucket, read in (("graphql", "gh issue list --limit 1"), ("rest", "gh api user")):
            with self.subTest(bucket=bucket):
                code, out, _, path = self.run_script("API rate limit exceeded\n", "--bucket", bucket)
                self.assertEqual((3, RECOVERY % (path, bucket, read) + "\n"), (code, out))
                self.assertEqual([], self.events())

    def test_the_text_never_picks_the_bucket(self):
        code, out, _, path = self.run_script("You have exceeded a secondary rate limit\n", "--bucket", "graphql")
        self.assertEqual((3, RECOVERY % (path, "graphql", "gh issue list --limit 1") + "\n"), (code, out))

    def test_an_empty_file_and_the_start_of_a_session_log_nothing(self):
        for options in (("--bucket", "rest"), ("--at-start", "--bucket", "rest")):
            with self.subTest(options=options):
                code, out, _, path = self.run_script("", *options)
                self.assertEqual((3, RECOVERY % (path, "rest", "gh api user") + "\n"), (code, out))
                self.assertEqual([], self.events())


class UsageTests(ScriptCase):
    """main: a call it can't act on exits 2 and logs nothing."""

    def test_no_gate_line_and_no_bucket_names_the_bucket_option(self):
        code, _, err, _ = self.run_script("API rate limit exceeded\n")
        self.assertEqual(2, code)
        self.assertIn("--bucket", err)
        self.assertEqual([], self.events())

    def test_a_bad_bucket_or_a_missing_file_or_no_file_exits_2(self):
        missing = os.path.join(self.tmp, "none.txt")
        for args in (["--bucket", "soap", self.lines_file("")], [missing], []):
            with self.subTest(args=args):
                done = subprocess.run([script] + args, encoding="utf-8", capture_output=True, env=self.env,
                                      cwd=self.tmp, timeout=60)
                self.assertEqual(2, done.returncode)
                self.assertEqual([], self.events())


class AtStartTests(ScriptCase):
    """main --at-start: the time only, no schedule parameters, nothing logged."""

    def test_one_line_with_no_schedule_text_and_no_log_line(self):
        clock, wake = self.soon()
        code, out, err, _ = self.run_script(gate(clock) + "\n", "--at-start")
        lines = out.splitlines()
        self.assertEqual((0, "", 1), (code, err, len(lines)))
        self.assertTrue(lines[0].startswith("wake-up: %s EST on " % wake), lines[0])
        for text in ("CronCreate", "manage_schedule", "recurring"):
            self.assertNotIn(text, out)
        self.assertEqual([], self.events())

    def test_a_hold_that_already_ended_says_gate_time_passed(self):
        past = time.strftime("%H:%M:%S", time.localtime(time.time() - 120))
        code, out, _, _ = self.run_script(gate(past) + "\n", "--at-start")
        self.assertEqual((0, 1), (code, len(out.splitlines())))
        self.assertIn("gate time passed", out)


class SkillText(unittest.TestCase):
    def test_each_harness_routes_refusals_and_observation_to_the_project_command(self):
        for path in SKILLS:
            with self.subTest(path=path), open(path) as stream:
                text = stream.read()
                for requirement in (".claude/scripts/rate-limit-wakeup.sh", "--at-start", "--bucket", "same assignment"):
                    self.assertIn(requirement, text)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
