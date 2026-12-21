"""One gateway for every GitHub request the process makes on this machine.

A serving broker and each machine entry point put the kit's `scripts/github-gateway` folder first on PATH. Its `gh` and `git` stand in
front of the real tools for every child, script and helper started from there, so no call site decides for itself how
to treat GitHub. For each request the gateway

- takes a turn in one queue shared by every broker, job and tool of this user, so that all projects together stay
  under GitHub's limits: reads a tenth of a second apart, writes one at a time a second apart, Git connections a
  second apart;
- holds the request while the remaining budget GitHub reports is under the floor, until the reset it names;
- on a rate-limit answer waits for the stated Retry-After, the limit's reset, or a growing pause for a secondary
  limit, tells every other request to wait as long, and sends the request again;
- on a connection that was refused or dropped sends the request again after the waits of `remote_retry`.

The caller sees the answer of the request that finally went through. Only a failure GitHub itself gave for the request
(a missing ref, a rejected push, a validation error), or one that outlasted every wait, is returned.

Anything that goes wrong inside the gateway runs the real tool unchanged: the gateway never stands in the way."""
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

try:
    from . import remote_retry
except ImportError:  # run by path from the gateway folder, outside the package
    import importlib.util
    _spec = importlib.util.spec_from_file_location("remote_retry", Path(__file__).with_name("remote_retry.py"))
    remote_retry = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(remote_retry)


# Names the folder of shared state; set where the gateway is on PATH.
STATE = remote_retry.GATEWAY
# Set for the real tool and what it starts: a `git` that `gh` runs is part of the request already counted.
INSIDE = "PROCESS_GITHUB_GATEWAY_INSIDE"
RATE = re.compile(r"API rate limit (?:already )?exceeded|rate limit exceeded|secondary rate limit|abuse detection"
                  r"|submitted too quickly|HTTP 429|error: 429|Too Many Requests", re.IGNORECASE)
SECONDARY = re.compile(r"secondary rate limit|abuse detection|submitted too quickly|HTTP 429|error: 429"
                       r"|Too Many Requests", re.IGNORECASE)
# The refusal of the machine-wide gh wrapper at ~/.local/bin/gh (exit 75): it names the local time to come back and
# never waits itself. The gateway does the waiting.
GATE_REFUSED = 75
GATE_UNTIL = re.compile(r"gh-gate: GitHub .* until ([0-9]{2}):([0-9]{2}):([0-9]{2})")
GATE_TRIES = 6
RETRY_AFTER = re.compile(r"retry[- ]after:?\s*([0-9]{1,5})", re.IGNORECASE)
# Seconds between the starts of two requests of one kind, over every process of this user.
SPACING = {"git": 1.0, "read": 0.1, "write": 1.0}
# Requests left under which a resource is held until its reset.
FLOOR = {"core": 300, "graphql": 300, "search": 2}
# Pauses after a secondary limit that named no Retry-After. GitHub asks for at least a minute, then longer.
SECONDARY_WAITS = (60, 120, 240, 480)
PRIMARY_TRIES = 3
# Times a request is sent again after answers that name their own Retry-After. A limit that outlasts them is the caller's.
STATED_TRIES = 6
LIMITS_AGE = 60
# Set by the test runner: its stand-in tools answer at once and are never GitHub, so their requests are not spaced.
# Holds, waits and resends work as everywhere else.
UNPACED = "PROCESS_GITHUB_GATEWAY_UNPACED"
NETWORK = {"ls-remote", "fetch", "clone", "push", "pull"}
LOCAL = {"auth", "config", "version", "--version", "help", "--help", "completion", "alias", "extension"}
WRITES = {"create", "edit", "merge", "close", "reopen", "comment", "ready", "review", "delete", "lock", "unlock", "pin",
          "unpin", "transfer", "develop", "sync", "rerun", "cancel", "enable", "disable", "set", "add", "remove", "link",
          "unlink", "item-add", "item-edit", "item-create", "item-delete", "item-archive", "field-create",
          "field-delete", "rename", "archive", "unarchive", "fork", "upload", "delete-asset", "run", "update-branch",
          "copy", "mark-template", "revert"}
