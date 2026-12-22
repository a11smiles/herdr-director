"""Evaluate explicit project schedules. Use the UTC slot for deduplication across hosts."""
import datetime
from zoneinfo import ZoneInfo


def _times(values, maximum):
    if not isinstance(values, list) or not values or any(
        type(v) is not int or not 0 <= v <= maximum for v in values
    ):
        raise ValueError("invalid job schedule")
    return values


def due(project, instant, *, schedules, train_enabled, session_timers=False):
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("timezone-aware instant required")
    local = instant.astimezone(ZoneInfo(schedules["timezone"]))
    utc = instant.astimezone(datetime.timezone.utc).replace(second=0, microsecond=0)
    active = {"train": train_enabled, "session-timers": session_timers}
    jobs = []
    for name, config in schedules["jobs"].items():
        if config["group"] not in active:
            raise ValueError("invalid job group")
        if "times" in config:
            matches = local.strftime("%H:%M") in config["times"]
        else:
            minutes = _times(config["minutes"], 59)
            hours = _times(config["hours"], 23) if "hours" in config else range(24)
            matches = local.minute in minutes and local.hour in hours
        if not active[config["group"]] or not matches:
            continue
        if local.fold and config.get("oncePerWallTime", False):
            continue
        jobs.append((name, f"{project}/{name}/{utc.isoformat()}"))
    return jobs


def latest_due(project, since, until, **options):
    """Match Director's one-day catch-up. Return the latest actual UTC slot per job."""
    if any(time.tzinfo is None or time.utcoffset() is None for time in (since, until)):
        raise ValueError("timezone-aware schedule window required")
    start, end = (time.astimezone(datetime.timezone.utc) for time in (since, until))
    if start > end:
        raise ValueError("invalid schedule window")
    minute = datetime.timedelta(minutes=1)
    start = max(start, end - datetime.timedelta(days=1))
    cursor = start.replace(second=0, microsecond=0) + minute
    latest = {}
    while cursor <= end:
        for job, slot in due(project, cursor, **options):
            latest[job] = (cursor, slot)
        cursor += minute
    return [(job, slot) for job, (_, slot) in sorted(latest.items(), key=lambda pair: pair[1])]


def next_due(project, job, after, *, horizon=datetime.timedelta(days=2), **options):
    """The first slot of `job` strictly after `after` under the same schedule `due` reads, as its UTC time, or None when
    the job is not due within the horizon."""
    cursor = after.astimezone(datetime.timezone.utc).replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    end = cursor + horizon
    while cursor <= end:
        if any(name == job for name, _ in due(project, cursor, **options)):
            return cursor
        cursor += datetime.timedelta(minutes=1)
    return None
