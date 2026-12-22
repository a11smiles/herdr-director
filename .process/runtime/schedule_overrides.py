"""The schedule the owner sets for a managed job in Herdr's automation window.

The process runs each managed job from the schedule it holds for the project: the shared defaults, the project's own
settings, and (this module) what the owner has since set in the window. The window's row carries a cron expression. The
owner's edit of it is read on every scheduler tick, checked, and kept in a file the process owns (outside the project
checkout), so it survives every later registration and is read by every reader of the project's settings.

A promotion time that the owner removes is kept until its next slot has passed: a draft train may be open for it (its
branch is named for that slot), and it is promoted at its own slot, so no train is stranded. Only that slot is kept."""
import datetime
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

KEEP = datetime.timedelta(hours=3)  # a removed promotion time stays until 3 hours after its next slot


def directory():
    return Path(os.environ.get("PROCESS_SCHEDULE_DIR") or Path.home() / ".process" / "state" / "schedules")


def path_of(slug):
    return directory() / (slug.replace("/", "__") + ".json")


def load(slug):
    """What the owner has set for this project: {} when nothing, or when the file cannot be read."""
    try:
        data = json.loads(path_of(slug).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(slug, data):
    directory().mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=directory(), delete=False, suffix=".tmp") as out:
        json.dump(data, out, indent=2, sort_keys=True)
        out.write("\n")
    os.replace(out.name, path_of(slug))


def _utc(value):
    return value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)


def kept_times(data, now):
    """The promotion times the owner removed whose last slot has not yet passed."""
    kept = []
    for text, until in (data.get("retiring") or {}).items():
        try:
            if _utc(datetime.datetime.fromisoformat(until)) > now:
                kept.append(text)
        except (TypeError, ValueError):
            continue
    return kept


def apply(effective, slug, now=None):
    """The project's settings with the owner's schedule in them. `effective` is `project_settings` of the project; it is
    returned unchanged when the owner has set nothing."""
    data = load(slug)
    if not data:
        return effective
    now = _utc(now or datetime.datetime.now(datetime.timezone.utc))
    result = {**effective}
    jobs = data.get("jobs")
    if isinstance(jobs, dict) and isinstance(effective.get("schedules"), dict):
        table = {name: dict(row) for name, row in effective["schedules"]["jobs"].items()}
        for name, row in jobs.items():
            if name in table and isinstance(row, dict) and isinstance(row.get("minutes"), list):
                table[name]["minutes"] = row["minutes"]
                if isinstance(row.get("hours"), list):
                    table[name]["hours"] = row["hours"]
        result["schedules"] = {**effective["schedules"], "jobs": table}
    times = data.get("promotions")
    if isinstance(times, list) and times and isinstance(effective.get("train"), dict):
        result["train"] = {**effective["train"], "promotions": sorted({*times, *kept_times(data, now)})}
    return result


# ---------- the row's cron ----------

def _field(text, low, high, name):
    values = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, raw = part.split("/", 1)
            if not re.fullmatch(r"[1-9][0-9]*", raw):
                raise ValueError(f"the {name} step {raw!r} is not a number")
            step = int(raw)
        if part == "*":
            start, stop = low, high
        else:
            match = re.fullmatch(r"([0-9]+)(?:-([0-9]+))?", part)
            if not match:
                raise ValueError(f"the {name} field {text!r} is not a list of numbers and ranges")
            start = int(match[1])
            stop = int(match[2]) if match[2] else start if step == 1 else high
        if not low <= start <= stop <= high:
            raise ValueError(f"the {name} must be between {low} and {high}")
        values.update(range(start, stop + 1, step))
    return sorted(values)


def parse_cron(cron, *, promotion=False):
    """(minutes, hours or None for every hour) of a cron the process can run, or ValueError saying what it cannot."""
    if not isinstance(cron, str) or len(cron.split()) != 5:
        raise ValueError("a schedule is five cron fields: minute hour day month weekday")
    minute, hour, day, month, weekday = cron.split()
    if (day, month, weekday) != ("*", "*", "*"):
        raise ValueError("the process runs its jobs every day: leave day, month and weekday as *")
    if minute == "*":
        raise ValueError("a job needs explicit minutes, not every minute")
    minutes = _field(minute, 0, 59, "minute")
    if promotion:
        if "*" in hour or "/" in hour or "*" in minute or "/" in minute:
            raise ValueError("a promotion needs explicit times: list its hours and minutes, e.g. 30 1,13 * * *")
        hours = _field(hour, 0, 23, "hour")
        if len(hours) * len(minutes) > 24:
            raise ValueError("a promotion has at most 24 times a day")
        return minutes, hours
    hours = _field(hour, 0, 23, "hour")
    return minutes, (None if hours == list(range(24)) else hours)