VALUE_FLAGS = {"-X", "--method", "-H", "--header", "-f", "-F", "--field", "--raw-field", "--input", "-q", "--jq",
               "-t", "--template", "--hostname", "--cache", "-p", "--preview", "-R", "--repo"}
GIT_VALUE_FLAGS = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env",
                   "--attr-source"}


def install(env=None, *, kit=None):
    """Put the gateway first on PATH for this process and everything it starts. True when it is in place."""
    env = os.environ if env is None else env
    try:
        folder = (Path(kit) if kit else Path(__file__).resolve().parents[1])/"scripts"/"github-gateway"
        if not all(os.access(folder/name, os.X_OK) for name in ("gh", "git", "github-git")):
            return False
        state = Path(env.get("HOME") or Path.home())/".process"/"state"/"github-gateway"
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        parts = [part for part in env.get("PATH", os.defpath).split(os.pathsep) if part and part != str(folder)]
        env["PATH"] = os.pathsep.join([str(folder), *parts])
        env[STATE] = str(state)
        return True
    except OSError:
        return False


def real(tool, env=None):
    """The first executable `tool` on PATH outside a gateway folder, or None."""
    env = os.environ if env is None else env
    here = os.path.realpath(Path(__file__).resolve().parents[1]/"scripts"/"github-gateway")
    for folder in env.get("PATH", os.defpath).split(os.pathsep):
        path = os.path.join(folder or ".", tool)
        if (os.path.isfile(path) and os.access(path, os.X_OK) and os.path.realpath(folder) != here
                and not os.path.isfile(os.path.join(folder, "github-git"))):
            return path
    return None


def outside(env=None):
    """The environment the real tool runs in: the gateway is off its PATH, so a wrapper that looks for "the next gh"
    finds the real one and whatever the tool starts is not counted a second time."""
    env = os.environ if env is None else env
    here = os.path.realpath(Path(__file__).resolve().parents[1]/"scripts"/"github-gateway")
    parts = [part for part in env.get("PATH", os.defpath).split(os.pathsep)
             if part and os.path.realpath(part) != here and not os.path.isfile(os.path.join(part, "github-git"))]
    return {**env, "PATH": os.pathsep.join(parts), INSIDE: "1"}


def positionals(argv, valued):
    """The arguments of `argv` that are neither a flag nor a flag's value."""
    found, skip = [], False
    for word in argv:
        if skip:
            skip = False
        elif word in valued:
            skip = True
        elif not word.startswith("-") or word == "-":
            found.append(word)
    return found


def gh_request(argv):
    """(resource, kind) of a gh call: the budget it draws on and whether it reads or writes. None for a call that
    asks GitHub nothing or costs nothing."""
    if not argv or argv[0] in LOCAL:
        return None
    if argv[0] == "api":
        words = positionals(argv[1:], VALUE_FLAGS)
        path = (words[0] if words else "").lstrip("/")
        if path == "rate_limit":
            return None
        method = next((argv[i+1].upper() for i, word in enumerate(argv[:-1]) if word in ("-X", "--method")), None)
        fields = any(word in ("-f", "-F", "--field", "--raw-field", "--input") for word in argv)
        if path == "graphql":
            return "graphql", "write" if any("mutation" in word for word in argv) else "read"
        write = method not in (None, "GET", "HEAD") or (method is None and fields)
        return ("search" if path.startswith("search/") else "core"), ("write" if write else "read")
    return "graphql", "write" if len(argv) > 1 and argv[1] in WRITES else "read"


