"""How many open Requirements and open Tasks an iteration may hold when an agent files work into it.

Two limits, both per project and both counting open work only (new_issue.py counts; this module only says what the
limits are): `tracker.iterationRequirementCap` (open Requirements and Bugs; a Bug counts as a Requirement) and
`tracker.iterationTaskCap` (open Tasks). A limit comes from, in this order:

1. the project's own `.process/project.json` (`tracker.<key>`), when it names the key;
2. the owner's broker configuration on this machine (the JSON under ~/.process/brokers/<id>.json, whose id is the
   SHA-256 of the project's slug), under `"tracker": {"iterationRequirementCap": N, "iterationTaskCap": N}`, which only
   the owner of the machine can write. A serving broker hands the same values to everything it starts in the
   environment variable PROCESS_ITERATION_LIMITS, so a helper that cannot read the file (a worker, a job, a script
   run from a worktree) places by the same numbers; the variable wins over the file when both exist;
3. the kit's default in config.json (`tracker`).

The same sources and the same hand-down also carry one more per-project setting, `tracker.featureBlockers`
("order", "planned" or "all"; kit default "order"): whether a Feature that is blocked by an unfinished Feature holds
back the Tasks beneath it (runtime/ancestor_blockers). A broker puts it in the same PROCESS_ITERATION_LIMITS text.

The limits bind what an agent files; the product owner may place more by hand, and an existing Requirement is never
split. The module reads only the standard library and no sibling, so scripts load it by its path."""
import hashlib
import json
import os
from pathlib import Path

REQUIREMENTS = "iterationRequirementCap"
TASKS = "iterationTaskCap"
KEYS = (REQUIREMENTS, TASKS)
ENVIRONMENT = "PROCESS_ITERATION_LIMITS"
FEATURE_BLOCKERS = "featureBlockers"
FEATURE_MODES = ("order", "planned", "all")


class LimitError(ValueError):
    """A limit that cannot be used; `reason` is the process's own wording of it, said as it stands."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def whole(value):
    """The int a number with no fractional part is (a boolean never), or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return int(value) if isinstance(value, float) and value.is_integer() else None


def owner_limits(tracker, where):
    """{key: integer of at least 1} for each limit a `tracker` section names; any other key is ignored and a wrong
    value is a ValueError naming the key and `where`."""
    found = {}
    for key in KEYS:
        if isinstance(tracker, dict) and key in tracker:
            value = whole(tracker[key])
            if value is None or value < 1:
                raise LimitError("tracker.%s is %r in %s: it must be an integer of at least 1" % (key, tracker[key], where))
            found[key] = value
    if isinstance(tracker, dict) and FEATURE_BLOCKERS in tracker:
        found[FEATURE_BLOCKERS] = feature_mode_value(tracker[FEATURE_BLOCKERS], where)
    return found


def feature_mode_value(value, where):
    """`value` when it names a Feature blocker mode; else a LimitError naming `where`."""
    if value not in FEATURE_MODES or not isinstance(value, str):
        raise LimitError("tracker.%s is %r in %s: it must be one of %s" % (FEATURE_BLOCKERS, value, where, ", ".join(FEATURE_MODES)))
    return value


def broker_limits(cfg):
    """The limits the owner's broker configuration `cfg` names."""
    return owner_limits((cfg or {}).get("tracker"), "the broker configuration")


def environment_value(cfg):
    """The text a broker puts in PROCESS_ITERATION_LIMITS for what it starts, or None when its configuration names no
    limit."""
    found = broker_limits(cfg)
    return json.dumps(found, sort_keys=True, separators=(",", ":")) if found else None


def from_environment(environ=None):
    """The limits the environment variable holds ({} when unset); text that is not a JSON object of valid limits is a
    ValueError."""
    text = (os.environ if environ is None else environ).get(ENVIRONMENT)
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        raise LimitError("%s is not JSON" % ENVIRONMENT) from None
    if not isinstance(value, dict):
        raise LimitError("%s is not a JSON object" % ENVIRONMENT)
    return owner_limits(value, ENVIRONMENT)


