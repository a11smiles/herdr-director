"""Check historical Director projections and resume the registered project's signed journal."""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent)]
from director_settings import CONTROL, SECRETS, READ_LIMIT, Failure, HEAVY_LOCK, number, read_json, read_settings, whole
from train_project import project_file
from runtime.director_client import request

PROJECT=project_file(HERE)

VERSION = 1

STATE_KEYS = ("version", "assignments", "actions")

ASSIGNMENT_KEYS = ("task", "pane", "agent", "role", "started", "budgetMinutes", "lastReport", "waits", "blockers",
                   "decisions", "relaunchFailures")

REPORT_KEYS = ("at", "summary")

ACTION_KEYS = ("id", "phase", "at", "task", "action", "result")

LISTS = ("waits", "blockers", "decisions")

ACTIONS = ("launch", "relaunch", "close", "status", "handoff", "wait", "fix")

ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")

ID_LENGTH = 64

NAMES = ("pane", "agent", "role")

OBSERVED = ("openPrs", "load", "freeMemoryGiB", "apiPoints")

def strings(value):
    """Every string inside `value`, keys included, with no recursion, so no nesting depth can overflow."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            for key, inner in item.items():
                yield key
                stack.append(inner)
        elif isinstance(item, list):
            stack.extend(item)

def secret(value):
    """The kind of the first secret, credential or private user data found in `value`, else None."""
    for text in strings(value):
        for kind, pattern in SECRETS:
            if pattern.search(text):
                return kind
    return None

def time_text(value):
    """Whether `value` is an ISO 8601 date and time with its UTC offset."""
    if not isinstance(value, str):
        return False
    try:
        return datetime.datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False

def exact(value, keys, what):
    """A Failure unless `value` is an object with exactly `keys`."""
    if not isinstance(value, dict):
        raise Failure("each %s must be a JSON object" % what)
    for key in value:
        if key not in keys:
            raise Failure("%s is not %s key" % (key, what))
    for key in keys:
        if key not in value:
            raise Failure("%s has no %s" % (what, key))

def check_assignment(entry):
    """A Failure naming the first rule the assignment `entry` breaks."""
    exact(entry, ASSIGNMENT_KEYS, "an assignment")
    if not whole(entry["task"], 1):
        raise Failure("task must be a whole number of at least 1")
    for key in NAMES:
        if not isinstance(entry[key], str) or not entry[key].strip() or "\n" in entry[key] or "\t" in entry[key]:
            raise Failure("#%d's %s must be one line of text" % (entry["task"], key))
    if entry["pane"].startswith("-"):  # it is the alive command's argument, so it can't look like an option
        raise Failure("#%d's pane must not start with -" % entry["task"])
    if not time_text(entry["started"]):
        raise Failure("#%d's started must be an ISO 8601 time with its offset" % entry["task"])
    if not whole(entry["budgetMinutes"], 1):
        raise Failure("#%d's budgetMinutes must be a whole number of at least 1" % entry["task"])
    report = entry["lastReport"]
    if report is not None:
        exact(report, REPORT_KEYS, "a lastReport")
        if not time_text(report["at"]) or not isinstance(report["summary"], str):
            raise Failure("#%d's lastReport must have an ISO 8601 at and a summary" % entry["task"])
    for key in LISTS:
        if not isinstance(entry[key], list) or not all(isinstance(item, str) for item in entry[key]):
            raise Failure("#%d's %s must be a list of text" % (entry["task"], key))
    if not whole(entry["relaunchFailures"], 0):
        raise Failure("#%d's relaunchFailures must be a whole number of at least 0" % entry["task"])

def check_action(entry):
    """A Failure naming the first rule the action record `entry` breaks."""
    exact(entry, ACTION_KEYS, "an action")
    for key in ("id", "action"):
        if not isinstance(entry[key], str) or not entry[key].strip() or "\n" in entry[key]:
            raise Failure("an action's %s must be one line of text" % key)
    if entry["phase"] not in ("before", "after"):
        raise Failure("an action's phase must be before or after")
    if not time_text(entry["at"]) or not whole(entry["task"], 1):
        raise Failure("an action must have an ISO 8601 at and a task number")
    if (entry["result"] is None) != (entry["phase"] == "before"):
        raise Failure("an action's result must be null before it and text after it")
    if entry["result"] is not None and not isinstance(entry["result"], str):
        raise Failure("an action's result must be null before it and text after it")

def check_state(state):
    """A Failure naming the first rule `state` breaks: the format, a control character, or a secret it holds."""
    if not isinstance(state, dict):
        raise Failure("is not a JSON object")
    for key in state:
        if key not in STATE_KEYS:
            raise Failure("%s is not a state key" % key)
    if state.get("version") != VERSION or type(state.get("version")) is not int:
        raise Failure("version must be %d" % VERSION)
    for key in ("assignments", "actions"):
        if not isinstance(state.get(key), list):
            raise Failure("%s must be a list" % key)
    for text in strings(state):
        if CONTROL.search(text):
            raise Failure("holds a control character")
    tasks = set()
    for entry in state["assignments"]:
        check_assignment(entry)
        if entry["task"] in tasks:
            raise Failure("task #%d is assigned twice" % entry["task"])
        tasks.add(entry["task"])
    for entry in state["actions"]:
        check_action(entry)
    kind = secret(state)
    if kind:
        raise Failure("holds %s" % kind)

def read_state(path):
    """The state in the file `path`; a Failure naming the file and its fault."""
    found = read_json(path, "state file")
    try:
        check_state(found)
    except Failure as error:
        raise Failure("state file %s %s" % (path, error))
    return found

def write_state(path, state):
    """Write `state` to `path` atomically, owner-only; refused, writing nothing, when check_state refuses it or the
    file can't be written. heavy-lock's STOPPING signals wait, blocked, until the write is whole or undone."""
    try:
        check_state(state)
    except Failure as error:
        kind = secret(state)
        raise Failure("the state holds %s; nothing was written" % kind if kind else
                      "the state %s; nothing was written" % error)
    data = (json.dumps(state, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(data) > READ_LIMIT:  # read_state would refuse it, so the old state is kept
        raise Failure("state file %s can't be written: the state would be over %d bytes; nothing was written"
                      % (path, READ_LIMIT))
    folder = os.path.dirname(os.path.abspath(path))
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, HEAVY_LOCK.STOPPING)  # as heavy-lock's run does
    try:
        handle, temporary = tempfile.mkstemp(prefix=".director-state-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(handle, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise
    except OSError as error:
        raise Failure("state file %s can't be written: %s; nothing was written" % (path, error.strerror))
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)

def record(path, phase, identifier, task, verb, result, now, out):
    """Write one action entry to the state file `path` as the docstring says: `task` and `verb` for a before,
    `result` for an after; `now()` is the aware time. Returns 0."""
    state = read_state(path)
    if len(identifier) > ID_LENGTH or not ID.match(identifier):
        raise Failure("id %s must be lowercase letters and digits in words joined by single hyphens, starting with a "
                      "letter, at most %d characters; nothing was written" % (json.dumps(identifier), ID_LENGTH))
    if phase == "before" and verb not in ACTIONS:
        raise Failure("action %s is not one of %s; nothing was written" % (json.dumps(verb), ", ".join(ACTIONS)))
    phases = dict((entry["phase"], entry) for entry in state["actions"] if entry["id"] == identifier)
    if phase in phases:
        raise Failure("action %s already has %s %s entry; nothing was written"
                      % (identifier, "an" if phase == "after" else "a", phase))
    if phase == "before":
        entry = {"id": identifier, "phase": "before", "at": stamp(now), "task": task, "action": verb, "result": None}
    elif "before" not in phases:
        raise Failure("action %s has no before entry; nothing was written" % identifier)
    else:
        entry = dict(phases["before"], phase="after", at=stamp(now), result=result)
    state["actions"].append(entry)
    write_state(path, state)
    read_state(path)
    out.write("recorded %s %s #%d %s at %s: ok\n" % (phase, identifier, entry["task"], entry["action"], entry["at"]))
    return 0

def stamp(now):
    return now().isoformat(timespec="seconds")

def check_observed(observed):
    """A Failure unless `observed` holds exactly OBSERVED, each a number of at least 0 (the counts whole)."""
    if not isinstance(observed, dict) or sorted(observed) != sorted(OBSERVED):
        raise Failure("the observed values must be an object of exactly %s" % ", ".join(OBSERVED))
    for key in OBSERVED:
        good = whole(observed[key], 0) if key in ("openPrs", "apiPoints") else number(observed[key], 0)
        if not good:
            raise Failure("the observed %s must be a number of at least 0" % key)

def decide(observed, now, project=PROJECT, folder=None):
    """("launch" or "wait", the reason) for one launch decision, with the settings read again now; the load ceiling
    is heavy-lock's ceiling at `now`."""
    check_observed(observed)
    settings = read_settings(project, folder)
    if observed["openPrs"] >= settings["openPrLimit"]:
        return ("wait", "%d open PRs that aren't Ready, at the limit of %d"
                % (observed["openPrs"], settings["openPrLimit"]))
    limit = HEAVY_LOCK.ceiling(settings, now)
    if limit is not None and observed["load"] > limit:
        return ("wait", "load %s over the ceiling of %s" % (observed["load"], limit))
    if observed["freeMemoryGiB"] < settings["memoryFloorGiB"]:
        return ("wait", "free memory %s GiB under the floor of %s GiB"
                % (observed["freeMemoryGiB"], settings["memoryFloorGiB"]))
    if observed["apiPoints"] < settings["apiFloorPoints"]:
        return ("wait", "API budget %d points under the floor of %d points"
                % (observed["apiPoints"], settings["apiFloorPoints"]))
    return ("launch", "within every limit")


