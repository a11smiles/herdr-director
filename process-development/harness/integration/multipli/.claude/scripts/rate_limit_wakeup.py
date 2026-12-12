"""Recover a GitHub gate refusal using the worker's existing assignment.

Usage: rate-limit-wakeup.sh [--at-start] [--bucket rest|graphql] <line-file>
The last gate line supplies its bucket and local reset time. Date it from the file's
mtime. With --at-start print the observed time and exit without submitting a hold.
Otherwise wait for the project broker's release of this worker, then resume the
refused operation. With an unknown reset print the single recovery read for that bucket.

Exit 0 on release or successful observation, 1 on worker failure, 2 for bad input
and 3 for a missing reset time with a known bucket.
"""
import collections
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

Gate = collections.namedtuple("Gate", "bucket line clock zone")


class ZoneMismatch(ValueError):
    """The gate's zone abbreviation names no local time of this reader's zone, so its clock can't be read here."""

USAGE = "usage: rate-limit-wakeup.sh [--at-start] [--bucket rest|graphql] <line-file>"
GATE_LINE = re.compile(r"gh-gate: GitHub (rest|graphql) .+ until (\d\d:\d\d:\d\d) (\S+); retry then\.")
RECOVERY_READS = {"graphql": "gh issue list --limit 1", "rest": "gh api user"}
MINUTE = datetime.timedelta(minutes=1)


def now():
    """The local time, aware."""
    return datetime.datetime.now().astimezone()


def parse(text):
    """The last gate refusal line in text as a Gate(bucket, line, clock, zone), or None when there is none."""
    found = None
    for line in text.splitlines():
        match = GATE_LINE.fullmatch(line.strip())
        if match:
            found = Gate(match.group(1), line.strip(), match.group(2), match.group(3))
    return found


def later(moment, delta):
    """moment plus delta, in the local zone so a change of offset is followed."""
    return (moment + delta).astimezone()


def local_instants(clock, day):
    """The local instants at which the wall clock on day shows clock: two in the repeated hour at the daylight-saving
    fallback (first pass, then second), one otherwise."""
    hour, minute, second = (int(part) for part in clock.split(":"))
    naive = datetime.datetime.combine(day, datetime.time(hour, minute, second))
    return {naive.replace(fold=fold).astimezone() for fold in (0, 1)}


def off_half_hour(wake):
    """wake, or one minute later when it lands on :00 or :30."""
    return later(wake, MINUTE) if wake.minute in (0, 30) else wake


def passes(wake):
    """The local instants at which the wall clock shows wake's time: two in the repeated hour at the fallback."""
    naive = wake.replace(tzinfo=None)
    return {naive.replace(fold=fold).astimezone() for fold in (0, 1)}


def earliest_pass(wake):
    return min(passes(wake))


def wake_time(clock, current, zone=None, captured=None):
    """(the wake-up as an aware local datetime, whether the gate time had already passed). The gate's HH:MM:SS is local
    time on the day, of yesterday, today and tomorrow of captured (when the line was saved, default current), that is
    nearest to captured; when zone, the abbreviation the gate printed, names one pass of a repeated hour, only that
    pass counts. The wake-up is the later of that and current, rounded up to the minute and moved one minute on when
    it lands on :00 or :30. A cron pins no zone, so when its wall-clock minute occurs twice, the wake-up is the second
    pass and the earlier pass is still ahead, the wake-up moves to the first minute after the repeated hour (then the
    :00 and :30 rule again)."""
    captured = captured or current
    candidates = [instant for offset in (-1, 0, 1)
                  for instant in local_instants(clock, captured.date() + datetime.timedelta(days=offset))]
    named = [instant for instant in candidates if instant.tzname() == zone]
    if zone is not None and not named:
        raise ZoneMismatch(zone)
    held = min(named or candidates, key=lambda candidate: abs(candidate - captured))
    wake = max(held, current)
    if wake.second or wake.microsecond:
        wake = later(wake.replace(second=0, microsecond=0), MINUTE)
    wake = off_half_hour(wake)
    if current <= earliest_pass(wake) < wake:
        while len(passes(wake)) == 2:
            wake = later(wake, MINUTE)
        wake = off_half_hour(wake)
    return wake, held < current




def when(wake):
    return "%s %s on %s" % (wake.strftime("%H:%M"), wake.tzname(), wake.date().isoformat())


def wait_for_release(bucket, wake):
    grant = Path(os.environ.get("PROCESS_WORKER_GRANT", "/run/process-grant"))
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as report:
        json.dump({"bucket": bucket, "wakeAt": int(wake.timestamp())}, report)
        report.flush()
        result = subprocess.run([grant/"process-worker", "rate-limit", report.name], check=False)
    return 0 if result.returncode == 0 else 1


def options(argv):
    """(at_start, bucket or None, file), or None for a call this script can't act on."""
    at_start, bucket, files, index = False, None, [], 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--at-start":
            at_start = True
        elif arg == "--bucket" and index + 1 < len(argv) and argv[index + 1] in RECOVERY_READS:
            bucket, index = argv[index + 1], index + 1
        elif arg.startswith("-"):
            return None
        else:
            files.append(arg)
        index += 1
    return (at_start, bucket, files[0]) if len(files) == 1 else None


def main(argv):
    parsed = options(argv)
    if parsed is None:
        sys.stderr.write(USAGE + "\n")
        return 2
    at_start, bucket, path = parsed
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError as error:
        sys.stderr.write("can't read %s: %s\n" % (path, error.strerror or error))
        return 2
    gate = parse(text)
    if gate is None and bucket is None:
        sys.stderr.write("no gate line in %s: name the refused command's bucket with --bucket rest|graphql\n" % path)
        return 2
    if gate is None:
        sys.stdout.write("no gate time in %s: make the single recovery read for GitHub %s: %s, "
                         "then run this script on its refusal line\n" % (path, bucket, RECOVERY_READS[bucket]))
        return 3
    saved = datetime.datetime.fromtimestamp(os.stat(path).st_mtime).astimezone()
    current = now()
    try:
        wake, passed = wake_time(gate.clock, current, gate.zone, saved)
    except ZoneMismatch:
        sys.stderr.write("gate zone %s isn't this reader's zone %s: run this script in the gate's zone (TZ set to it)\n"
                         % (gate.zone, current.tzname()))
        return 2
    held = ("gate time passed, was %s %s" if passed else "gate time %s %s") % (gate.clock, gate.zone)
    print("wake-up: %s (%s, GitHub %s)" % (when(wake), held, gate.bucket), flush=True)
    if at_start:
        return 0
    # Replaying the same capture after the deadline must recover the same journal entry.
    deadline, _ = wake_time(gate.clock, saved, gate.zone, saved)
    try:
        return wait_for_release(gate.bucket, deadline)
    except OSError as error:
        sys.stderr.write("worker rate-limit handoff failed: %s\n" % error)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
