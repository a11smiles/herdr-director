"""Prepare, check, restore, build and run mutant workspaces: scratch copies of a commit outside the repository (#2482).
Run through mutant-workspace.sh:

    mutant-workspace.sh prepare <commit>
    mutant-workspace.sh check <path>
    mutant-workspace.sh restore <path>
    mutant-workspace.sh build <solution> [--marker <text>]
    mutant-workspace.sh run <timeout> --clean <seconds> --in <path> -- <command> [<arg>...]

prepare (run in the repository) creates `<parent>/mutant-workspace-<16 hex digits>/`, where <parent> is $TMPDIR when it
names a folder, else /tmp, and refuses a workspace inside the repository or its git folders. The workspace holds
`copy/` (the commit's tracked files, written by export_tree.py, which the agent mutates with Edit and builds),
`original/` (an untouched, read-only copy of every file), `manifest.tsv` (the export's), `logs/` (for run) and
`workspace.json`. A symlink in the copy that resolves outside it makes prepare remove the workspace and refuse. prepare
prints `copy: <path>` and `original: <path>`.

The other subcommands find the workspace from a path inside its `copy/` (any other path is refused):
- check prints `diff -u` of the file against its original; an unchanged file prints `no change: <rel>` and exits 1.
- restore writes the original's bytes over the file (never through a symlink, and refusing a file with more than one
  hard link) and proves it with `cmp`.
- build deletes every `bin` and `obj` folder in the copy (a symlinked one as the link only), runs
  `dotnet build -m:1 --no-incremental <solution>` from the solution's folder, prints each build line's output as
  `built: <path>` and, with --marker (a nonempty text), `marker: <text> found in <dll>` when a built DLL holds the
  text in UTF-8 or UTF-16LE.
- run runs the command (no shell) in the --in folder, in its own process group, its output in `logs/run-<n>.log`; a
  timeout over three times --clean (compared exactly, as decimal fractions) is refused. On a timeout it kills the process group and prints only
  `result: timeout after <timeout>s (log: <path>)`, never the command's output; else it prints the log and
  `result: exit <code>`.

The script never edits a source file (mutants are manual Edits) and never writes inside the live tree. build and run
start their child (dotnet, the command) only under an operating-system isolation that denies writes to the repository
and its git folders: `sandbox-exec` on macOS, `bwrap` on Linux. A probe first proves the isolation denies a write to a
disposable folder in the workspace; when it can't (no isolator, or one that can't apply, as inside an agent harness's
own Bash sandbox), they print `refused: cannot isolate the live tree: <cause>` and start nothing. So run build and run
outside the agent harness's Bash sandbox.

Exit codes: 0 done; 1 the check failed (no diff for check, cmp differs or the write failed for restore, no marker or
build line for build); 2 usage error or refusal (printed on stderr; nothing written); build returns dotnet's exit code
when the build fails; run returns 124 on a timeout, else the command's exit code.
"""
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
from fractions import Fraction

USAGE = """usage: mutant-workspace.sh prepare <commit>
       mutant-workspace.sh check <path>
       mutant-workspace.sh restore <path>
       mutant-workspace.sh build <solution> [--marker <text>]
       mutant-workspace.sh run <timeout> --clean <seconds> --in <path> -- <command> [<arg>...]"""
HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = 1
TIMEOUT_EXIT = 124
BUILD_LINE = re.compile(r"^\s*\S.*? -> (.+?)\s*$")
PROBE = """import errno, sys
try:
    open(sys.argv[1], "x").close()
except OSError as error:
    sys.exit(0 if error.errno in (errno.EPERM, errno.EACCES, errno.EROFS) else 3)
sys.exit(4)
"""


class Refusal(Exception):
    """The run is refused: the message goes to stderr and the exit code is 2."""


def refuse(cause):
    return Refusal("refused: " + cause)


def usage(cause):
    return Refusal("%s\n%s" % (USAGE, cause))


def inside(path, folder):
    return path == folder or path.startswith(folder + os.sep)


def git(root, *args):
    done = subprocess.run(["git", "-C", root] + list(args), capture_output=True)
    if done.returncode != 0:
        raise refuse("git %s failed: %s" % (" ".join(args), done.stderr.decode("utf-8", "replace").strip()))
    return os.fsdecode(done.stdout).rstrip("\n")


def protected_folders(root):
    """The repository's toplevel, git folder and common git folder, resolved."""
    folders = [os.path.realpath(root)]
    for option in ("--absolute-git-dir", "--git-common-dir"):
        folders.append(os.path.realpath(os.path.join(root, git(root, "rev-parse", option))))
    return folders


# prepare

