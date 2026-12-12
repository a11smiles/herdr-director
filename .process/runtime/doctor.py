"""Plain-words check of whether typing `start` will work for one project on this machine."""
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

from .config import broker_config, private_configuration, project_binding
from .dispatch import Refused

TOOLS = (("hc", "Herdr Core, which opens sessions and tabs"), ("herdr-app", "the Herdr desktop command"),
         ("gh", "the GitHub command line, which reads the backlog"), ("git", "git"),
         ("ssh-keygen", "ssh-keygen, which signs the journal"), ("docker", "Docker, which runs the workers"))


def _line(ok, what, fix=""):
    return dict(ok=ok, what=what, fix="" if ok else fix)


def _tools():
    rows = []
    for name, purpose in TOOLS:
        rows.append(_line(bool(shutil.which(name)), "%s is on PATH (%s)" % (name, purpose),
                          "install %s or add it to PATH for the broker and for Herdr sessions" % name))
    return rows


def _gh_login(run):
    try:
        done = run(["gh", "auth", "status"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        return [_line(done.returncode == 0, "gh is signed in to GitHub", "run: gh auth login")]
    except (OSError, subprocess.SubprocessError):
        return [_line(False, "gh is signed in to GitHub", "install gh, then run: gh auth login")]


def _start_helper(home_app):
    helper = Path(home_app) / "director/bin/director-start"
    return _line(helper.is_file() and os.access(helper, os.X_OK),
                 "the `start` helper is installed (%s)" % helper,
                 "install the Herdr Director mod so that director-start exists under %s" % home_app)


def _backlog(binding):
    tracker = binding["project"].get("tracker")
    rows = [_line(isinstance(tracker, dict) and "number" in tracker,
                  "project.json names the GitHub Project (tracker.number)", "add tracker.number to .process/project.json")]
    if isinstance(tracker, dict) and isinstance(tracker.get("statuses"), dict):
        rows.append(_line(True, "managed board: the existing backlog starts on its written readiness (numbered criteria, one Lane line); "
                                "Tasks filed after the first start also need the Requirement review"
                                if tracker.get("requirementCoverage") else
                                "managed board: Requirement review is not required"))
    return rows


def check(project, *, home=None, home_app=None, run=subprocess.run):
    """Rows of {ok, what, fix}; `start` works when every row is ok."""
    home_app = home_app or os.environ.get("HERDR_APP_HOME") or str(Path.home() / ".config/herdr-app")
    try:
        binding = project_binding(project)
    except (Refused, OSError, ValueError) as error:
        return [_line(False, "this folder is a project checkout with a valid .process/project.json (%s)" % error,
                      "run from the project's git checkout; create .process/project.json with: process init-project")]
    rows = [_line(True, "project %s is described by .process/project.json" % binding["slug"])]
    rows += _tools() + _gh_login(run) + [_start_helper(home_app)] + _backlog(binding)
    path = Path(home) / "brokers" / path_name(binding["slug"]) if home else broker_config(binding["slug"])
    try:
        cfg = private_configuration(path)
    except (Refused, OSError, ValueError) as error:
        rows.append(_line(False, "this machine has a private broker registration for the project (%s)" % (error or path),
                          "register it once: process register --project <checkout> --profile <broker-profile.json>"))
        return rows
    rows.append(_line(True, "the project is registered on machine %s" % cfg.get("machine")))
    rows.append(_line(bool(re.fullmatch(r"sha256:[0-9a-f]{64}", str(cfg.get("workerImage")))),
                      "the worker image is an immutable image ID",
                      "build the worker image and register it: process register --project <checkout> --worker-image sha256:<id>"))
    for key in ("allowedSigners", "signingKey", "directorSigningKey", "governorSigningKey", "installedHerdr"):
        value = cfg.get(key)
        rows.append(_line(bool(value) and Path(value).is_absolute() and Path(value).exists(),
                          "registered capability %s exists" % key, "restore %s or register the machine again" % key))
    key = cfg.get("signingKey")
    if key and Path(key).exists():
        rows.append(_line(not Path(key).stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO), "the signing key is private to you",
                          "chmod 600 the signing key"))
    off = [name for name in ("dispatchEnabled", "trainEnabled", "sessionTimersEnabled") if cfg.get(name) is False]
    rows.append(_line(not off, "dispatch, train and session timers are not switched off" + ("" if not off else " (off: %s)" % ", ".join(off)),
                      "they turn on by themselves at the first `start`; a deliberate pause is cleared with the owner's resume action"))
    rows.append(_line(bool(cfg.get("remote")), "a journal remote is registered", "register the project with a journal remote"))
    return rows


def path_name(slug):
    import hashlib
    return hashlib.sha256(slug.encode()).hexdigest() + ".json"


def report(rows):
    lines = [("ok      " if row["ok"] else "PROBLEM ") + row["what"] + ("" if row["ok"] else "\n         fix: " + row["fix"]) for row in rows]
    bad = [row for row in rows if not row["ok"]]
    lines.append("")
    lines.append("Typing `start` will work here." if not bad else
                 "Typing `start` will NOT work yet: %d thing%s to fix above." % (len(bad), "" if len(bad) == 1 else "s"))
    return "\n".join(lines)
