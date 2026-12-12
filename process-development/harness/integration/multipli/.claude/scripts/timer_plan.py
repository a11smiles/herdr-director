"""Compare a saved CronList listing with .claude/scheduled-jobs.md and print what to create. Run through timer-plan.sh.

Usage: timer-plan.sh <listing-file> [--stream <label>]
(test seams: --now YYYY-MM-DDTHH:MM, --jobs-file <path>, --project-file <path>)

The listing file is the CronList text as is: `No scheduled jobs.`, or one line per job,
`<id> — <schedule> (recurring|one-shot) [session-only], next run <when>: <prompt>`. A long prompt is cut to VISIBLE
characters and ends with an ellipsis; a prompt that fits is shown whole. So a listed job is identified only by its
visible prompt text, never by its schedule: a whole prompt must equal a job's expected prompt, and a cut prompt must be
a prefix of it.

stdout, one line per Claude job in the file's order (a job with a Prompt: blockquote), then one per listed job no
Claude job matched:
  job <n> present
  job <n> differs: <listed cron> != <expected cron>
  job <n> differs: <listed cron> <listed mode> != <expected cron> <expected mode>   (recurring or one-shot differs)
  job <n> create <cron> <prompt file> [one-shot]     (the file timer-plan-job<n>.txt, beside the listing, holds the prompt)
  <listed id> not defined
Job 5's one-shot is the next 06:00 or 18:00 after --now (default: the local clock); job 7's is the next whole minute,
and a listed job 7 is present at any minute (its chain moves it); any other one-shot job is refused. A prompt that names
`stream:<stream>` is given the sentence "This session's stream label is `<label>`." when --stream names a label of
`labels.stream` in .process/project.json.

Exit codes: 0 plan printed; 1 bad arguments (usage on stderr); 2 a refused input (unknown stream label, unparsable
listing or jobs file, jobs that look the same in a listing), with one stderr line and nothing printed or written.
"""
import argparse
import datetime
import json
import os
import re
import sys

USAGE = "usage: timer-plan.sh <listing-file> [--stream <label>]"
VISIBLE = 79  # characters of a long prompt CronList shows before its ellipsis
ELLIPSIS = "…"
EMPTY_LISTING = "No scheduled jobs."
TIME_PLACEHOLDER = "<06:00 or 18:00>"
STREAM_PLACEHOLDER = "stream:<stream>"
RUN_HOURS = (6, 18)
LISTED = re.compile(
    r"(?P<id>\S+) — (?P<schedule>.+?) \((?P<mode>recurring|one-shot)\)(?: \[session-only\])?, next run .+?: (?P<prompt>.*)"
)
HOURLY = re.compile(r"Every hour at :(\d{2})")
DAILY = re.compile(r"Every day at (\d{1,2}):(\d{2}) (AM|PM)")
SECTION = re.compile(r"^## (\d+)\. .*$", re.M)
CRON_LINE = re.compile(r"^Cron: `([^`]+)`", re.M)


class Refused(Exception):
    """An input the script won't plan from; main prints its message and exits 2."""


class Usage(Exception):
    """Bad arguments; main prints the usage line and exits 1."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Usage(message)


def collapse(text):
    return re.sub(r"\s+", " ", text)


def parse_listing(text):
    """The listed jobs as (id, schedule, mode, prompt text, cut) in listing order."""
    if text.strip() == EMPTY_LISTING:
        return []
    jobs = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        found = LISTED.fullmatch(line.strip())
        if not found:
            raise Refused("listing line %d isn't a CronList line" % number)
        shown = collapse(found["prompt"])
        cut = shown.endswith(ELLIPSIS)
        shown = shown[: -len(ELLIPSIS)] if cut else shown.strip()
        if cut and len(shown) != VISIBLE:
            raise Refused("listing line %d is cut to %d characters, not %d" % (number, len(shown), VISIBLE))
        jobs.append((found["id"], collapse(found["schedule"]).strip(), found["mode"], shown, cut))
    return jobs


def parse_jobs(text):
    """The Claude jobs (a job with a Prompt: blockquote) as (number, cron or None, prompt) in the file's order."""
    parts = SECTION.split(text)
    jobs = []
    for number, body in zip(parts[1::2], parts[2::2]):
        head, found, rest = body.partition("\nPrompt:\n")
        if not found:
            continue
        quoted = []
        for line in rest.splitlines():
            if line.startswith(">"):
                quoted.append(line[1:].strip())
            elif quoted or line.strip():
                break
        cron = CRON_LINE.search(head)
        if cron:
            jobs.append((int(number), cron[1], collapse(" ".join(quoted))))
        elif "Schedule:" in head and "one-shot" in head:
            jobs.append((int(number), None, collapse(" ".join(quoted))))
        else:
            raise Refused("job %s has no Cron: line and no one-shot Schedule:" % number)
    return jobs


def next_run(now):
    """The first 06:00 or 18:00 strictly after now (a one-shot at the current minute would never fire)."""
    now = now.replace(second=0, microsecond=0)
    for day in (0, 1):
        for hour in RUN_HOURS:
            run = (now + datetime.timedelta(days=day)).replace(hour=hour, minute=0)
            if run > now:
                return run


def next_minute(now):
    """The next whole minute strictly after now."""
    return now.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)


# A one-shot job's rule is chosen by its number: (the time of its first run, whether a listed cron must equal it).
# Job 7's chain moves its minute with every run, so any listed minute is the job.
ONE_SHOT_RULES = {5: (next_run, True), 7: (next_minute, False)}