def parser():
    cli=argparse.ArgumentParser(prog="director-state",allow_abbrev=False)
    steps=cli.add_subparsers(dest="command",required=True)
    steps.add_parser("check").add_argument("--state",required=True,type=Path)
    decision=steps.add_parser("decide")
    decision.add_argument("--observed",required=True,type=Path)
    decision.add_argument("--at")
    trace=steps.add_parser("record")
    trace.add_argument("--state",type=Path,required=True)
    trace.add_argument("--phase",choices=["before","after"],required=True)
    trace.add_argument("--id",required=True)
    trace.add_argument("--task",type=int)
    trace.add_argument("--action",choices=ACTIONS)
    trace.add_argument("--result")
    trace.add_argument("--at")
    for mode,options in (("resume",("state","alive","relaunch")),
                         ("stalls",("state","activity","log","last-run","at")),
                         ("stall-watch",("watch","last-run","first-due","log","failed","at"))):
        sub=steps.add_parser(mode)
        if mode=="stall-watch":
            sub.add_argument("event",choices=("start","check","restarted","report"))
            sub.add_argument("--ok",action="store_true")
        for name in options:
            sub.add_argument("--"+name)
    return cli


def main(args):
    if args.command=="check":
        read_state(args.state)
        print("ok")
    elif args.command in {"decide","record"}:
        if args.at and not time_text(args.at):raise Failure("timestamp requires a UTC offset")
        now=datetime.datetime.fromisoformat(args.at) if args.at else datetime.datetime.now().astimezone()
        if args.command=="decide":
            print("%s: %s"%decide(read_json(args.observed,"observed file"),now))
            return
        before=args.phase=="before"
        if ((before and (not args.task or not args.action or args.result is not None)) or
                (not before and (args.task is not None or args.action is not None or args.result is None))):
            raise Failure("before requires the task and action; after requires the result")
        lock=args.state.with_name(args.state.name+".lock")
        fd=os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        with os.fdopen(fd,"r+b") as holder:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
                raise Failure("unsafe Director trace lock")
            fcntl.flock(fd,fcntl.LOCK_EX)
            if args.state.is_symlink():raise Failure("unsafe Director trace file")
            record(args.state,args.phase,args.id,args.task,args.action,args.result,lambda:now,sys.stdout)
    else:
        # Recovery and the continuous watch belong to the existing broker. Reading them cannot
        # start another process from a callback named in a historical projection.
        brief=request("resume")["brief"]
        print(json.dumps(brief))


if __name__=="__main__":
    try:
        main(parser().parse_args())
    except (Failure,ValueError,KeyError,OSError,subprocess.SubprocessError) as error:
        print("director-state: "+str(error),file=sys.stderr)
        sys.exit(2)
