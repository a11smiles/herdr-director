"""Tests for ../timer-plan.sh. Each test writes a listing file (the CronList text) into its own temporary folder and runs
the script there, always with --now so job 5's one-shot is fixed (2026-11-24T10:00 unless a test says otherwise). No
test calls GitHub or reads the clock. Every listing line is built by listed(), which cuts a prompt as CronList does
(VISIBLE characters and an ellipsis for a longer prompt, the whole prompt otherwise); VISIBLE was measured on saved
CronList results. Historical prompt records and the staged project labels supply the fixture inputs.
A test that needs other jobs or labels passes --jobs-file or --project-file. Each TestCase class covers one
rule of timer_plan.py, named in its docstring.

Usage: python3 -I run_timer_plan.py [path/to/timer-plan.sh]   (default: ../timer-plan.sh)
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
script = os.path.join(here, "..", "timer-plan.sh")
archived_jobs = os.path.join(here, "fixtures", "archived-timer-prompts.md")
USAGE = "usage: timer-plan.sh <listing-file> [--stream <label>]"
VISIBLE = 79  # characters of a long prompt CronList shows: "…Codex review check (product owner's workflow, every 30 minutes). Fir…"
NOW = "2026-11-24T10:00"
ONE_SHOT = "0 18 24 11 *"  # job 5 at NOW: the next 06:00 or 18:00 is 18:00 today
FIRST_MINUTE = "1 10 24 11 *"  # job 7 at NOW: the next whole minute
CRONS = {1: "11,41 * * * *", 2: "17 * * * *", 3: "43 9 * * *", 5: ONE_SHOT, 6: "53 * * * *", 7: FIRST_MINUTE,
         8: "7,37 * * * *"}
PLACEHOLDER = "<06:00 or 18:00>"
ALL_JOBS = (1, 2, 3, 5, 6, 7, 8)
ONE_SHOT_JOBS = (5, 7)


def file_prompt(number, path=None):
    """The prompt of `## <number>.` in the jobs file: its blockquote lines without `> `, joined with single spaces."""
    path = path or archived_jobs
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    section = next(s for s in re.split(r"^## ", text, flags=re.M) if s.startswith("%d. " % number))
    quoted = section.split("\nPrompt:\n\n", 1)[1].split("\n\n")[0]
    return " ".join(line[2:] for line in quoted.splitlines())


def sentence(label):
    return "This session's stream label is `%s`." % label


def created(number, stream="stream:tools", time="18:00"):
    """The prompt a session creates job <number> with."""
    prompt = file_prompt(number).replace(PLACEHOLDER, time)
    return "%s %s" % (prompt, sentence(stream)) if "stream:<stream>" in prompt and stream else prompt


def shown(prompt):
    return prompt if len(prompt) <= VISIBLE else prompt[:VISIBLE] + "…"


def listed(job_id, schedule, prompt, kind="recurring"):
    return "%s — %s (%s) [session-only], next run Nov 24 4:50pm: %s" % (job_id, schedule, kind, shown(prompt))


def real_listing(*numbers, **crons):
    """The listing lines of the real jobs, each created with its own prompt and cron (crons={'j1': ...} replaces one)."""
    return "\n".join(
        listed("id%d" % n, crons.get("j%d" % n, CRONS[n]), created(n),
               crons.get("k%d" % n, "one-shot" if n in ONE_SHOT_JOBS else "recurring"))
        for n in numbers
    )


def jobs_text(*jobs):
    """A jobs file: (number, cron, prompt) is a Claude job, (number, cron, None) a job without a prompt."""
    text = "# Scheduled jobs\n\n"
    for number, cron, prompt in jobs:
        text += "## %d. Job %d\n\nCron: `%s`\n\n" % (number, number, cron)
        text += "Prompt:\n\n> %s\n\n" % prompt if prompt else "Another tool runs this job.\n\n"
    return text


class Result:
    def __init__(self, process, directory):
        self.code, self.out, self.err, self.dir = process.returncode, process.stdout, process.stderr, directory
        self.lines = self.out.splitlines()

    def prompt_file(self, number):
        with open(os.path.join(self.dir, "timer-plan-job%d.txt" % number), encoding="utf-8") as handle:
            return handle.read()

    def written(self):
        return sorted(set(os.listdir(self.dir)) - {"listing.txt", "jobs.md", "project.json"})


class TimerPlanCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def put(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def run_plan(self, listing, *args, now=NOW):
        path = self.put("listing.txt", listing + "\n")
        extra = ["--now", now] if now else []
        if "--jobs-file" not in args:
            extra.extend(["--jobs-file", archived_jobs])
        process = subprocess.run(["bash", script, path, *extra, *args], capture_output=True, text=True, timeout=60)
        return Result(process, self.dir)

    def plan(self, listing, *args, **kwargs):
        result = self.run_plan(listing, *args, **kwargs)
        self.assertEqual(0, result.code, result.err)
        self.assertNotIn("Traceback", result.err)
        return result

    def refused(self, listing, *args, code=2, **kwargs):
        result = self.run_plan(listing, *args, **kwargs)
        self.assertEqual(code, result.code, result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual("", result.out)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertEqual([], result.written())
        return result

    def create_line(self, number, cron):
        return "job %d create %s %s" % (number, cron, os.path.join(self.dir, "timer-plan-job%d.txt" % number))

    def assertNoCodexCreate(self, result):
        for line in result.lines:
            self.assertFalse(line.startswith("job 4"), line)
            self.assertFalse("create 0 * * * *" in line, line)


class EveryDefinedJobTests(TimerPlanCase):
    """timer_plan.plan: one line per Claude job in the file's order: create, present or differs."""

    def test_an_empty_listing_creates_every_defined_job_with_its_prompt(self):
        result = self.plan("No scheduled jobs.", "--stream", "stream:tools")
        expected = [self.create_line(n, CRONS[n]) + (" one-shot" if n in ONE_SHOT_JOBS else "") for n in ALL_JOBS]
        self.assertEqual(expected, result.lines)
        for number in ALL_JOBS:
            self.assertEqual(created(number), result.prompt_file(number))

    def test_every_defined_job_listed_with_its_cron_is_present_and_writes_nothing(self):
        result = self.plan(real_listing(*ALL_JOBS), "--stream", "stream:tools")
        self.assertEqual(["job %d present" % n for n in ALL_JOBS], result.lines)
        self.assertEqual([], result.written())

    def test_a_listed_cron_that_differs_names_both(self):
        result = self.plan(real_listing(*ALL_JOBS, j1="11,40 * * * *"))
        self.assertEqual("job 1 differs: 11,40 * * * * != 11,41 * * * *", result.lines[0])
        self.assertEqual(["job %d present" % n for n in ALL_JOBS[1:]], result.lines[1:])

    def test_only_job_6_listed_leaves_job_2_to_create(self):
        result = self.plan(real_listing(6, j6="17 * * * *"))
        self.assertIn(self.create_line(2, "17 * * * *"), result.lines)
        self.assertIn("job 6 differs: 17 * * * * != 53 * * * *", result.lines)
        self.assertEqual(["timer-plan-job%d.txt" % n for n in (1, 2, 3, 5, 7, 8)], result.written())

    def test_jobs_2_and_6_with_swapped_crons_both_differ(self):
        result = self.plan(real_listing(*ALL_JOBS, j2="53 * * * *", j6="17 * * * *"))
        self.assertIn("job 2 differs: 53 * * * * != 17 * * * *", result.lines)
        self.assertIn("job 6 differs: 17 * * * * != 53 * * * *", result.lines)

    def test_the_order_of_the_listing_does_not_change_the_lines(self):
        forward = self.plan(real_listing(*ALL_JOBS, j6="17 * * * *"))
        backward = self.plan("\n".join(reversed(real_listing(*ALL_JOBS, j6="17 * * * *").splitlines())))
        self.assertEqual(len(ALL_JOBS), len(forward.lines))
        self.assertEqual(forward.lines, backward.lines)

    def test_a_second_copy_of_a_job_is_not_defined(self):
        result = self.plan(real_listing(*ALL_JOBS) + "\n" + listed("copy1", CRONS[1], created(1)))
        self.assertEqual(["job %d present" % n for n in ALL_JOBS] + ["copy1 not defined"], result.lines)

    def test_a_job_with_no_prompt_has_no_line(self):
        jobs = self.put("jobs.md", jobs_text((4, "0 * * * *", None), (7, "5 * * * *", "Run the seven check.")))
        self.assertEqual([self.create_line(7, "5 * * * *")], self.plan("No scheduled jobs.", "--jobs-file", jobs).lines)


