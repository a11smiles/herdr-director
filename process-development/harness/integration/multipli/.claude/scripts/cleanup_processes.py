"""Stop orphaned or stale processes and remove old scratch worktrees, and never live work (#1375). Run through
cleanup-processes.sh from the project checkout.

One snapshot, then the plan, then action: `ps -axo pid=,ppid=,pgid=,etime=,pcpu=,command=` once, every process's
working directory (`lsof -a -d cwd -Fpn`) once and `git worktree list --porcelain` once. Every process decision comes
from that snapshot. The plan is printed; --dry-run stops there and signals or removes nothing.

A process is orphaned when no ancestor up to PID 1 is an owner: claude, codex, copilot, hc, herdr-app, a Playwright test runner,
Terminal.app, login or sshd. The user's own work is a process whose nearest owner-or-interactive-shell ancestor is an
interactive shell (`zsh -i`, `bash -i` or a login shell such as `-zsh`).

Stopped with SIGTERM, then SIGKILL 5 seconds later when still alive, once older than 60 minutes:
- orphaned next-server, pnpm and Playwright webServer helpers (`sh -c` process-group leaders that run pnpm or next),
  unless they're the user's own dev servers;
- busy loops: `yes` and `python3 -c 'while True: pass'`, owned or not;
- orphaned `dotnet test`, vstest.console and testhost processes, unless the user's own;
- orphaned VBCSCompiler and MSBuild nodes at 0% CPU, unless the user's own.
Never stopped: anything younger than 60 minutes; Docker or Virtualization processes (the process or an ancestor);
anything whose observed working directory is outside this project's worktrees; the
user's own dev servers; owned dotnet processes (not orphaned, or the user's own); interactive shells; build
servers using CPU.

Signals are sent right after the process plan, before worktree planning. Before each signal (SIGKILL included) the
PID is read again with ps and its working directory is read with lsof. A changed or unreadable working directory,
different parent or command, or a younger PID causes the signal to be skipped.

Worktrees: a linked worktree of this repository is removed with plain `git worktree remove` (never --force) only when
all of these hold, checked in this order: its path is normalized and under a session scratchpad
(/private/tmp/claude-<uid>/.../scratchpad/<name>); it isn't locked; no process's working directory is inside it;
`git status --porcelain` prints nothing (no tracked changes, no untracked files); `git rev-list --count HEAD --not
--remotes=origin` prints 0; and nothing in it (links not followed) has changed for 2 hours. One that vanishes while
it's planned is kept as gone; one git still refuses to remove (exit 128) is kept as untracked files. After any
removal, `git worktree prune` runs once.

Output: the load average before, one line per planned signal and worktree removal, a count per kind and reason kept,
then a count per kind stopped, the number of worktrees removed and the load average after; "nothing to clean" when
nothing is to be stopped or removed.

Exit codes: 0 done, dry run or nothing to clean; 1 bad arguments; 3 the snapshot failed or was unreadable (nothing
is signaled or removed), or a signal, removal or prune failed (the rest still run).
"""
import collections
import os
import re
import signal
import subprocess
import sys
import time

# Ruling F6 (architect, 00:45:38 EST): the orphan rule stands as written. A background server an agent starts and
# doesn't stop is reparented to launchd when the agent exits, so it's orphaned and stopped once 60 minutes old.
USAGE = ("usage: cleanup-processes.sh [--dry-run]\n"
         "Agents must stop their own background servers: once their agent exits they're orphaned, and after 60 "
         "minutes they're stopped.")
