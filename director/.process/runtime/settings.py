"""Resolve shared process settings and per-project overrides."""
import json
from pathlib import Path


def installed_program(role):
    names = {"planRecord": "plan_review.py", "startTask": "set-status.sh", "setStatus": "set-status.sh",
             "openPr": "open-pr.sh", "state": "state.sh", "newIssue": "new-issue.sh", "editIssue": "edit-issue.sh"}
    return Path(__file__).resolve().parents[1] / "scripts" / names[role]


def shared_settings():
    return json.loads((Path(__file__).resolve().parents[1] / "config.json").read_bytes())


def merge(defaults, overrides):
    if not isinstance(defaults, dict) or not isinstance(overrides, dict):
        return overrides
    return {**defaults, **{key: merge(defaults.get(key), value) for key, value in overrides.items()}}


def project_settings(project):
    defaults = shared_settings()
    if "baselineCompare" not in project:
        defaults.pop("baselineCompare", None)
    for section in ("tracker", "baselineBugs", "testSuites", "director"):
        if section not in project:
            defaults.pop(section, None)
    runs = project.get("heavyRuns")
    coaching = project.get("coaching")
    if not isinstance(coaching, dict) or coaching.get("useSharedPolicy") is not True:
        defaults.pop("coaching", None)
    if not isinstance(runs, dict) or not ("commands" in runs or "projectScript" in runs):
        defaults.pop("heavyRuns", None)
    mirrors = project.get("mirrors")
    placeholders = mirrors.get("placeholders") if isinstance(mirrors, dict) else None
    standard_mirrors = isinstance(mirrors, dict) and mirrors.get("useSharedPolicy") is True
    if standard_mirrors:
        defaults["mirrors"]["placeholders"] = {"repository-slug": project["repository"]["slug"]}
    elif not isinstance(placeholders, dict) or "repository-slug" not in placeholders:
        defaults.pop("mirrors", None)
    if "tracker" not in project:
        defaults.pop("labels", None)
        defaults.pop("codex", None)
        defaults["review"].pop("codeReviewer", None)
    effective = merge(defaults, project)
    # Older projects explicitly used their stall threshold as the acknowledgment deadline.
    # A shared display/watchdog default must not opt other projects into that deadline.
    director = project.get("director")
    explicit = director.get("settings") if isinstance(director, dict) else None
    if isinstance(explicit, dict) and type(explicit.get("stallMinutes")) is int and explicit.get("acknowledgmentDeadlineSeconds") is None:
        effective["director"]["settings"]["acknowledgmentDeadlineSeconds"] = explicit["stallMinutes"] * 60
    return effective


def schedule_settings(project):
    effective = project_settings(project)
    schedules = effective["schedules"]
    schedules.setdefault("timezone", effective["train"]["timeZone"])
    promotion = schedules["jobs"]["train-promotion"]
    if "minutes" not in promotion:
        promotion["times"] = effective["train"]["promotions"]
    return schedules


def overrides(defaults, values):
    """Drop redundant dictionary entries. Explicit non-dictionary values replace their defaults."""
    result = {}
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(defaults.get(key), dict):
            value = overrides(defaults[key], value)
            if not value:
                continue
        elif key in defaults and value == defaults[key]:
            continue
        result[key] = value
    return result


def migrate_schedules(config, old):
    defaults = shared_settings()
    jobs = dict(old.get("jobs", {}))
    train = dict(config.get("train", {}))
    if "timezone" in old:
        if "timeZone" in train and train["timeZone"] != old["timezone"]:
            raise ValueError("train and scheduler time zones differ")
        train["timeZone"] = old["timezone"]
    promotion = dict(jobs.get("train-promotion", {}))
    if "minutes" in promotion:
        times = sorted(f"{h:02d}:{m:02d}" for h in promotion.pop("hours", range(24))
                       for m in promotion["minutes"])
        del promotion["minutes"]
        if "promotions" in train and sorted(train["promotions"]) != times:
            raise ValueError("train and scheduler promotion times differ")
        train["promotions"] = times
        jobs["train-promotion"] = promotion
    # Only migrate timing fields here. Other train settings may have legacy direct readers.
    for key in ("timeZone", "promotions"):
        if train.get(key) == defaults["train"][key]:
            train.pop(key, None)
    if train:
        config["train"] = train
    else:
        config.pop("train", None)
    schedule = overrides(defaults["schedules"], {"jobs": jobs})
    if schedule:
        config["schedules"] = schedule
    else:
        config.pop("schedules", None)
