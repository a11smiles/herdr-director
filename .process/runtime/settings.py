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
    if not isinstance(project, dict):
        raise ValueError("project.json must be a JSON object")
    project = expand_qa(project)
    train = project.get("train")
    if isinstance(train, dict) and "buildRows" in train:
        names = train["buildRows"]
        if "buildCommands" in train or not isinstance(names, list) or not names:
            raise ValueError("train.buildRows requires a nonempty list instead of buildCommands")
        rows = [*project.get("gate", []), *project.get("matrix", [])]
        commands = []
        for name in names:
            matches = [row for row in rows if isinstance(row, dict) and row.get("id") == name]
            if not isinstance(name, str) or len(matches) != 1 or not matches[0].get("command") or matches[0].get("cwd"):
                raise ValueError(f"train.buildRows requires an unambiguous root command: {name!r}")
            commands.append(matches[0]["command"])
        train = {key: value for key, value in train.items() if key != "buildRows"}
        project = {**project, "train": {**train, "buildCommands": commands}}
    defaults = shared_settings()
    sandbox = project.get("sandbox")
    if isinstance(sandbox, dict) and "additionalWriteProtected" in sandbox:
        extra = sandbox["additionalWriteProtected"]
        if "writeProtected" in sandbox or not isinstance(extra, list) or not all(isinstance(p, str) and p for p in extra):
            raise ValueError("sandbox.additionalWriteProtected requires a list of additional paths")
        project = {**project, "sandbox": {**sandbox, "writeProtected": [*defaults["sandbox"]["writeProtected"], *extra]}}
        del project["sandbox"]["additionalWriteProtected"]
    else:
        defaults.pop("sandbox", None)
    if not isinstance(project.get("sqlPools"), dict) or "pools" not in project["sqlPools"]:
        defaults.pop("sqlPools", None)
    if "testSwitches" not in project:
        defaults.pop("testSwitches", None)
    kinds = defaults.pop("cleanupKinds", {})
    if isinstance(project.get("cleanup"), dict):
        project = {**project, "cleanup": cleanup_settings(project, kinds)}
    board = defaults.pop("boardPolicy")
    tracker = project.get("tracker")
    managed_board = isinstance(tracker, dict) and isinstance(tracker.get("statuses"), dict)
    defaults.pop("stageDefaults", None)
    defaults.pop("prMetadataPolicy", None)
    policies = project.get("enabledPolicies", [])
    for policy, section in (("loopUsage", "loops"), ("sessionState", "state"), ("legacyPlanRecovery", "legacyPlanDirectories")):
        if policy not in policies:
            defaults.pop(section, None)
    train = project.get("train")
    if not isinstance(train, dict) or "buildCommands" not in train:
        defaults["train"].pop("messages", None)
        defaults["train"].pop("generatedFiles", None)
    if not managed_board or not isinstance(train, dict) or "exemptionCheck" in train or "exemptionVerifier" in train:
        defaults["train"].pop("allowDeliveryExemptions", None)
    if not isinstance(train, dict) or train.get("allowDeliveryExemptions") is not True:
        defaults["train"].pop("exemptionCheck", None)
        defaults["train"].pop("exemptionVerifier", None)
    if "repository" not in project:
        defaults.pop("repository", None)
    if "baselineCompare" not in project and not managed_board:
        defaults.pop("baselineCompare", None)
    enabled_sections = set(project)
    if managed_board:
        enabled_sections.add("director")
    if "testAdmission" in policies:
        enabled_sections.add("testSuites")
    for section in {"tracker", "baselineBugs", "testSuites", "director"} - enabled_sections:
        defaults.pop(section, None)
    runs = project.get("heavyRuns")
    coaching = project.get("coaching")
    if "coaching" not in policies and not (isinstance(coaching, dict) and coaching.get("useSharedPolicy") is True):
        defaults.pop("coaching", None)
    if not isinstance(runs, dict) or not ("commands" in runs or "projectScript" in runs):
        defaults.pop("heavyRuns", None)
    mirrors = project.get("mirrors")
    placeholders = mirrors.get("placeholders") if isinstance(mirrors, dict) else None
    standard_mirrors = "instructionMirrors" in policies or isinstance(mirrors, dict) and mirrors.get("useSharedPolicy") is True
    if standard_mirrors:
        defaults["mirrors"]["placeholders"] = {"repository-slug": project["repository"]["slug"]}
    elif (not isinstance(placeholders, dict) or not isinstance(project.get("repository"), dict)
          or "repository-slug" not in placeholders or placeholders["repository-slug"] != project["repository"].get("slug")
          or set(mirrors) != {"placeholders"}):
        defaults.pop("mirrors", None)
    if "tracker" not in project:
        defaults.pop("labels", None)
        defaults.pop("codex", None)
        defaults["review"].pop("codeReviewer", None)
    effective = merge(defaults, project)
    if isinstance(runs, dict) and "loadCeiling" in runs:
        effective["heavyRuns"].setdefault("timeZone", effective["train"]["timeZone"])
    tracker = effective.get("tracker")
    if isinstance(tracker, dict) and isinstance(tracker.get("statuses"), dict):
        slug = (effective.get("repository") or {}).get("slug")
        if isinstance(slug, str) and "/" in slug:
            tracker.setdefault("owner", slug.split("/", 1)[0])
        options = tracker["statuses"]
        if set(options) - {"names"}:
            raise ValueError("unknown tracker.statuses override")
        names = options.get("names", {})
        known = {row["name"] for row in board["statuses"]}
        if (not isinstance(names, dict) or not set(names) <= known or
                not all(isinstance(name, str) and name.casefold() == key.casefold() for key, name in names.items())):
            raise ValueError("invalid tracker.statuses.names")
        statuses = []
        for row in board["statuses"]:
            status = {**row, "name": names.get(row["name"], row["name"])}
            statuses.append(status)
        if len({status["name"].casefold() for status in statuses}) != len(statuses):
            raise ValueError("tracker status names must be unique")
        tracker["statuses"] = statuses
        tracker.setdefault("openStatuses", [names.get(label, label) for label in board["openStatuses"]])
        for key in ("requirementSizing", "requirementCoverage"):
            tracker.setdefault(key, board[key])
        roles = dict(board["owners"])
        extra_roles = project.get("owners", {})
        if not isinstance(extra_roles, dict):
            raise ValueError("owners must map roles to duty descriptions")
        for role, duties in extra_roles.items():
            if not isinstance(duties, list) or not all(isinstance(duty, str) for duty in duties):
                raise ValueError("owners entries must contain duty descriptions")
            standard = roles.get(role, board["optionalOwners"].get(role, []))
            roles[role] = list(dict.fromkeys([*standard, *duties]))
        effective["owners"] = roles
    # Older projects explicitly used their stall threshold as the acknowledgment deadline.
    # A shared display/watchdog default must not opt other projects into that deadline.
    director = project.get("director")
    explicit = director.get("settings") if isinstance(director, dict) else None
    if isinstance(explicit, dict) and type(explicit.get("stallMinutes")) is int and explicit.get("acknowledgmentDeadlineSeconds") is None:
        effective["director"]["settings"]["acknowledgmentDeadlineSeconds"] = explicit["stallMinutes"] * 60
    return effective