class CronNormalizationTests(TimerPlanCase):
    """timer_plan.normalize: a humanized listed schedule is compared as the cron it means."""

    def test_humanized_schedules_equal_the_crons_of_jobs_2_and_3(self):
        listing = "\n".join([listed("a", "Every hour at :17", created(2)), listed("b", "Every day at 9:43 AM", created(3))])
        self.assertEqual(["job 2 present", "job 3 present"], self.plan(listing).lines[1:3])

    def test_humanized_schedules_that_differ_are_shown_as_crons(self):
        rows = {"Every day at 9:43 PM": "43 21 * * *", "Every day at 12:05 AM": "5 0 * * *",
                "Every day at 12:05 PM": "5 12 * * *", "Every hour at :05": "5 * * * *"}
        for schedule, cron in rows.items():
            with self.subTest(schedule=schedule):
                job = 3 if "day" in schedule else 2
                line = self.plan(listed("a", schedule, created(job))).lines[job - 1]
                self.assertEqual("job %d differs: %s != %s" % (job, cron, CRONS[job]), line)

    def test_other_schedule_text_is_compared_as_given_after_collapsing_spaces(self):
        self.assertEqual("job 1 present", self.plan(listed("a", "11,41  *  * * *", created(1))).lines[0])
        self.assertEqual("job 1 differs: */7 * * * * != 11,41 * * * *", self.plan(listed("a", "*/7 * * * *", created(1))).lines[0])


