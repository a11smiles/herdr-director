"""Export the tracked files at a commit, optionally overlaid with the working tree's changes (#2480). Run through
export-tree.sh, in the repository to export:

    export-tree.sh <commit> [--overlay] [--add <folder>]... [--dest <folder>] [--run dup-check]

The scratch folder is --dest (it must not exist) or a new `export-tree-<16 hex digits>` folder in $TMPDIR (when it names
a folder) or /tmp. It holds `export/` (the tree) and `manifest.tsv` (one `<action>\\t<path>` line per file, actions
added, copied, deleted and skipped, sorted by action then path). The script prints `export: <path>` and
`manifest: <path>`. It only reads the repository, and writes only under the scratch folder.

The tree is written from `git ls-tree` and `git cat-file` (never `git archive`, whose export attributes can drop or
rewrite files). --overlay applies `git status --porcelain=v1 -uall -z`: each path a record names is copied from the
working tree when it is there (a file or a link, never reached through a symlink) and removed from the export when it
isn't. A new file in a folder the commit doesn't have is left out (skipped) unless --add names that folder or a parent.
--run dup-check runs `jscpd --config ../.jscpd.json` from the export's `web/` folder with its caches and temporary
files in the scratch folder, then prints `jscpd exit code: <n>`, `clones: <n>` (and `new clones: <m>` when jscpd counts
new ones) and `export: <path>`.

Exit codes: 0 done; 2 usage error or refusal (printed on stderr; nothing written by a refusal before the export);
with --run dup-check, jscpd's exit code, or 3 when its clone count can't be read.
"""
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys

USAGE = "usage: export-tree.sh <commit> [--overlay] [--add <folder>]... [--dest <folder>] [--run dup-check]"
JSCPD_VERSION = "jscpd 5.4.2"
GITLINK, SYMLINK = "160000", "120000"
ALLOWED_KEYS = {"path", "format", "minTokens", "minLines", "maxLines", "maxSize", "threshold", "baseline",
                "failOnNewClones", "reporters", "ignore", "ignorePattern", "gitignore", "absolute", "silent"}
CHECKER_FOLDERS = {"HOME": "home", "TMPDIR": "tmp", "TMP": "tmp", "TEMP": "tmp", "XDG_CACHE_HOME": "xdg-cache",
                   "XDG_CONFIG_HOME": "xdg-config", "XDG_DATA_HOME": "xdg-data", "XDG_STATE_HOME": "xdg-state",
                   "npm_config_cache": "npm-cache", "JSCPD_CACHE_DIR": "jscpd-cache"}
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class Refusal(Exception):
    """The run is refused: the message goes to stderr and the exit code is 2."""


def refuse(cause):
    return Refusal("refused: " + cause)


def git(root, *args):
    done = subprocess.run(["git", "-C", root] + list(args), capture_output=True)
    if done.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout


def check_newline(value):
    if "\n" in value:
        raise refuse("path with a newline: %r" % value)


def git_path(output):
    """A path git printed: decoded, without git's one terminating newline, and free of other newlines."""
    path = os.fsdecode(output)
    path = path[:-1] if path.endswith("\n") else path
    check_newline(path)
    return path


def inside(path, folder):
    return path == folder or path.startswith(folder + os.sep)


def parse_arguments(argv):
    """The options as a dict; a usage error raises Refusal."""
    options = {"commit": None, "overlay": False, "add": [], "dest": None, "run": None}
    args = list(argv)

    def value(name):
        if not args:
            raise Refusal("%s: %s needs a value" % (USAGE, name))
        return args.pop(0)

    while args:
        arg = args.pop(0)
        if arg == "--overlay":
            options["overlay"] = True
        elif arg == "--add":
            raw = value(arg)
            check_newline(raw)
            folder = os.path.normpath(raw)
            options["add"].append("" if folder == "." else folder)  # "" is the repository root
        elif arg == "--dest":
            options["dest"] = value(arg)
        elif arg == "--run":
            options["run"] = value(arg)
            if options["run"] != "dup-check":
                raise Refusal("%s: unknown --run value: %s" % (USAGE, options["run"]))
        elif arg.startswith("-"):
            raise Refusal("%s: unknown option: %s" % (USAGE, arg))
        elif options["commit"] is None:
            options["commit"] = arg
        else:
            raise Refusal("%s: more than one commit: %s" % (USAGE, arg))
    if options["commit"] is None:
        raise Refusal("%s: a commit is required" % USAGE)
    if options["add"] and not options["overlay"]:
        raise Refusal("%s: --add needs --overlay" % USAGE)
    return options


def tree_entries(root, sha):
    """(mode, object id, path) for every entry of the commit's tree."""
    entries = []
    for record in filter(None, git(root, "ls-tree", "-r", "-z", "--full-tree", sha).split(b"\0")):
        head, path = record.split(b"\t", 1)
        mode, _, oid = head.decode().split()
        entries.append((mode, oid, os.fsdecode(path)))
    return entries