def links_leaving(copy):
    """(rel, target) for the first symlink under copy whose resolved target is outside it, else None."""
    for folder, names, files in os.walk(copy, followlinks=False):
        for name in names + files:
            path = os.path.join(folder, name)
            if os.path.islink(path) and not inside(os.path.realpath(path), copy):
                return os.path.relpath(path, copy), os.readlink(path)
    return None


def read_only(top):
    for folder, _, files in os.walk(top, followlinks=False):
        for name in files:
            path = os.path.join(folder, name)
            info = os.lstat(path)
            if stat.S_ISREG(info.st_mode):
                os.chmod(path, stat.S_IMODE(info.st_mode) & ~0o222)


def fill_workspace(workspace, root, sha):
    """Export the commit into copy/, check its links, and make original/, logs/ and workspace.json."""
    export = os.path.join(workspace, "export")
    done = subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "export_tree.py"), sha, "--dest", export],
                          cwd=root, capture_output=True)
    if done.returncode != 0:
        sys.stderr.write(done.stderr.decode("utf-8", "replace"))
        raise refuse("the export failed")
    copy = os.path.join(workspace, "copy")
    os.rename(os.path.join(export, "export"), copy)
    os.rename(os.path.join(export, "manifest.tsv"), os.path.join(workspace, "manifest.tsv"))
    os.rmdir(export)
    leaving = links_leaving(copy)
    if leaving:
        raise refuse("symlink leaves the copy: %s -> %s" % leaving)
    original = os.path.join(workspace, "original")
    shutil.copytree(copy, original, symlinks=True)
    read_only(original)
    os.mkdir(os.path.join(workspace, "logs"))
    with open(os.path.join(workspace, "workspace.json"), "x", encoding="utf-8") as handle:
        json.dump({"schema": SCHEMA, "commit": sha, "repository": root}, handle)
    return copy, original


def prepare(args):
    if len(args) != 1:
        raise usage("prepare takes one commit")
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True)
    if top.returncode != 0:
        raise refuse("not in a git repository")
    root = os.path.realpath(os.fsdecode(top.stdout).rstrip("\n"))
    found = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "--quiet", args[0] + "^{commit}"],
                           capture_output=True)
    if found.returncode != 0:
        raise refuse("unknown commit: " + args[0])
    sha = found.stdout.decode().strip()
    parent = os.environ.get("TMPDIR")
    parent = os.path.realpath(parent if parent and os.path.isdir(parent) else "/tmp")
    workspace = os.path.join(parent, "mutant-workspace-" + secrets.token_hex(8))
    if any(inside(workspace, folder) for folder in protected_folders(root)):
        raise refuse("workspace inside the repository: " + workspace)
    os.mkdir(workspace, 0o700)
    try:
        copy, original = fill_workspace(workspace, root, sha)
    except BaseException:
        shutil.rmtree(workspace)
        raise
    print("copy: " + copy)
    print("original: " + original)
    return 0


# the workspace lookup

class Workspace:
    def __init__(self, top, record):
        self.top = top
        self.copy = os.path.join(top, "copy")
        self.original = os.path.join(top, "original")
        self.logs = os.path.join(top, "logs")
        self.repository = record["repository"]