PS = ["ps", "-axo", "pid=,ppid=,pgid=,etime=,pcpu=,command="]
LSOF = ["lsof", "-a", "-d", "cwd", "-Fpn"]
MIN_AGE = 60 * 60
GRACE = 5
OWNERS = ("claude", "codex", "copilot", "hc", "herdr-app", "login", "sshd", "sshd-session")
TERMINAL = "/Terminal.app/Contents/MacOS/Terminal"
SHELLS = ("zsh", "bash")
PNPM = ("pnpm", "pnpm.cjs")
SERVERS = ("next-server", "pnpm", "Playwright sh helper")
DOTNET = ("dotnet test", "vstest.console", "testhost")
BUILD_SERVERS = ("VBCSCompiler", "MSBuild node")
BUSY_LOOP = "busy loop"
BUSY_PYTHON = re.compile(r"\s-c\s+['\"]?while True:\s*pass['\"]?\s*$")
RUNS_SERVER = re.compile(r"(^|[\s/])(pnpm|next)(\s|$)")
DOCKER = re.compile(r"docker|virtualization", re.IGNORECASE)
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
IDLE_WORKTREE = 2 * 60 * 60
SCRATCHPAD = re.compile(r"/private/tmp/claude-[0-9]+(/[^/]+)+/scratchpad(/[^/]+)+")
STATUS = ["status", "--porcelain"]  # tracked changes and untracked (not ignored) files
UNPUSHED = ["rev-list", "--count", "HEAD", "--not", "--remotes=origin"]
Process = collections.namedtuple("Process", "pid ppid pgid age cpu command")
Stop = collections.namedtuple("Stop", "pid kind signal command process cwd")


class SnapshotError(Exception):
    """ps or lsof failed, or printed something this script can't read."""