def git_request(argv, git, *, run=subprocess.run):
    """("git", "git") when this Git command opens a connection to GitHub, else None."""
    index = next((i for i, word in enumerate(argv) if not word.startswith("-")
                  and (i == 0 or argv[i-1] not in GIT_VALUE_FLAGS)), None)
    if index is None or argv[index] not in NETWORK:
        return None
    words = [word for word in argv[index+1:] if not word.startswith("-")]
    target = words[0] if words else ""
    if "github.com" in " ".join(argv[index+1:]):
        return "git", "git"
    if "/" in target or ":" in target or argv[index] == "clone":
        return None
    try:
        url = run([git, *argv[:index], "ls-remote", "--get-url", *([target] if target else [])],
                  capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return ("git", "git") if "github.com" in url else None


def reads_stdin(argv):
    return any(word == "-" or word.endswith("@-") or word == "--stdin" for word in argv)


class Shared:
    """What every request of this user's processes reads and writes under one lock."""

    def __init__(self, folder, *, clock=time.time, sleep=time.sleep, spacing=None):
        self.folder, self.clock, self.sleep = Path(folder), clock, sleep
        self.spacing = SPACING if spacing is None else spacing

    def _locked(self, change):
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.folder/"pace.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = self.folder/"pace.json"
            try:
                record = json.loads(path.read_text())
                if not isinstance(record, dict):
                    raise ValueError
            except (OSError, ValueError):
                record = {}
            for key in ("next", "blocked", "limits"):
                if not isinstance(record.get(key), dict):
                    record[key] = {}
            result = change(record)
            scratch = path.with_name("pace.%d.json" % os.getpid())
            scratch.write_text(json.dumps(record, sort_keys=True))
            os.replace(scratch, path)
            return result

    def turn(self, resource, kind):
        """Wait for this request's place in the queue of its kind and for any hold on its resource."""
        def reserve(record):
            now = self.clock()
            held = max((value for key, value in record["blocked"].items()
                        if key in (resource, "all") and isinstance(value, (int, float))), default=0)
            # The place in the queue of this kind is taken from the clock, not from the hold: a request held for
            # its own resource does not push every other resource's request of the kind out to the same reset.
            slot = max(now, float(record["next"].get(kind) or 0))
            record["next"][kind] = slot+self.spacing[kind]
            start = max(slot, held)
            return start-now
        wait = self._locked(reserve)
        if wait > 0:
            if wait >= 5:
                self.note("%s request waits %d s for its turn or a rate-limit hold" % (resource, wait))
            self.sleep(wait)

    def block(self, resource, until):
        def hold(record):
            record["blocked"][resource] = max(until, float(record["blocked"].get(resource) or 0))
        self._locked(hold)

    def limits(self, gh, *, run=subprocess.run):
        """The budgets GitHub reports, read at most once a minute over all processes. Reading them costs nothing."""
        seen = self._locked(lambda record: dict(record["limits"]))
        if seen and self.clock()-float(seen.get("at") or 0) < LIMITS_AGE:
            return seen.get("resources") or {}
        try:
            done = run([gh, "api", "rate_limit"], capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                       env=outside())
            rows = json.loads(done.stdout)["resources"] if not done.returncode else {}
            found = {name: dict(remaining=int(row["remaining"]), reset=int(row["reset"]))
                     for name, row in rows.items() if name in FLOOR}
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            found = {}
        self._locked(lambda record: record.update(limits=dict(at=self.clock(), resources=found)))
        return found

    def hold_under_floor(self, resource, gh, **options):
        row = self.limits(gh, **options).get(resource)
        if row and row["remaining"] <= FLOOR[resource] and row["reset"] > self.clock():
            self.block(resource, row["reset"]+2)

    def note(self, words):
        try:
            log = self.folder/"gateway.log"
            if log.is_file() and log.stat().st_size > 1 << 20:
                os.replace(log, log.with_suffix(".log.1"))
            with log.open("a") as stream:
                stream.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), words))
        except OSError:
            pass


def stated_time(match, now):
    """Seconds from `now` to the next local clock time HH:MM:SS that `match` holds, and one more."""
    today = time.localtime(now)
    at = time.mktime((today.tm_year, today.tm_mon, today.tm_mday, int(match[1]), int(match[2]), int(match[3]),
                      0, 0, -1))
    if at < now-60:
        at += 86400
    return max(0, at-now)+1