class OneShotTests(TimerPlanCase):
    """timer_plan.next_run: job 5 is the next 06:00 or 18:00 strictly after the injected clock."""

    def test_the_boundary_at_both_times(self):
        rows = {"2026-11-24T05:59": ("0 6 24 11 *", "06:00"), "2026-11-24T06:00": ("0 18 24 11 *", "18:00"),
                "2026-11-24T17:59": ("0 18 24 11 *", "18:00"), "2026-11-24T18:00": ("0 6 25 11 *", "06:00"),
                "2026-12-31T18:00": ("0 6 1 1 *", "06:00")}
        for now, (cron, time) in rows.items():
            with self.subTest(now=now):
                result = self.plan("No scheduled jobs.", now=now)
                self.assertEqual(self.create_line(5, cron) + " one-shot", result.lines[3])
                self.assertEqual(created(5, time=time), result.prompt_file(5))

    def test_a_listed_one_shot_at_the_expected_time_is_present_and_at_another_time_differs(self):
        present = self.plan(real_listing(5, j5="0 18 24 11 *"))
        self.assertEqual("job 5 present", present.lines[3])
        other = self.plan(listed("id5", "0 6 25 11 *", created(5, time="06:00"), "one-shot"))
        self.assertEqual("job 5 differs: 0 6 25 11 * != 0 18 24 11 *", other.lines[3])


class JobSevenAndEightTests(TimerPlanCase):
    """timer_plan.ONE_SHOT_RULES and Expected: job 7's one-shot is the next whole minute and matches on its prompt
    alone; job 8 is an ordinary recurring job."""

    def test_job_7_is_created_at_the_next_whole_minute(self):
        rows = {"2026-11-24T10:00": "1 10 24 11 *", "2026-11-24T10:58": "59 10 24 11 *", "2026-11-24T10:59": "0 11 24 11 *",
                "2026-11-24T23:59": "0 0 25 11 *", "2026-12-31T23:59": "0 0 1 1 *"}
        for now, cron in rows.items():
            with self.subTest(now=now):
                result = self.plan("No scheduled jobs.", now=now)
                self.assertEqual(self.create_line(7, cron) + " one-shot", result.lines[5])
                self.assertEqual(file_prompt(7), result.prompt_file(7))

    def test_a_listed_job_7_at_any_minute_is_present(self):
        for cron in ("37 14 3 12 *", FIRST_MINUTE, "0 0 1 1 *"):
            with self.subTest(cron=cron):
                self.assertEqual("job 7 present", self.plan(real_listing(7, j7=cron)).lines[5])

    def test_job_8_is_present_at_its_cron_and_differs_at_another(self):
        self.assertEqual("job 8 present", self.plan(real_listing(8)).lines[6])
        self.assertEqual("job 8 differs: 7,38 * * * * != 7,37 * * * *", self.plan(real_listing(8, j8="7,38 * * * *")).lines[6])