def expand_qa(project):
    """Materialize repeated QA commands from the project's configured stream and package scripts."""
    stream = project.get("streamTests") or {}
    prefix = stream.get("command") if isinstance(stream, dict) else None
    store = project.get("offlinePnpmStore")
    matrix = project.get("matrix", [])
    if prefix is None and store is None and not (
        isinstance(matrix, list) and any(isinstance(row, dict) and "offlineScript" in row for row in matrix)
    ):
        return project
    if prefix is not None and not (isinstance(prefix, list) and prefix and all(isinstance(w, str) and w for w in prefix)):
        raise ValueError("streamTests.command must be a nonempty argv")
    if store is not None and not (isinstance(store, str) and store.startswith("/")):
        raise ValueError("offlinePnpmStore must be an absolute path")
    rows = []
    if not isinstance(matrix, list):
        raise ValueError("matrix must be a list")
    for row in matrix:
        if not isinstance(row, dict):
            raise ValueError("each matrix row must be an object")
        if "offlineScript" in row:
            if "command" in row or not isinstance(row["offlineScript"], str) or not row["offlineScript"]:
                raise ValueError("offlineScript must name a package script and replaces command")
            command = ["@process/scripts/pnpm-offline-check", row["offlineScript"]]
            if store is not None:
                command.append(store)
            row = {**row, "command": command}
            del row["offlineScript"]
        elif prefix and "stream" in row and "command" not in row:
            row = {**row, "heavy": row.get("heavy", True), "command": [*prefix, row["stream"]]}
        rows.append(row)
    result = {**project, "matrix": rows}
    runs = project.get("heavyRuns")
    if prefix and isinstance(runs, dict) and "additionalStreamCommands" in runs:
        extra = runs["additionalStreamCommands"]
        if not isinstance(extra, list) or not all(isinstance(w, str) and w for w in extra):
            raise ValueError("heavyRuns.additionalStreamCommands must list stream command arguments")
        if not isinstance(runs.get("commands"), list):
            raise ValueError("heavyRuns.commands must be an argv list")
        selectors = [row["stream"] for row in rows if "stream" in row] + extra
        result["heavyRuns"] = {**runs, "commands": [[*prefix, key] for key in selectors] + runs["commands"]}
        del result["heavyRuns"]["additionalStreamCommands"]
    return result


def cleanup_settings(project, shared_kinds):
    cleanup = dict(project["cleanup"])
    kinds = cleanup.get("kinds")
    if isinstance(kinds, dict):
        cleanup["kinds"] = {name: shared_kinds[name] if value == {"builtin": name} and name in shared_kinds
                            else value for name, value in kinds.items()}
    protect_pools = cleanup.pop("protectConfiguredPools", False)
    if not isinstance(protect_pools, bool):
        raise ValueError("cleanup.protectConfiguredPools must be boolean")
    if protect_pools:
        pools = project.get("sqlPools")
        if not isinstance(pools, dict) or not isinstance(pools.get("pools"), list) or not isinstance(pools.get("kinds"), list) or "reviewerPool" not in pools:
            raise ValueError("cleanup requires configured SQL pools and server kinds")
        names = [pools["reviewerPool"], *pools["pools"]]
        if not pools["kinds"] or any(not isinstance(name, str) or not name for name in [*names, *pools["kinds"]]):
            raise ValueError("cleanup requires named SQL pools and server kinds")
        pattern = pools.get("containerPattern")
        if not isinstance(pattern, str) or "<pool>" not in pattern or "<kind>" not in pattern:
            raise ValueError("cleanup requires both placeholders in sqlPools.containerPattern")
        protected = [pattern.replace("<pool>", pool).replace("<kind>", kind) for pool in names for kind in pools["kinds"]]
        cleanup["protected"] = [*cleanup.get("protected", []), *protected]
    return cleanup


def schedule_settings(project, slug=None):
    """The job schedules of a project's settings. With `slug`, the schedule the owner set in the automation window."""
    effective = project_settings(project)
    if slug:
        from .schedule_overrides import apply
        effective = apply(effective, slug)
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