def status_candidates(root):
    """path -> True when every record naming it is untracked (`??`), for each path the working tree changes."""
    tokens = git(root, "--no-optional-locks", "status", "--porcelain=v1", "-uall", "-z").split(b"\0")
    found, index = {}, 0
    while index < len(tokens):
        token, index = tokens[index], index + 1
        if not token:
            continue
        code, paths = token[:2].decode(), [os.fsdecode(token[3:])]
        if "R" in code or "C" in code:
            paths.append(os.fsdecode(tokens[index]))
            index += 1
        for path in paths:
            check_newline(path)
            if not path.endswith("/"):  # an untracked folder that is a repository of its own
                found[path] = found.get(path, True) and code == "??"
    return found


def working_entry(root, path):
    """'file' or 'link' for a path in the working tree, never reaching it through a symlink; else None."""
    current, parts = root, path.split("/")
    for part in parts[:-1]:
        current = os.path.join(current, part)
        try:
            if not stat.S_ISDIR(os.lstat(current).st_mode):
                return None
        except OSError:
            return None
    try:
        mode = os.lstat(os.path.join(current, parts[-1])).st_mode
    except OSError:
        return None
    return "link" if stat.S_ISLNK(mode) else "file" if stat.S_ISREG(mode) else None


def read_working_file(root, path):
    """The bytes and the executable bit of a working tree file; a link's target as text."""
    full = os.path.join(root, *path.split("/"))
    if stat.S_ISLNK(os.lstat(full).st_mode):
        return os.readlink(full), False
    descriptor = os.open(full, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            return handle.read(), bool(os.fstat(descriptor).st_mode & 0o111)
    finally:
        os.close(descriptor)


def walk_export(top, prefix=""):
    """Every file and link under top, as paths relative to the export, never following links."""
    found = set()
    with os.scandir(top) as entries:
        for entry in entries:
            path = prefix + entry.name
            if entry.is_dir(follow_symlinks=False):
                found |= walk_export(entry.path, path + "/")
            else:
                found.add(path)
    return found


class Export:
    """The export folder and the one set of writes into it."""

    def __init__(self, top):
        self.top = top
        self.real_top = os.path.realpath(top)
        self.removed = set()  # files and links removed while a copy replaced them

    def full(self, path):
        return os.path.join(self.top, *path.split("/"))

    def record(self, full):
        """Record the files and links under full (or full itself) as removed."""
        if stat.S_ISDIR(os.lstat(full).st_mode):
            for path in walk_export(full):
                self.removed.add(os.path.relpath(os.path.join(full, path), self.top))
        else:
            self.removed.add(os.path.relpath(full, self.top))

    def replace_parents(self, parts):
        current = self.top
        for part in parts[:-1]:
            current = os.path.join(current, part)
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                os.mkdir(current)
                continue
            if not stat.S_ISDIR(info.st_mode):
                self.record(current)
                os.unlink(current)
                os.mkdir(current)

    def remove_entry(self, target):
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            return
        self.record(target)
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(target)
        else:
            os.unlink(target)

    def copy(self, path, data, executable, link):
        """Write one file or link, replacing whatever stands in its way, through no symlink."""
        parts = path.split("/")
        self.replace_parents(parts)
        target = self.full(path)
        self.remove_entry(target)
        if not inside(os.path.realpath(os.path.dirname(target)), self.real_top):
            raise RuntimeError("refusing to write outside the export: " + target)
        if link:
            os.symlink(data, target)
            return
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o755 if executable else 0o644)
        try:
            os.fchmod(descriptor, 0o755 if executable else 0o644)
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
        finally:
            os.close(descriptor)

    def delete(self, path):
        """Remove a path without creating, replacing or following any folder above it."""
        parts = path.split("/")
        current = self.top
        for part in parts[:-1]:
            current = os.path.join(current, part)
            try:
                if not stat.S_ISDIR(os.lstat(current).st_mode):
                    return
            except OSError:
                return
        target = os.path.join(current, parts[-1])
        try:
            info = os.lstat(target)
        except OSError:
            return
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(target)
        else:
            os.unlink(target)