def one_shot_cron(run):
    return "%d %d %d %d *" % (run.minute, run.hour, run.day, run.month)


def normalize(schedule):
    """A listed schedule as a cron expression (`Every hour at :17` is `17 * * * *`); any other text as given."""
    hourly = HOURLY.fullmatch(schedule)
    if hourly:
        return "%d * * * *" % int(hourly[1])
    daily = DAILY.fullmatch(schedule)
    if daily:
        hour = int(daily[1]) % 12 + (12 if daily[3] == "PM" else 0)
        return "%d %d * * *" % (int(daily[2]), hour)
    return schedule


def stream_sentence(label):
    return "This session's stream label is `%s`." % label


class Expected:
    """One Claude job as the file defines it, at the injected clock and the given stream."""

    def __init__(self, number, cron, prompt, now, labels, stream):
        self.number = number
        self.one_shot = cron is None
        self.mode = "one-shot" if self.one_shot else "recurring"
        self.exact = True
        self.cron = cron
        if self.one_shot:
            if number not in ONE_SHOT_RULES:
                raise Refused("job %d is a one-shot with no rule" % number)
            rule, self.exact = ONE_SHOT_RULES[number]
            self.cron = one_shot_cron(rule(now))
        self.texts = [prompt]
        if TIME_PLACEHOLDER in prompt:
            self.texts = [prompt.replace(TIME_PLACEHOLDER, "%02d:00" % hour) for hour in RUN_HOURS]
            prompt = prompt.replace(TIME_PLACEHOLDER, "%02d:00" % next_run(now).hour)
        if STREAM_PLACEHOLDER in prompt:
            named = [stream] if stream else labels
            named_forms = ["%s %s" % (text, stream_sentence(label)) for text in self.texts for label in named]
            self.texts = named_forms if stream else self.texts + named_forms
            prompt = "%s %s" % (prompt, stream_sentence(stream)) if stream else prompt
        self.prompt = prompt

    def matches(self, shown, cut):
        if cut:
            return any(text.startswith(shown) for text in self.texts)
        return shown in self.texts

    def create(self, directory):
        name = "timer-plan-job%d.txt" % self.number
        line = "job %d create %s %s" % (self.number, self.cron, os.path.join(directory, name))
        return line + (" one-shot" if self.one_shot else ""), (os.path.join(directory, name), self.prompt)


def check_distinguishable(expected):
    """Refuse a jobs file whose jobs show the same first VISIBLE characters in a listing."""
    for index, first in enumerate(expected):
        for second in expected[index + 1 :]:
            if {t[:VISIBLE] for t in first.texts} & {t[:VISIBLE] for t in second.texts}:
                raise Refused("jobs %d and %d look the same in a listing" % (first.number, second.number))


def plan(listed, expected, directory):
    """The output lines and the prompt files to write, as (lines, [(path, prompt)])."""
    matched = {}
    undefined = []
    for job_id, schedule, mode, shown, cut in listed:
        found = next((e for e in expected if e.matches(shown, cut)), None)
        if found is None or found.number in matched:
            undefined.append("%s not defined" % job_id)
        else:
            matched[found.number] = (normalize(schedule), mode)
    lines, files = [], []
    for job in expected:
        if job.number not in matched:
            line, written = job.create(directory)
            lines.append(line)
            files.append(written)
            continue
        cron, mode = matched[job.number]
        if mode != job.mode:
            lines.append("job %d differs: %s %s != %s %s" % (job.number, cron, mode, job.cron, job.mode))
        elif cron == job.cron or not job.exact:
            lines.append("job %d present" % job.number)
        else:
            lines.append("job %d differs: %s != %s" % (job.number, cron, job.cron))
    return lines + undefined, files


def read(path, what):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as error:
        raise Refused("cannot read %s %s: %s" % (what, path, error.__class__.__name__))


def parse_args(args):
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    parser = Parser(add_help=False, usage=USAGE)
    parser.add_argument("listing")
    parser.add_argument("--stream")
    parser.add_argument("--now", type=lambda v: datetime.datetime.strptime(v, "%Y-%m-%dT%H:%M"))
    parser.add_argument("--jobs-file", default=os.path.join(root, ".claude", "scheduled-jobs.md"))
    parser.add_argument("--project-file", default=os.path.join(root, ".process", "project.json"))
    return parser.parse_args(args)


def main(args):
    try:
        options = parse_args(args)
    except Usage:
        print(USAGE, file=sys.stderr)
        return 1
    try:
        try:
            labels = json.loads(read(options.project_file, "project file"))["labels"]["stream"]
        except (ValueError, KeyError, TypeError):
            raise Refused("%s has no labels.stream list" % options.project_file)
        if options.stream is not None and options.stream not in labels:
            raise Refused("stream label %r isn't one of labels.stream in %s" % (options.stream, options.project_file))
        now = options.now or datetime.datetime.now()
        defined = parse_jobs(read(options.jobs_file, "jobs file"))
        check_distinguishable([Expected(n, c, p, now, labels, None) for n, c, p in defined])
        expected = [Expected(n, c, p, now, labels, options.stream) for n, c, p in defined]
        listing = os.path.abspath(options.listing)
        lines, files = plan(parse_listing(read(listing, "listing")), expected, os.path.dirname(listing))
    except Refused as refusal:
        print("timer-plan.sh: %s" % refusal, file=sys.stderr)
        return 2
    for path, prompt in files:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(prompt)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