def seconds(etime):
    """ps's elapsed time, [[dd-]hh:]mm:ss, in seconds."""
    match = re.fullmatch(r"(?:(?:([0-9]+)-)?([0-9]+):)?([0-9]+):([0-9]+)", etime)
    if not match:
        raise SnapshotError("can't read the elapsed time %r" % etime)
    days, hours, minutes, secs = (int(group or 0) for group in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + secs


def processes(text):
    """The ps table as {pid: Process}."""
    table = {}
    for line in text.splitlines():
        fields = line.split(None, 5)
        if len(fields) < 6:
            raise SnapshotError("can't read the ps line %r" % line)
        try:
            pid, ppid, pgid, cpu = int(fields[0]), int(fields[1]), int(fields[2]), float(fields[4])
        except ValueError:
            raise SnapshotError("can't read the ps line %r" % line)
        table[pid] = Process(pid, ppid, pgid, seconds(fields[3]), cpu, fields[5])
    return table


def working_directories(text):
    """lsof -Fpn's listing as {pid: working directory}; an empty listing can't be right (lsof sees itself)."""
    found, pid = {}, None
    for line in text.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n"):
            found[pid] = line[1:]
    if not found:
        raise SnapshotError("lsof listed no working directories")
    return found


def words(process):
    return process.command.split()


def program(process):
    """The base name of the command's first word."""
    return os.path.basename(words(process)[0]) if words(process) else ""


def ancestors(process, table):
    """Each ancestor, nearest first, up to PID 1 or the first parent missing from the table; a cycle ends it."""
    seen = {process.pid}
    while process.ppid in table and process.ppid not in seen:
        process = table[process.ppid]
        seen.add(process.pid)
        yield process


def is_playwright_runner(command):
    return any("playwright" in word and "test" in command[i + 1:] for i, word in enumerate(command[:3]))


def is_owner(process):
    command = words(process)
    return bool(command) and (program(process).rstrip(":") in OWNERS or command[0].endswith(TERMINAL)
                              or is_playwright_runner(command))


def is_interactive_shell(process):
    """A login shell (`-zsh`), or zsh or bash whose leading flag groups hold i or l (`-i`, `-l`, `-il`, `-lc`) or
    `--login` (ruling F2)."""
    name = program(process)
    if name[:1] == "-" and name[1:] in SHELLS:
        return True
    if name not in SHELLS:
        return False
    for arg in words(process)[1:]:
        if not arg.startswith("-"):
            return False
        if arg == "--login" or (not arg.startswith("--") and set(arg[1:]) & set("il")):
            return True
    return False


def orphaned(process, table):
    return not any(is_owner(ancestor) for ancestor in ancestors(process, table))


def users_own(process, table):
    """True when the nearest owner-or-interactive-shell ancestor is an interactive shell."""
    for ancestor in ancestors(process, table):
        if is_owner(ancestor):
            return False
        if is_interactive_shell(ancestor):
            return True
    return False


def kind(process, table):
    """The kind of process this script may stop, or None."""
    command, name = words(process), program(process)
    names = [os.path.basename(word) for word in command]
    if name == "next-server":
        return "next-server"
    if name in PNPM or (name == "node" and names[1:2] and names[1] in PNPM):
        return "pnpm"
    if name == "sh" and command[1:2] == ["-c"] and process.pid == process.pgid \
            and RUNS_SERVER.search(" ".join(command[2:])):
        return "Playwright sh helper"
    if name == "yes" or (re.fullmatch(r"python[0-9.]*", name, re.IGNORECASE) and BUSY_PYTHON.search(process.command)):
        return BUSY_LOOP
    if name == "dotnet" and command[1:2] == ["test"]:
        return "dotnet test"
    target = name
    if name == "dotnet":  # the .dll dotnet runs: its first .dll argument (ruling F3: never any other argument)
        target = next((base for base in names[1:] if base.endswith(".dll")), name)
    for test_kind in ("vstest.console", "testhost"):
        if target in (test_kind, test_kind + ".dll"):
            return test_kind
    if target in ("VBCSCompiler", "VBCSCompiler.dll"):  # R1: by program or dotnet's dll, as for testhost
        return "VBCSCompiler"
    if target == "MSBuild.dll" and any(word.lower().startswith(("/nodemode:", "-nodemode:")) for word in command):
        return "MSBuild node"
    return None


def in_docker(process, table):
    return any(DOCKER.search(p.command) for p in [process] + list(ancestors(process, table)))


def inside(path, folder):
    return path == folder or path.startswith(folder + "/")


def kept_reason(process, kind_name, table, cwds, roots):
    """Why this candidate is kept, or None to stop it."""
    if process.age < MIN_AGE:
        return "younger than 60 minutes"
    if in_docker(process, table):
        return "Docker or Virtualization"
    cwd = cwds.get(process.pid)
    if not cwd or os.path.normpath(cwd) != cwd or not any(inside(cwd, root) for root in roots):
        return "outside verified project worktrees"
    projects = os.path.dirname(roots[0])
    for word in words(process):
        path = os.path.normpath(word.split("=", 1)[-1])
        if projects != "/" and inside(path, projects) and not any(inside(path, root) for root in roots):
            return "under another project"
    if kind_name == BUSY_LOOP:
        return None
    if kind_name in SERVERS:
        if users_own(process, table):
            return "the user's own dev server"
        return None if orphaned(process, table) else "not orphaned"
    if users_own(process, table) or not orphaned(process, table):
        return "owned dotnet process"
    return "using CPU" if kind_name in BUILD_SERVERS and process.cpu > 0 else None


def plan(table, cwds, roots):
    """(the processes to signal, in PID order, as Stops; Counter of (kind, reason) kept)."""
    stops, kept = [], collections.Counter()
    for process in sorted(table.values()):
        kind_name = kind(process, table)
        if kind_name is None:
            continue
        reason = kept_reason(process, kind_name, table, cwds, roots)
        if reason:
            kept[kind_name, reason] += 1
        else:
            stops.append(Stop(process.pid, kind_name, signal.SIGTERM, process.command, process, cwds[process.pid]))
    return stops, kept


def linked_worktrees(listing):
    """Each linked worktree in `git worktree list --porcelain` as (path, its other lines); the main one is skipped."""
    entries = []
    for block in listing.strip().split("\n\n")[1:]:
        lines = block.strip().splitlines()
        entries.append((lines[0][len("worktree "):], lines[1:]))
    return entries


def worktree_kept_reason(path, lines, cwds, system):
    """Why this worktree is kept, or None to remove it. Cheap checks first; git runs only on scratch worktrees."""
    if not SCRATCHPAD.fullmatch(path) or os.path.normpath(path) != path:
        return "not under a session scratchpad"
    if any(line == "locked" or line.startswith("locked ") for line in lines):
        return "locked"
    if any(inside(cwd, path) for cwd in cwds.values()):
        return "a process works in it"
    code, status = system.git(STATUS, path)
    if code:
        return "git failed"
    changes = status.splitlines()
    if any(not line.startswith("??") for line in changes):
        return "uncommitted tracked changes"
    if changes:
        return "untracked files"
    code, unpushed = system.git(UNPUSHED, path)
    if code:
        return "git failed"
    if unpushed.strip() != "0":
        return "commits not on origin"
    try:
        newest = system.newest_change(path)
    except FileNotFoundError:
        return "gone"  # removed by someone else while this run planned (QA F5)
    if system.now() - newest < IDLE_WORKTREE:
        return "changed within 2 hours"
    return None


def plan_worktrees(listing, cwds, system):
    """(the worktree paths to remove; Counter of reasons kept)."""
    removals, kept = [], collections.Counter()
    for path, lines in linked_worktrees(listing):
        reason = worktree_kept_reason(path, lines, cwds, system)
        if reason:
            kept[reason] += 1
        else:
            removals.append(path)
    return removals, kept


def remove_worktrees(removals, system):
    """Remove each worktree with plain `git worktree remove` (never --force, so git also refuses untracked files or
    changes made since the plan), then prune once if any was removed. Only git's "contains modified or untracked
    files" refusal (exit 128) keeps the worktree as untracked files; any other failure, a lock taken after the plan
    included, is reported (R2). Returns (the number removed, whether all worked, the number refused)."""
    removed = refused = 0
    for path in removals:
        code, error = system.git(["worktree", "remove", path], ROOT)
        if code == 128 and "contains modified or untracked files" in error:
            refused += 1
        elif code:
            detail = ": " + error.strip().splitlines()[0] if error.strip() else ""
            print("cleanup-processes: git worktree remove failed for %s (exit %d)%s" % (path, code, detail),
                  file=sys.stderr)
        else:
            removed += 1
    worked = removed + refused == len(removals)
    if removed:
        code, _ = system.git(["worktree", "prune"], ROOT)
        if code:
            print("cleanup-processes: git worktree prune failed (exit %d)" % code, file=sys.stderr)
            worked = False
    return removed, worked, refused


def describe(stop):
    return "Stop PID %d %s with SIGTERM, then SIGKILL after %d seconds: %s" % (stop.pid, stop.kind, GRACE,
                                                                             stop.command)


def signal_one(system, stop, sig, failed):
    """Send sig; True when sent or the process is already gone."""
    try:
        system.kill(stop.pid, sig)
    except ProcessLookupError:
        pass
    except OSError as error:
        print("cleanup-processes: can't signal PID %d (%s): %s" % (stop.pid, stop.kind, error), file=sys.stderr)
        failed.add(stop.pid)
        return False
    return True


def recheck(system, stop):
    """Read the PID again: "gone", "changed" (another parent or command, or younger than in the snapshot, so a reused
    PID), or "same". An unreadable answer counts as changed, so nothing is signaled on it (QA F4)."""
    try:
        now = processes(system.process(stop.pid)).get(stop.pid)
    except SnapshotError:
        return "changed"
    if now is None:
        return "gone"
    then = stop.process
    same = now.ppid == then.ppid and now.command == then.command and now.age >= then.age
    if same:
        try:
            if system.cwd(stop.pid) == stop.cwd:
                return "same"
        except SnapshotError:
            return "changed"
    return "changed"


def act(stops, system):
    """Signal every planned process after a recheck; SIGKILL each SIGTERM one still the same after GRACE. Returns
    (the PIDs that failed, the PIDs skipped before their first signal)."""
    failed, skipped, terminated = set(), set(), []
    for stop in stops:
        state = recheck(system, stop)
        if state == "changed":
            print("Skipped PID %d %s: changed since snapshot" % (stop.pid, stop.kind))
            skipped.add(stop.pid)
        elif state == "same" and signal_one(system, stop, stop.signal, failed) and stop.signal == signal.SIGTERM:
            terminated.append(stop)
    if terminated:
        system.sleep(GRACE)
    for stop in terminated:
        state = recheck(system, stop)
        if state == "changed":
            print("Skipped SIGKILL for PID %d %s: changed since snapshot" % (stop.pid, stop.kind))
        elif state == "same":
            signal_one(system, stop, signal.SIGKILL, failed)
    return failed, skipped


class System:
    """The real snapshot readers, signals, sleep and load average."""

    def ps(self):
        return self.read(PS)

    def lsof(self):
        return self.read(LSOF, allowed=(0, 1))  # 1: some processes weren't readable; the rest are listed

    def cwd(self, pid):
        listing = self.read(LSOF + ["-p", str(pid)], allowed=(0, 1))
        return working_directories(listing).get(pid)

    @staticmethod
    def read(command, allowed=(0,)):
        try:
            result = subprocess.run(command, capture_output=True, text=True, errors="replace")
        except OSError as error:
            raise SnapshotError("can't run %s: %s" % (command[0], error))
        if result.returncode not in allowed:
            raise SnapshotError("%s exited %d: %s" % (command[0], result.returncode, result.stderr.strip()))
        return result.stdout

    def process(self, pid):
        """One PID's ps line in the snapshot's format, or "" when it's gone (ps exits 1)."""
        return self.read(["ps", "-o", PS[2], "-p", str(pid)], allowed=(0, 1))

    def kill(self, pid, sig):
        os.kill(pid, sig)

    def sleep(self, secs):
        time.sleep(secs)

    def load(self):
        return "%.2f %.2f %.2f" % os.getloadavg()

    def git(self, args, cwd):
        """(exit code, output) of `git -C cwd args`: stdout when git succeeds, stderr when it fails.
        GIT_OPTIONAL_LOCKS=0 keeps `git status` from refreshing the index of a worktree another agent may be using."""
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
        try:
            result = subprocess.run(["git", "-C", cwd] + args, capture_output=True, text=True, errors="replace",
                                    env=env)
        except OSError as error:
            raise SnapshotError("can't run git: %s" % error)
        return result.returncode, result.stderr if result.returncode else result.stdout

    def newest_change(self, path):
        """The latest modification time of the folder or anything in it; links aren't followed."""
        newest = os.lstat(path).st_mtime
        for folder, folders, files in os.walk(path):
            for name in folders + files:
                try:
                    newest = max(newest, os.lstat(os.path.join(folder, name)).st_mtime)
                except OSError:
                    pass  # removed while walking
        return newest

    def now(self):
        return time.time()


def main(args, system=None):
    if args not in ([], ["--dry-run"]):
        print(USAGE, file=sys.stderr)
        return 1
    system = system or System()
    load_before = system.load()
    try:
        table = processes(system.ps())
        cwds = working_directories(system.lsof())
        code, listing = system.git(["worktree", "list", "--porcelain"], ROOT)
        if code:
            raise SnapshotError("git worktree list exited %d" % code)
        roots = [line[len("worktree "):] for line in listing.splitlines() if line.startswith("worktree ")]
        if (os.path.realpath(ROOT) not in roots or
                not all(os.path.isabs(path) and os.path.normpath(path) == path and path != "/" for path in roots)):
            raise SnapshotError("invalid project worktree inventory")
        stops, kept = plan(table, cwds, roots)
    except (SnapshotError, ValueError) as error:
        print("cleanup-processes: %s" % error, file=sys.stderr)
        return 3
    print("Load before: " + load_before)
    for stop in stops:
        print(describe(stop))
    # Signal right after the process plan, before the slower worktree planning (QA F4).
    failed, skipped = (set(), set()) if args else act(stops, system)
    worktree_error = False
    try:
        removals, worktrees_kept = plan_worktrees(listing, cwds, system)
    except SnapshotError as error:
        print("cleanup-processes: %s" % error, file=sys.stderr)
        removals, worktrees_kept, worktree_error = [], collections.Counter(), True
    for path in removals:
        print("Remove worktree " + path)
    removed, worked, refused = (0, True, 0) if args else remove_worktrees(removals, system)
    if refused:
        worktrees_kept["untracked files"] += refused
    for reason, count in worktrees_kept.items():
        kept["worktree", reason] = count
    for (kind_name, reason), count in sorted(kept.items()):
        print("Kept %d %s: %s" % (count, kind_name, reason))
    if not stops and not removals:
        print("nothing to clean")
    elif args:
        print("Dry run: nothing stopped or removed")
    else:
        stopped = collections.Counter(stop.kind for stop in stops if stop.pid not in failed | skipped)
        for kind_name, count in sorted(stopped.items()):
            print("Stopped %d %s" % (count, kind_name))
        if removed:
            print("Removed %d worktree" % removed)
    print("Load after: " + system.load())  # on every path once the snapshot is read (ruling F7)
    return 0 if worked and not failed and not worktree_error else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], System()))