def write_commit(root, sha_entries, export):
    """Write every blob of the tree from one `git cat-file --batch` process."""
    process = subprocess.Popen(["git", "-C", root, "cat-file", "--batch"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE)
    try:
        for mode, oid, path in sha_entries:
            if mode == GITLINK:
                continue
            process.stdin.write(oid.encode() + b"\n")
            process.stdin.flush()
            header = process.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise RuntimeError("git cat-file gave no blob for %s: %r" % (path, header))
            data = process.stdout.read(int(header[2]))
            process.stdout.read(1)
            export.copy(path, data.decode("utf-8", "surrogateescape") if mode == SYMLINK else data,
                        bool(int(mode, 8) & 0o111), mode == SYMLINK)
    finally:
        process.stdin.close()
        process.wait()
        process.stdout.close()


def plan_overlay(root, candidates, tree_dirs, added):
    """Split the status candidates into (skipped, deletions, copies) after the untracked-folder filter."""
    skipped, deletions, copies = [], [], []
    for path, untracked in candidates.items():
        if untracked and os.path.dirname(path) not in tree_dirs and not any(
                folder == "" or inside(path, folder) for folder in added):
            skipped.append(path)
        elif working_entry(root, path) is None:
            if not untracked:
                deletions.append(path)
        else:
            copies.append(path)
    return skipped, deletions, copies


def has_planned_web(commit_paths, plan):
    """Whether the final export has a web/ folder: the commit's files the deletions leave, plus the planned copies."""
    _, deletions, copies = plan
    kept = [path for path in commit_paths if path.startswith("web/") and not any(
        inside(path, deleted) for deleted in deletions)]
    return bool(kept) or any(inside(path, "web") for path in copies)


def overlay(root, export, plan):
    """Apply the planned overlay: skipped paths are returned, copied ones go into `overlaid`."""
    skipped, deletions, copies = plan
    for path in sorted(deletions, key=lambda item: (-item.count("/"), item)):
        export.delete(path)
    overlaid = set()
    for path in sorted(copies, key=lambda item: (item.count("/"), item)):
        data, executable = read_working_file(root, path)
        export.copy(path, data, executable, working_entry(root, path) == "link")
        overlaid.add(path)
    return skipped, overlaid


def write_manifest(export, commit_paths, overlaid, skipped, manifest):
    present = walk_export(export.top)
    deleted = commit_paths - present
    if not (export.removed - present) <= deleted:
        raise RuntimeError("inconsistent removals: %s" % sorted((export.removed - present) - deleted))
    unexplained = present - commit_paths - overlaid
    if unexplained:
        raise RuntimeError("paths in the export no step explains: %s" % sorted(unexplained))
    lines = [("added", path) for path in overlaid & present]
    lines += [("copied", path) for path in (commit_paths & present) - overlaid]
    lines += [("deleted", path) for path in deleted]
    lines += [("skipped", path) for path in skipped]
    with open(manifest, "x", encoding="utf-8", errors="surrogateescape", newline="\n") as handle:
        for action, path in sorted(lines):
            handle.write("%s\t%s\n" % (action, path))


def choose_destination(root, options):
    """The scratch folder as spelled (absolute) and as resolved, after every refusal that needs no write."""
    dest = options["dest"]
    if dest is not None:
        check_newline(dest)
        spelled = os.path.abspath(dest)
        check_newline(spelled)
        check_newline(os.path.realpath(spelled))
        if os.path.lexists(spelled):
            raise refuse("export folder exists: " + dest)
        if not os.path.isdir(os.path.dirname(spelled)):
            raise refuse("export folder's parent is not a folder: " + os.path.dirname(spelled))
        resolved = os.path.realpath(spelled)
    else:
        parent = os.environ.get("TMPDIR")
        parent = parent if parent and os.path.isdir(parent) else "/tmp"
        check_newline(parent)
        parent = os.path.realpath(parent)  # validate and create from the same resolved folder
        check_newline(parent)
        spelled = resolved = os.path.join(parent, "export-tree-" + secrets.token_hex(8))
    folders = [root]
    for option in ("--absolute-git-dir", "--git-common-dir"):
        folder = git_path(git(root, "rev-parse", option))
        folders.append(os.path.realpath(os.path.join(root, folder)))
    if any(inside(resolved, folder) for folder in folders):
        raise refuse("export folder inside the repository: " + resolved)
    return spelled


def check_checker_ready(has_web):
    """The absolute path of jscpd, found from this folder; refuse when it can't run here."""
    found = shutil.which("jscpd")
    if found is None:
        raise refuse("jscpd is not on PATH")
    found = os.path.abspath(found)  # the checker runs from another folder, where a relative PATH entry means more
    version = subprocess.run([found, "--version"], capture_output=True).stdout.decode().strip()
    if version != JSCPD_VERSION:
        raise refuse("jscpd version is %r, need %r" % (version, JSCPD_VERSION))
    if not has_web:
        raise refuse("no web/ folder in the export")
    return found


def check_checker_config(export_top):
    """Refuse, naming the cause, a .jscpd.json that would write or read outside the export."""
    path = os.path.join(export_top, ".jscpd.json")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError) as error:
        raise refuse("checker config unreadable: %s" % error)
    if config.get("reporters") != ["console"]:
        raise refuse("checker reporters must be [\"console\"]: %r" % (config.get("reporters"),))
    if "output" in config:
        raise refuse("checker output configured: %r" % (config["output"],))
    for key in config:
        if key not in ALLOWED_KEYS:
            raise refuse("checker config key not allowed: %s" % key)
    baseline = config.get("baseline")
    if baseline is not None:
        outside = refuse("checker baseline outside the export: %s" % baseline)
        if os.path.isabs(str(baseline)):
            raise outside
        # Walk the original components: a symlink makes a later `..` leave the export, so none may be collapsed first.
        parts = [part for part in str(baseline).split("/") if part not in ("", ".")]
        current = export_top
        for number, part in enumerate(parts):
            if part == "..":
                if current == export_top or number == len(parts) - 1:
                    raise outside
                current = os.path.dirname(current)
                continue
            current = os.path.join(current, part)
            try:
                mode = os.lstat(current).st_mode
            except FileNotFoundError:
                break
            if not (stat.S_ISREG(mode) if number == len(parts) - 1 else stat.S_ISDIR(mode)):
                raise outside


