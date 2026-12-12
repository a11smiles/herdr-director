"""Director settings consumed by the shared resource admission checks."""
import importlib.util
import json
import os
import re
import stat

HERE = os.path.dirname(os.path.realpath(__file__))

class Failure(Exception):
    """Invalid settings or admission input."""

def load_heavy_lock():
    """heavy-lock.py beside this script, whose signals, settings folder, whole numbers and load-ceiling windows this
    script shares."""
    spec = importlib.util.spec_from_file_location("heavy_lock", os.path.join(HERE, "heavy-lock.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

HEAVY_LOCK = load_heavy_lock()

SETTINGS_FILE = "director.json"

READ_LIMIT = 1 << 20

READ_FLAGS = os.O_RDONLY | os.O_NONBLOCK

CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}\ud800-\udfff]")

SECRETS = (
    ("a GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("a credential", re.compile(r"(?i)\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S")),
    ("a JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")),
    ("an email address", re.compile(r"[^\s@<>()]+@[^\s@<>()]+\.[A-Za-z]{2,}")),
)

DEFAULTS = {"iteration": None, "openPrLimit": 3, "memoryFloorGiB": 8, "apiFloorPoints": 1000, "loadCeilings": [],
            "poolCount": 1, "reviewerPool": None, "archiveOnFinish": True, "adapter": "herdr",
            "stallMinutes": 30, "stallCheckMinutes": 15, "sessionCap": 3,
            "holdExistingBacklog": False}

SHARED = {"loadCeilings": ("heavyRuns", "loadCeilings"), "poolCount": ("sqlPools", "poolCount"),
          "reviewerPool": ("sqlPools", "reviewerPool")}

def not_json(word):
    """json.loads' NaN, Infinity and -Infinity, which aren't JSON: refused as a ValueError."""
    raise ValueError(word)

def read_json(path, what):
    """The JSON value in the ordinary file `path`; a Failure naming `what` and `path` when it can't be read."""
    try:
        with os.fdopen(os.open(path, READ_FLAGS), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Failure("%s %s is not an ordinary file" % (what, path))
            data = f.read(READ_LIMIT + 1)
    except OSError as error:
        raise Failure("%s %s can't be read: %s" % (what, path, error.strerror))
    if len(data) > READ_LIMIT:
        raise Failure("%s %s is over %d bytes" % (what, path, READ_LIMIT))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Failure("%s %s is not UTF-8" % (what, path))
    try:
        return json.loads(text, parse_constant=not_json)
    except ValueError:
        raise Failure("%s %s is not JSON" % (what, path))
    except RecursionError:
        raise Failure("%s %s nests too deeply" % (what, path))

whole = HEAVY_LOCK.whole

def number(value, least):
    """Whether `value` is a number (never a bool) of at least `least`."""
    return type(value) in (int, float) and value >= least

MOST_STALL_MINUTES = 7 * 24 * 60

MOST_CHECK_MINUTES = 24 * 60

RULES = {
    "iteration": (lambda value: value is None or (isinstance(value, str) and value.strip() != ""),
                  "iteration must be null or text"),
    "openPrLimit": (lambda value: whole(value, 1), "openPrLimit must be a whole number of at least 1"),
    "memoryFloorGiB": (lambda value: number(value, 0), "memoryFloorGiB must be a number of at least 0"),
    "apiFloorPoints": (lambda value: whole(value, 0), "apiFloorPoints must be a whole number of at least 0"),
    "loadCeilings": (lambda value: isinstance(value, list), "loadCeilings must be a list of windows"),
    "poolCount": (lambda value: whole(value, 1), "poolCount must be a whole number of at least 1"),
    "reviewerPool": (lambda value: value is None or (isinstance(value, str) and value.strip() != ""),
                     "reviewerPool must be null or text"),
    "archiveOnFinish": (lambda value: isinstance(value, bool), "archiveOnFinish must be true or false"),
    "adapter": (lambda value: value == "herdr", "adapter must be herdr"),
    "stallMinutes": (lambda value: whole(value, 1) and value <= MOST_STALL_MINUTES,
                     "stallMinutes must be a whole number from 1 to %d" % MOST_STALL_MINUTES),
    "stallCheckMinutes": (lambda value: whole(value, 1) and value <= MOST_CHECK_MINUTES,
                          "stallCheckMinutes must be a whole number from 1 to %d" % MOST_CHECK_MINUTES),
    "sessionCap": (lambda value: whole(value, 1), "sessionCap must be a whole number of at least 1"),
    "holdExistingBacklog": (lambda value: isinstance(value, bool), "holdExistingBacklog must be true or false"),
    "acknowledgmentDeadlineSeconds": (lambda value: whole(value, 1), "acknowledgmentDeadlineSeconds must be a positive whole number"),
}

def check_settings(values, where):
    """A Failure naming `where` and the first key of `values` that isn't a setting or breaks its rule; each
    loadCeilings window is checked by heavy-lock's check_window."""
    if not isinstance(values, dict):
        raise Failure("%s is not a JSON object" % where)
    for key, value in values.items():
        if key not in RULES:
            raise Failure("%s: %s is not a Director setting" % (where, key))
        accepted, rule = RULES[key]
        if not accepted(value):
            raise Failure("%s: %s" % (where, rule))
        if key == "loadCeilings":
            for window in value:
                reason = HEAVY_LOCK.check_window(window, "")
                if reason:
                    raise Failure("%s: %s" % (where, reason))

def settings_folder(folder):
    """The Director's settings folder: `folder`, else heavy-lock's; a Failure unless absolute."""
    if folder is None:
        folder = (os.environ.get(HEAVY_LOCK.SETTINGS_FOLDER_VARIABLE)
                  or os.path.expanduser(HEAVY_LOCK.SETTINGS_FOLDER))
    if not os.path.isabs(folder):
        raise Failure("the Director's settings folder %s is not an absolute path" % folder)
    return folder

def read_settings(project, folder=None):
    """DEFAULTS, then project.json's own keys (SHARED), then its director.settings, then the settings file, read again
    at every call."""
    found = read_json(project, "project.json")
    if not isinstance(found, dict):
        raise Failure("project.json %s is not a JSON object" % project)
    settings = dict(DEFAULTS)
    shared = os.path.join(HERE, "..", "config.json")
    if os.path.isfile(shared):
        machine = read_json(shared, "shared config.json")["director"]["settings"]
        check_settings(machine, "shared director.settings")
        settings.update(machine)
    for setting, (section, key) in SHARED.items():
        values = found.get(section) or {}
        if isinstance(values, dict) and key in values:
            check_settings({setting: values[key]}, "project.json %s" % section)
            settings[setting] = values[key]
    documented = (found.get("director") or {}).get("settings", {})
    check_settings(documented, "project.json director.settings")
    settings.update(documented)
    path = os.path.join(settings_folder(folder), SETTINGS_FILE)
    if os.path.exists(path):  # a missing file or a broken link leaves the project's values
        local = read_json(path, "settings file")
        check_settings(local, "settings file %s" % path)
        settings.update(local)
    return settings