def send(command, request, shared, gh, *, stdin=None, run=subprocess.run, sleep=time.sleep, clock=time.time):
    """Run `command` through the gateway and return the completed process of the request that went through."""
    resource, kind = request
    delays, secondary, primary, gated, stated_tries = list(remote_retry.DELAYS), 0, 0, 0, 0
    options = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=outside())
    if stdin is not None:
        options["input"] = stdin
    while True:
        # The floor keeps a reserve for writes (a merge, a ready mark): only a reading waits for it.
        if gh and resource != "git" and kind != "write":
            shared.hold_under_floor(resource, gh, run=run)
        shared.turn(resource, kind)
        if kind == "write":
            with (shared.folder/"write.lock").open("a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                done = run(command, **options)
        else:
            done = run(command, **options)
        if not done.returncode:
            return done
        words = done.stderr.decode("utf-8", "replace") if isinstance(done.stderr, bytes) else str(done.stderr or "")
        refused = GATE_UNTIL.search(words) if done.returncode == GATE_REFUSED else None
        if refused:
            if gated >= GATE_TRIES:
                return done
            gated += 1
            pause = stated_time(refused, clock())
            shared.block(resource, clock()+pause)
            shared.note("%s budget is under its floor: every %s request waits %d s, then this one is sent again (%s)"
                        % (resource, resource, pause, " ".join(command[1:3])))
            continue
        if RATE.search(words):
            stated = RETRY_AFTER.search(words)
            if stated:
                if stated_tries >= STATED_TRIES:
                    return done
                stated_tries += 1
                pause = int(stated[1])+1
            elif SECONDARY.search(words) or resource == "git":
                if secondary >= len(SECONDARY_WAITS):
                    return done
                pause, secondary = SECONDARY_WAITS[secondary], secondary+1
            else:
                if primary >= PRIMARY_TRIES:
                    return done
                primary += 1
                shared._locked(lambda record: record.update(limits={}))
                row = shared.limits(gh, run=run).get(resource) if gh else None
                pause = max(1, row["reset"]+2-clock()) if row and row["reset"] > clock() else 60
            shared.block(resource, clock()+pause)
            shared.note("%s rate limit: every %s request waits %d s, then this one is sent again (%s)"
                        % (resource, resource, pause, " ".join(command[1:3])))
            continue
        if remote_retry.unreachable(words) and delays:
            pause = delays.pop(0)
            shared.note("%s connection failed: sent again in %d s (%s)" % (resource, pause, " ".join(command[1:3])))
            sleep(pause)
            continue
        return done


def main(tool, argv=None, *, env=None):
    """Stand in for `tool`. Never returns."""
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    path = real(tool, env)
    if path is None:
        os.write(2, ("github gateway: %s not found\n" % tool).encode())
        os._exit(127)
    try:
        request = None
        if env.get(STATE) and not env.get(INSIDE):
            request = gh_request(argv) if tool == "gh" else git_request(argv, path)
        if request is None:
            os.execve(path, [path, *argv], outside(env) if env.get(INSIDE) or tool == "gh" else env)
        shared = Shared(env[STATE], spacing=dict.fromkeys(SPACING, 0) if env.get(UNPACED) else None)
        gh = path if tool == "gh" else real("gh", env)
        if os.isatty(1) and os.isatty(2):
            # A person at a terminal: the request takes its turn and runs as it is.
            shared.turn(*request)
            os.execve(path, [path, *argv], outside(env))
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(number, lambda received, frame: os._exit(128+received))
        stdin = sys.stdin.buffer.read() if reads_stdin(argv) else None
        done = send([path, *argv], request, shared, gh, stdin=stdin)
    except BaseException as error:
        if isinstance(error, (SystemExit, KeyboardInterrupt)):
            raise
        os.execve(path, [path, *argv], outside(env))
    for stream, data in ((1, done.stdout), (2, done.stderr)):
        while data:
            try:
                data = data[os.write(stream, data):]
            except OSError:
                break
    os._exit(done.returncode if done.returncode >= 0 else 128-done.returncode)