class ModeTests(TimerPlanCase):
    """timer_plan.plan: a listed job whose mode (recurring or one-shot) isn't its job's differs, never present;
    job 7's any-minute match relaxes its timing only."""

    def test_a_job_listed_in_the_other_mode_differs_with_both_modes_shown(self):
        rows = {5: ({"k5": "recurring"}, 3, "job 5 differs: 0 18 24 11 * recurring != 0 18 24 11 * one-shot"),
                7: ({"k7": "recurring", "j7": "37 14 3 12 *"}, 5,
                    "job 7 differs: 37 14 3 12 * recurring != 1 10 24 11 * one-shot"),
                8: ({"k8": "one-shot"}, 6, "job 8 differs: 7,37 * * * * one-shot != 7,37 * * * * recurring")}
        for number, (changes, index, line) in rows.items():
            with self.subTest(job=number):
                self.assertEqual(line, self.plan(real_listing(number, **changes)).lines[index])


class StreamLabelTests(TimerPlanCase):
    """timer_plan.main and Expected: --stream must be a labels.stream label, and job 6 names it."""

    def test_job_6_names_the_stream_label(self):
        result = self.plan("No scheduled jobs.", "--stream", "stream:tools")
        self.assertEqual(file_prompt(6) + " " + sentence("stream:tools"), result.prompt_file(6))
        self.assertTrue(result.prompt_file(6).endswith("`stream:tools`."))

    def test_a_label_outside_labels_stream_is_refused_with_nothing_written(self):
        for label in ("stream:nope", "tools", "STREAM:TOOLS", " stream:tools", ""):
            with self.subTest(label=label):
                self.refused("No scheduled jobs.", "--stream", label)

    def test_the_labels_come_from_the_project_file(self):
        project = self.put("project.json", '{"labels": {"stream": ["stream:custom"]}}')
        self.plan(real_listing(*ALL_JOBS), "--project-file", project, "--stream", "stream:custom")
        self.refused("No scheduled jobs.", "--project-file", project, "--stream", "stream:tools")

    def test_without_a_stream_job_6_keeps_the_files_prompt(self):
        without = self.plan("No scheduled jobs.")
        self.assertEqual(file_prompt(6), without.prompt_file(6))
        self.assertEqual(self.plan("No scheduled jobs.", "--stream", "stream:tools").lines, without.lines)

    def test_a_populated_listing_is_present_without_a_stream(self):
        self.assertEqual(["job %d present" % n for n in ALL_JOBS], self.plan(real_listing(*ALL_JOBS)).lines)


class WholeStreamPromptTests(TimerPlanCase):
    """Expected.texts: a job 6 prompt short enough to list whole must name the stream asked for."""

    def jobs(self):
        return self.put("jobs.md", jobs_text((6, "53 * * * *", "Sweep `stream:<stream>`.")))

    def whole(self, label):
        return listed("s6", "53 * * * *", "Sweep `stream:<stream>`. " + sentence(label))

    def test_a_whole_prompt_naming_the_stream_is_present_without_or_with_it(self):
        for args in ((), ("--stream", "stream:tools")):
            with self.subTest(args=args):
                self.assertEqual(["job 6 present"], self.plan(self.whole("stream:tools"), "--jobs-file", self.jobs(), *args).lines)

    def test_a_whole_prompt_naming_another_stream_is_not_defined_when_one_is_asked_for(self):
        result = self.plan(self.whole("stream:web"), "--jobs-file", self.jobs(), "--stream", "stream:tools")
        self.assertEqual([self.create_line(6, "53 * * * *"), "s6 not defined"], result.lines)

    def test_a_whole_prompt_with_no_stream_sentence_is_job_6_only_when_no_stream_is_asked_for(self):
        bare = listed("s6", "53 * * * *", "Sweep `stream:<stream>`.")
        self.assertEqual(["job 6 present"], self.plan(bare, "--jobs-file", self.jobs()).lines)
        result = self.plan(bare, "--jobs-file", self.jobs(), "--stream", "stream:tools")
        self.assertEqual([self.create_line(6, "53 * * * *"), "s6 not defined"], result.lines)

    def test_a_whole_prompt_naming_no_label_of_the_project_is_not_defined(self):
        result = self.plan(self.whole("stream:nope"), "--jobs-file", self.jobs())
        self.assertEqual([self.create_line(6, "53 * * * *"), "s6 not defined"], result.lines)