def read_clone_count(output):
    """(clones, new clones or None, None) or (None, None, reason) from jscpd's console output."""
    text = ANSI.sub("", output)
    headers = re.findall(r"^Clone found \(.*$", text, re.M)
    summary = re.search(r"^Found (\d+) clones(?: \((\d+) new\))?\.", text, re.M)
    if summary is None:
        return None, None, "no summary line"
    clones = int(summary.group(1))
    new = int(summary.group(2)) if summary.group(2) is not None else None
    if len(headers) != clones:
        return None, None, "%d clone headers but the summary says %d" % (len(headers), clones)
    marked = sum(1 for header in headers if header.endswith("[NEW]"))
    if new is not None and marked != new:
        return None, None, "%d new headers but the summary says %d" % (marked, new)
    return clones, new, None


def run_checker(scratch, export_top, jscpd):
    web = os.path.join(export_top, "web")
    if not stat.S_ISDIR(os.lstat(web).st_mode) or not inside(os.path.realpath(web), os.path.realpath(export_top)):
        raise refuse("web/ does not resolve inside the export: " + web)
    check_checker_config(export_top)
    environment = {key: value for key, value in os.environ.items() if not key.startswith("JSCPD_")}
    for variable, name in CHECKER_FOLDERS.items():
        folder = os.path.join(scratch, "checker", name)
        os.makedirs(folder, exist_ok=True)
        environment[variable] = folder
    done = subprocess.run([jscpd, "--config", "../.jscpd.json"], cwd=web, env=environment,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = done.stdout.decode("utf-8", "replace")
    sys.stdout.write(output)
    clones, new, reason = read_clone_count(output)
    print("jscpd exit code: %d" % done.returncode)
    if reason is not None:
        print("clones: unreadable (%s)" % reason)
    else:
        print("clones: %d" % clones)
        if new is not None:
            print("new clones: %d" % new)
    print("export: " + export_top)
    return done.returncode if reason is None else 3


def run(argv):
    options = parse_arguments(argv)
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True)
    if top.returncode != 0:
        raise refuse("not in a git repository")
    root = os.path.realpath(git_path(top.stdout))
    commit = options["commit"]
    found = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "--quiet", commit + "^{commit}"],
                           capture_output=True)
    if found.returncode != 0:
        raise refuse("unknown commit: " + commit)
    sha = found.stdout.decode().strip()
    entries = tree_entries(root, sha)
    commit_paths = {path for mode, _, path in entries if mode != GITLINK}
    candidates = status_candidates(root) if options["overlay"] else {}
    for path in [path for _, _, path in entries] + list(candidates) + options["add"]:
        check_newline(path)
    tree_dirs = {""}
    for path in commit_paths:
        parts = path.split("/")
        tree_dirs |= {"/".join(parts[:count]) for count in range(1, len(parts))}
    plan = plan_overlay(root, candidates, tree_dirs, options["add"])
    spelled = choose_destination(root, options)
    jscpd = check_checker_ready(has_planned_web(commit_paths, plan)) if options["run"] else None
    os.mkdir(spelled, 0o700)
    top_folder, manifest = os.path.join(spelled, "export"), os.path.join(spelled, "manifest.tsv")
    os.mkdir(top_folder)
    export = Export(top_folder)
    write_commit(root, entries, export)
    skipped = [path for mode, _, path in entries if mode == GITLINK]
    overlaid = set()
    if options["overlay"]:
        more, overlaid = overlay(root, export, plan)
        skipped += more
    write_manifest(export, commit_paths, overlaid, skipped, manifest)
    print("export: " + top_folder)
    print("manifest: " + manifest)
    sys.stdout.flush()
    if options["run"]:
        return run_checker(spelled, top_folder, jscpd)
    return 0


def main(argv):
    try:
        return run(argv)
    except Refusal as refusal:
        print(refusal, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