def broker_file(slug, home=None):
    """The broker configuration file of the project `slug` under the process home of `home` (default: this user's)."""
    base = Path(home) if home is not None else Path(os.path.expanduser("~"))
    return base / ".process" / "brokers" / (hashlib.sha256(slug.encode()).hexdigest() + ".json")


def from_file(slug, home=None):
    """The limits of the project's broker configuration file; none when this machine has no such file."""
    path = broker_file(slug, home)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise LimitError("cannot read the broker configuration %s: %s" % (path.name, error.strerror or "unreadable")) from None
    try:
        return broker_limits(json.loads(text))
    except LimitError as error:
        raise LimitError("broker configuration %s: %s" % (path.name, error.reason)) from None
    except ValueError:
        raise LimitError("broker configuration %s is not JSON" % path.name) from None


def machine_limits(slug, environ=None, home=None):
    """What the owner's machine says: the environment variable when a broker passed it, else the configuration file."""
    passed = from_environment(environ)
    return passed if passed else from_file(slug, home)


def resolve(project_tracker, machine, kit_tracker):
    """{REQUIREMENTS: n, TASKS: n}: the project's own value, else the machine's, else the kit's default. Each argument
    is a mapping of limits (the project's is its raw `tracker` section); a key none of them names is a KeyError."""
    own = project_tracker if isinstance(project_tracker, dict) else {}
    return {key: own[key] if key in own else machine[key] if key in machine else kit_tracker[key] for key in KEYS}


def kit_defaults(kit=None):
    """The kit's limits from its config.json."""
    root = Path(kit) if kit is not None else Path(__file__).resolve().parents[1]
    found = owner_limits(json.loads((root / "config.json").read_text(encoding="utf-8")).get("tracker"), "config.json")
    return {key: found[key] for key in KEYS if key in found}


def for_project(binding, environ=None, home=None):
    """{REQUIREMENTS: n, TASKS: n} for a registered project `binding` (runtime/config.project_binding): the project
    file's own value, else the machine's, else the kit's default, which the binding's effective settings already
    hold when the file names no value. A value of the project's is returned as written (its caller refuses a wrong
    one); the machine's are checked here."""
    effective = binding["project"].get("tracker") or {}
    raw = {}
    if binding.get("root"):
        try:
            raw = json.loads((Path(binding["root"]) / ".process/project.json").read_text(encoding="utf-8")).get("tracker") or {}
        except (OSError, ValueError, AttributeError):
            raw = {}
    kit = kit_defaults()
    return resolve(raw, machine_limits(binding["slug"], environ, home), {key: effective.get(key, kit[key]) for key in KEYS})


def furthest(titles, rank):
    """The latest of the iteration titles by rank(title), None among them ignored; None when there is none. This is
    the Feature step of new-issue (a Feature's iteration is its furthest Requirement's) in one place: new_issue.py
    and the rebalance both decide it here."""
    return max((title for title in titles if title is not None), key=rank, default=None)


def feature_mode(binding, environ=None, home=None):
    """The Feature blocker mode of a registered project `binding`: the project file's own `tracker.featureBlockers`,
    else the owner's machine (the environment variable a broker passed, else its configuration file), else the kit's
    default ("order")."""
    raw = {}
    if binding.get("root"):
        try:
            raw = json.loads((Path(binding["root"]) / ".process/project.json").read_text(encoding="utf-8")).get("tracker") or {}
        except (OSError, ValueError, AttributeError):
            raw = {}
    if isinstance(raw, dict) and FEATURE_BLOCKERS in raw:
        return feature_mode_value(raw[FEATURE_BLOCKERS], "the project file")
    machine = machine_limits(binding["slug"], environ, home)
    if FEATURE_BLOCKERS in machine:
        return machine[FEATURE_BLOCKERS]
    kit = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8")).get("tracker") or {}
    return feature_mode_value(kit.get(FEATURE_BLOCKERS, "order"), "config.json")