class NotDefinedTests(TimerPlanCase):
    """timer_plan.plan: a listed job no Claude job matches is `not defined`, and job 4 is never created."""

    def test_an_unrelated_listed_job_is_not_defined(self):
        result = self.plan(real_listing(*ALL_JOBS) + "\n" + listed("zz", "5 * * * *", "Architect: something this file never defined. " + "Long enough to be cut. " * 5))
        self.assertEqual("zz not defined", result.lines[-1])
        self.assertNoCodexCreate(result)

    def test_the_codex_job_listed_is_not_defined_and_never_created(self):
        result = self.plan(listed("cx", "0 * * * *", "Hourly Completed Work Review"))
        self.assertEqual("cx not defined", result.lines[-1])
        self.assertEqual(len(ALL_JOBS), len([line for line in result.lines if " create " in line]))
        self.assertNoCodexCreate(result)

    def test_a_whole_prompt_that_only_begins_a_defined_prompt_is_not_defined(self):
        for start in ("Architect: hourly progress report.", "Architect:"):
            with self.subTest(start=start):
                result = self.plan(listed("pre", "17 * * * *", start))
                self.assertEqual("pre not defined", result.lines[-1])
                self.assertEqual(len(ALL_JOBS), len([line for line in result.lines if " create " in line]))
                self.assertNoCodexCreate(result)

    def test_a_listing_made_from_the_wording_before_the_change_creates_jobs_2_and_6_again(self):
        old2 = created(2).replace("hourly progress report. Run", "run", 1)
        old6 = created(6).replace("hourly Question sweep. Run", "run", 1)
        listing = "\n".join([real_listing(1, 3, 5, 7, 8), listed("old2", "17 * * * *", old2), listed("old6", "53 * * * *", old6)])
        result = self.plan(listing)
        self.assertEqual(["job 1 present", self.create_line(2, "17 * * * *"), "job 3 present", "job 5 present",
                          self.create_line(6, "53 * * * *"), "job 7 present", "job 8 present", "old2 not defined",
                          "old6 not defined"], result.lines)


class RefusedInputTests(TimerPlanCase):
    """timer_plan.parse_listing, check_distinguishable and parse_jobs: an input it can't plan from exits 2."""

    def test_a_line_that_is_not_a_cronlist_line_is_refused_naming_its_number(self):
        result = self.refused(real_listing(1) + "\nthis is not a listing line")
        self.assertIn("line 2", result.err)

    def test_a_cut_prompt_shorter_than_the_cut_length_is_refused(self):
        cut = created(1)[: VISIBLE - 1] + "…"
        self.refused("id1 — %s (recurring) [session-only], next run Nov 24 4:50pm: %s" % (CRONS[1], cut))

    def test_jobs_that_share_their_first_visible_characters_are_refused(self):
        prefix = "x" * VISIBLE
        jobs = self.put("jobs.md", jobs_text((1, "1 * * * *", prefix + " one."), (2, "2 * * * *", prefix + " two.")))
        self.assertIn("jobs 1 and 2 look the same in a listing", self.refused("No scheduled jobs.", "--jobs-file", jobs).err)

    def test_a_one_shot_job_with_no_rule_is_refused_naming_it(self):
        jobs = self.put("jobs.md", "## 9. Job\n\nSchedule: a one-shot.\n\nPrompt:\n\n> Run it.\n")
        self.assertIn("job 9 is a one-shot with no rule", self.refused("No scheduled jobs.", "--jobs-file", jobs).err)

    def test_a_claude_job_with_no_cron_and_no_one_shot_is_refused(self):
        jobs = self.put("jobs.md", "## 1. Job\n\nPrompt:\n\n> Run it.\n")
        self.refused("No scheduled jobs.", "--jobs-file", jobs)


class ArgumentTests(TimerPlanCase):
    """timer_plan.parse_args: bad arguments print the usage line and exit 1."""

    def test_bad_arguments_exit_1_with_the_usage_line(self):
        for args in ([], ["a", "b"], ["a", "--nope"], ["a", "--now", "tomorrow"]):
            with self.subTest(args=args):
                process = subprocess.run(["bash", script, *args], capture_output=True, text=True, timeout=60)
                self.assertEqual((1, "", USAGE), (process.returncode, process.stdout, process.stderr.strip()))


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