def _text(values, low, high):
    if values == list(range(low, high + 1)):
        return "*"
    parts, run = [], []
    for value in [*values, None]:
        if run and (value is None or value != run[-1] + 1):
            parts.append(f"{run[0]}-{run[-1]}" if len(run) >= 3 else ",".join(map(str, run)))
            run = []
        if value is not None:
            run.append(value)
    return ",".join(parts)


def row_schedule(slot):
    """The schedule a row shows for one job's settings (`schedule_settings(...)["jobs"][job]`)."""
    times = slot.get("times")
    minutes = sorted({int(t[3:]) for t in times}) if times else slot["minutes"]
    hours = sorted({int(t[:2]) for t in times}) if times else slot.get("hours", list(range(24)))
    schedule = {"cron": f"{_text(minutes, 0, 59)} {_text(hours, 0, 23)} * * *"}
    if times:
        schedule["times"] = times
    return schedule


def describe(slot):
    return row_schedule(slot)["cron"] + (" (" + ", ".join(slot["times"]) + ")" if slot.get("times") else "")


def _slot_of(job, effective):
    return effective["schedules"]["jobs"][job]


def reconcile(slug, effective, edits, *, now=None, log=None):
    """Take the owner's edits. `effective` is the project's settings with the owner's earlier schedule in them
    (`apply`); `edits` maps job -> the cron the owner typed in the window. Returns job -> None for an edit taken or
    unchanged, or the one line that says why it was refused. Nothing but the owner-schedule file is written."""
    log = log or (lambda line: print(line, file=sys.stderr, flush=True))
    now = _utc(now or datetime.datetime.now(datetime.timezone.utc))
    from .settings import schedule_settings
    data = load(slug)
    answers = {}
    # `schedule_settings` of the effective settings: promotions get their times.
    current = schedule_settings(effective)["jobs"]
    zone = ZoneInfo(effective["train"]["timeZone"])
    for job, cron in edits.items():
        if job not in current:
            answers[job] = f"{job} is not a job of this project"
            continue
        promotion = job == "train-promotion"
        try:
            minutes, hours = parse_cron(cron, promotion=promotion)
        except ValueError as error:
            answers[job] = f"not applied: {error}"
            continue
        before = describe(current[job])
        if promotion:
            times = sorted(f"{h:02d}:{m:02d}" for h in hours for m in minutes)
            kept = kept_times(data, now)
            old = sorted(t for t in current[job].get("times") or [] if t not in kept)
            if times == old:
                answers[job] = None
                continue
            retiring = {t: until for t, until in (data.get("retiring") or {}).items() if t not in times}
            for text in set(old) - set(times):
                hour, minute = text.split(":")
                local = now.astimezone(zone)
                at = local.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
                if at <= local:
                    at += datetime.timedelta(days=1)
                retiring[text] = (at.astimezone(datetime.timezone.utc) + KEEP).isoformat()
            data["promotions"] = times
            data["retiring"] = retiring
            after = ", ".join(times)
            before = ", ".join(old)
        else:
            full = list(range(24)) if hours is None else hours
            if minutes == current[job]["minutes"] and full == current[job].get("hours", list(range(24))):
                answers[job] = None
                continue
            data.setdefault("jobs", {})[job] = {"minutes": minutes, "hours": full}
            after = _text(minutes, 0, 59) + " " + _text(full, 0, 23)
            before = _text(current[job]["minutes"], 0, 59) + " " + _text(current[job].get("hours", list(range(24))), 0, 23)
        save(slug, data)
        log(f"Schedule of {job} changed by the owner in the automation window: {before} → {after}")
        answers[job] = None
    return answers


def retiring_note(slug, now=None):
    """The words that tell the owner a removed promotion time still has one slot to come, or None."""
    data = load(slug)
    kept = kept_times(data, _utc(now or datetime.datetime.now(datetime.timezone.utc)))
    if not kept:
        return None
    return ("The " + ", ".join(sorted(kept)) + " promotion is kept once more so that a train open for it is promoted; "
            "it is not scheduled after that.")