def read_record(folder):
    try:
        with open(os.path.join(folder, "workspace.json"), encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("schema") != SCHEMA or not isinstance(record.get("repository"), str):
        return None
    return record


def find_workspace(resolved):
    """The workspace whose copy/ holds the resolved path; anything else is refused."""
    folder = resolved
    while True:
        record = read_record(folder)
        if record is not None and inside(resolved, os.path.join(folder, "copy")):
            return Workspace(folder, record)
        parent = os.path.dirname(folder)
        if parent == folder:
            raise refuse("not inside a mutant workspace's copy: " + resolved)
        folder = parent


def resolve_file(path):
    """(workspace, path in the copy, path relative to the copy) for a file argument: its folder resolved, its name kept,
    so a final symlink is never followed."""
    absolute = os.path.abspath(path)
    resolved = os.path.join(os.path.realpath(os.path.dirname(absolute)), os.path.basename(absolute))
    workspace = find_workspace(resolved)
    rel = os.path.relpath(resolved, workspace.copy)
    if rel == ".":
        raise refuse("not a file in the copy: " + path)
    return workspace, resolved, rel


def check_parent(target, folder):
    """Immediately before a write: the target's folder must resolve inside folder."""
    if not inside(os.path.realpath(os.path.dirname(target)), folder):
        raise refuse("write target outside %s: %s" % (folder, target))


# check and restore

def check(args):
    if len(args) != 1:
        raise usage("check takes one path")
    workspace, target, rel = resolve_file(args[0])
    original = os.path.join(workspace.original, rel)
    if not os.path.lexists(original):
        raise refuse("no original: " + rel)
    done = subprocess.run(["diff", "-u", original, target], capture_output=True)
    sys.stdout.write(done.stdout.decode("utf-8", "replace"))
    sys.stderr.write(done.stderr.decode("utf-8", "replace"))
    if done.returncode == 1:
        return 0
    if done.returncode == 0:
        print("no change: " + rel, file=sys.stderr)
        return 1
    return 2


def restore(args):
    if len(args) != 1:
        raise usage("restore takes one path")
    workspace, target, rel = resolve_file(args[0])
    original = os.path.join(workspace.original, rel)
    if not os.path.isfile(original) or os.path.islink(original):
        raise refuse("no original: " + rel)
    with open(original, "rb") as handle:
        data = handle.read()
    mode = 0o755 if os.stat(original).st_mode & 0o111 else 0o644
    check_parent(target, workspace.copy)
    try:
        # No O_TRUNC: the file is checked before anything is written, so a hard link to a file outside the copy (the
        # same inode under another name) is refused unchanged.
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, mode)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise refuse("not a regular file with one link, so it may be shared outside the copy: " + rel)
            os.ftruncate(descriptor, 0)
            os.fchmod(descriptor, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
        finally:
            os.close(descriptor)
    except OSError as error:
        print("restore failed: %s: %s" % (rel, error), file=sys.stderr)
        return 1
    done = subprocess.run(["cmp", original, target], capture_output=True)
    if done.returncode == 0:
        print("identical: " + rel)
        return 0
    sys.stdout.write(done.stdout.decode("utf-8", "replace"))
    sys.stderr.write(done.stderr.decode("utf-8", "replace"))
    return 1


# isolation of build's and run's child

def isolator(folders):
    """The wrapper argv that denies writes to every folder, or a Refusal."""
    if sys.platform == "darwin":
        found = shutil.which("sandbox-exec")
        if found is None:
            raise refuse("cannot isolate the live tree: sandbox-exec is not on PATH")
        for folder in folders:
            if any(character in folder for character in '"\\\n'):
                raise refuse("cannot isolate the live tree: a folder the profile can't quote: %r" % folder)
        rules = "".join('(subpath "%s")' % folder for folder in folders)
        return [found, "-p", "(version 1)(allow default)(deny file-write* %s)" % rules]
    if sys.platform.startswith("linux"):
        found = shutil.which("bwrap")
        if found is None:
            raise refuse("cannot isolate the live tree: bwrap is not on PATH")
        argv = [found, "--dev-bind", "/", "/"]
        for folder in folders:
            argv += ["--ro-bind", folder, folder]
        return argv + ["--"]
    raise refuse("cannot isolate the live tree: no isolator on %s" % sys.platform)


def isolated(workspace):
    """The isolator argv for the workspace's repository, after a probe proved it denies a write; else a Refusal."""
    folders = protected_folders(workspace.repository)
    probe = os.path.join(workspace.top, "probe-" + secrets.token_hex(8))
    os.mkdir(probe, 0o700)
    try:
        wrapper = isolator(folders + [probe])
        try:
            done = subprocess.run(wrapper + [sys.executable, "-I", "-c", PROBE, os.path.join(probe, "file")],
                                  capture_output=True)
        except OSError as error:
            raise refuse("cannot isolate the live tree: %s" % error)
        if os.path.lexists(os.path.join(probe, "file")):
            raise refuse("cannot isolate the live tree: the probe's write was not denied")
        if done.returncode != 0:
            cause = done.stderr.decode("utf-8", "replace").strip() or "the probe exited %d" % done.returncode
            raise refuse("cannot isolate the live tree: " + cause)
    finally:
        shutil.rmtree(probe)
    return isolator(folders)


# build

def delete_outputs(workspace):
    """Delete every bin and obj folder in the copy: a symlink as the link, a folder after checking it is in the copy."""
    for folder, names, _ in os.walk(workspace.copy, topdown=True, followlinks=False):
        for name in [name for name in names if name in ("bin", "obj")]:
            path = os.path.join(folder, name)
            check_parent(path, workspace.copy)
            if stat.S_ISLNK(os.lstat(path).st_mode):
                os.unlink(path)
            elif inside(os.path.realpath(path), workspace.copy):
                shutil.rmtree(path)
            else:
                raise refuse("output folder outside the copy: " + path)
            names.remove(name)
            print("deleted: " + os.path.relpath(path, workspace.copy))


def holds(path, text):
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return False
    return text.encode("utf-8") in data or text.encode("utf-16-le") in data


def build(args):
    if not args or args[0].startswith("-"):
        raise usage("build takes a solution")
    solution, rest, marker = args[0], args[1:], None
    if rest:
        if rest[0] != "--marker" or len(rest) != 2:
            raise usage("unexpected build arguments: " + " ".join(rest))
        marker = rest[1]
        if not marker:
            raise usage("--marker needs a nonempty text")
    resolved = os.path.realpath(solution)
    workspace = find_workspace(resolved)
    if not os.path.isfile(resolved) or resolved == workspace.copy:
        raise refuse("not a solution file in the copy: " + solution)
    wrapper = isolated(workspace)
    delete_outputs(workspace)
    sys.stdout.flush()
    process = subprocess.Popen(wrapper + ["dotnet", "build", "-m:1", "--no-incremental", resolved],
                               cwd=os.path.dirname(resolved), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    built = []
    for raw in process.stdout:
        line = raw.decode("utf-8", "replace")
        sys.stdout.write(line)
        found = BUILD_LINE.match(line)
        if found:
            built.append(found.group(1))
    process.stdout.close()
    code = process.wait()
    if code != 0:
        return code
    for path in built:
        print("built: " + path)
    if marker is None:
        if not built:
            print("no build line in dotnet's output", file=sys.stderr)
            return 1
        return 0
    hits = [path for path in built if path.lower().endswith(".dll") and holds(path, marker)]
    for path in hits:
        print("marker: %s found in %s" % (marker, path))
    if not hits:
        print("marker not found: " + marker)
        return 1
    return 0


# run

def seconds(name, value):
    """The value as an exact fraction, so a timeout of 0.9 is exactly three times a clean run of 0.3."""
    try:
        number = Fraction(value)
        float(number)  # a value too large for a float can't be waited on or printed
    except (ValueError, ZeroDivisionError, OverflowError):
        number = None
    if number is None or number <= 0:
        raise usage("%s must be a positive number of seconds: %s" % (name, value))
    return number


def parse_run(args):
    if "--" not in args:
        raise usage("run needs -- before the command")
    head, command = args[:args.index("--")], args[args.index("--") + 1:]
    if len(head) != 5 or head[1] != "--clean" or head[3] != "--in" or not command:
        raise usage("run <timeout> --clean <seconds> --in <path> -- <command> [<arg>...]")
    return seconds("<timeout>", head[0]), seconds("--clean", head[2]), head[4], command


def open_log(workspace):
    check_parent(os.path.join(workspace.logs, "run"), workspace.logs)
    number = 1
    while True:
        path = os.path.join(workspace.logs, "run-%d.log" % number)
        try:
            return path, os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            number += 1


def signal_row(process, sent):
    """Signal the row's process group. When the group can't be signaled (it is gone, or, on macOS, EPERM for a group
    whose processes are zombies), signal the row's own process unless it has already been reaped."""
    try:
        os.killpg(process.pid, sent)
    except (ProcessLookupError, PermissionError):
        if process.poll() is None:
            process.send_signal(sent)


def kill_group(process):
    for sent in (signal.SIGTERM, signal.SIGKILL):
        signal_row(process, sent)
        if sent == signal.SIGTERM:
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                pass  # the row ignored SIGTERM; the SIGKILL that follows ends it
    process.wait()


def run(args):
    timeout, clean, folder, command = parse_run(args)
    if timeout > 3 * clean:
        raise refuse("timeout %gs is over three times the clean run (%gs)" % (timeout, clean))
    resolved = os.path.realpath(folder)
    workspace = find_workspace(resolved)
    if not os.path.isdir(resolved):
        raise refuse("not a folder: " + folder)
    wrapper = isolated(workspace)
    log, descriptor = open_log(workspace)
    try:
        process = subprocess.Popen(wrapper + command, cwd=resolved, stdin=subprocess.DEVNULL, stdout=descriptor,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    finally:
        os.close(descriptor)
    try:
        code = process.wait(float(timeout))
    except subprocess.TimeoutExpired:
        kill_group(process)
        print("result: timeout after %gs (log: %s)" % (timeout, log))
        return TIMEOUT_EXIT
    with open(log, "rb") as handle:
        sys.stdout.write(handle.read().decode("utf-8", "replace"))
    code = code if code >= 0 else 128 - code
    print("result: exit %d" % code)
    return code


COMMANDS = {"prepare": prepare, "check": check, "restore": restore, "build": build, "run": run}


def main(argv):
    try:
        if not argv or argv[0] not in COMMANDS:
            raise usage("unknown subcommand: %s" % (argv[0] if argv else "(none)"))
        return COMMANDS[argv[0]](argv[1:])
    except Refusal as refusal:
        print(refusal, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
