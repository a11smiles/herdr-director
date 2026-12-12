"""Stage a QA-passed hook build from a scratch worktree, or write the day's single install request (#2485).
Run through stage-hook-build.sh, in the checkout.

  stage-hook-build.sh <commit>
      Stages the hook files of a QA-passed commit: the blobs in the commit's tree under .claude/hooks/ and
      .process/adapters/claude/hooks/, without any tests/ folder in them. QA-passed means the newest commit status
      with context qa/pass on the exact commit, in the repository named by `repository.slug` of .process/project.json
      at exactly refs/remotes/origin/main (never the working tree, a tag or a branch; a missing ref is refused), has
      state success and was created by a user with admin permission on that repository (`gh api --hostname
      github.com repos/<slug>/commits/<sha>/statuses` and `.../collaborators/<login>/permission`; every gh call names
      --hostname github.com). QA publishes it with
      `gh api repos/<slug>/statuses/<sha> -f state=success -f context=qa/pass`.
      A path holding a control character is refused. A symlink must be relative and resolve, one component at a time
      against the staged tree and through any other staged symlinks, to a staged regular file: an absolute one, one
      that leaves the staged hook files, one that goes through a symlink or file, one with no target and a cycle are
      refused. The files come from a fresh scratch repository in the run's temporary folder (`git init`, then
      `git fetch --no-tags --no-write-fetch-head <toplevel> <sha>` and `git checkout --detach <sha>` in it), which
      has no hooks, filters, fsmonitor, conditional includes or replace refs of its own; it must be clean right after
      the checkout and is removed with the temporary folder when the run ends. The live repository is only read. The
      staged
      files, their bytes and modes, and SHA256SUMS must equal the commit's tree before the build is published, by a
      rename inside the open day folder, to <toplevel>/.plans/hook-builds/<YYYY-MM-DD>/<full sha>/ (the day and build
      folders are mode 0700), and again after it: files/<path> (modes kept), SHA256SUMS (`<sha256>  <path>` per
      file, sorted by path) and build.json (commit, stagedAt, files). Prints the folder's absolute path.
  stage-hook-build.sh --request
      Verifies each build staged that day the same way against the commit its build.json names (which must be the
      folder's name), and re-runs its QA check, refusing, naming the build, on any difference or failure. Then writes
      <toplevel>/.plans/hook-builds/<YYYY-MM-DD>/install-request.md once a day: one section per build naming its
      commit and its pull requests (from `gh api repos/<slug>/commits/<sha>/pulls`), with a line
      `- <path> <sha256> <git blob id> <git mode> <change>` for each staged file, the path as a Markdown code span,
      the change against the live checkout being added, unchanged, or changed (other bytes, type or mode; a different
      mode is named as `changed (live mode <mode>)`), and the same line for each live hook file the build lacks, as
      deleted, with the live hash, `-` for the blob id and the live mode. The live files are read without following
      a symlink: a symlinked parent folder, or a leaf that is not a regular file or symlink, is `changed (<why>)` or
      `deleted (<why>)` with `-` for its hash and mode. Prints the request's path. Once the day's
      request exists, no other build is staged that day. The install itself stays the product owner's; it can take
      each file's bytes from git objects by blob id.

The date is the local date of the server clock. Every git call runs without the system and global configuration,
replacement objects, lazy fetches (GIT_NO_LAZY_FETCH=1; a missing object is refused, naming it) and the caller's
GIT_* variables, and overrides no configuration (core.hooksPath included); in the live repository the script runs
only commands that read objects and refs. Nothing is written outside .plans/hook-builds/ and the temporary folder: every
output folder is opened from the toplevel down without following a symlink (a symlinked one is refused), and every
write, mode change, removal and rename is made relative to those open folders, so a folder replaced by a symlink
during the run is never followed. Every run holds an exclusive lock on .plans/hook-builds/.lock while it reads or
writes a day's builds or request, so a build is either listed in the day's request or refused.

PAUSE is a hook for the tests only: run_stage_hook_build.py's harness imports this module and sets it to a
callable(point, detail) that the run calls at after-checkout (detail: the scratch path), before-publish and
request-locked. The entry point never sets it and reads no environment for it.

Exit codes: 0 staged or written; 2 refused (usage, not a commit, not QA-passed, unsafe path or symlink, dirty scratch
worktree, checkout or published build differing from its tree, already staged, request already written, nothing
staged, a build not matching its commit or no longer QA-passed, symlinked output folder); 3 gh or git failed.
"""
import datetime
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata

HOOK_FOLDERS = [".claude/hooks", ".process/adapters/claude/hooks"]
OUTPUT = os.path.join(".plans", "hook-builds")
REQUEST = "install-request.md"
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
LOGIN = re.compile(r"[A-Za-z0-9-]+(\[bot\])?")
CONTEXT = "qa/pass"
ORIGIN_MAIN = "refs/remotes/origin/main"
GITHUB = "github.com"
INSTALL_LINE = ("The install itself stays the product owner's; no agent writes `.claude/hooks` or "
                "`.claude/settings*.json`.")
OBJECTS_LINE = ("Each listed file's bytes can be taken from git objects: `git cat-file blob <blob id>` in a "
                "checkout holding its build's commit.")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
LINK = "120000"
PRIVATE = 0o700
PAUSE = None  # tests only; see the module docstring


class Refused(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


class Mismatch(Exception):
    """A build or checkout that differs from its commit's tree; the caller names which."""


class Git:
    """Runs every git call without the system and global configuration, replacement objects or the caller's GIT_*
    variables. It overrides no configuration: the checkout happens in a fresh repository that has none of its own."""

    def __init__(self):
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1",
                        GIT_NO_LAZY_FETCH="1")

    def run(self, args, cwd, check=True, data=None):
        result = subprocess.run(["git", "--no-replace-objects"] + args, cwd=cwd, capture_output=True, input=data,
                                env=self.env)
        if check and result.returncode:
            raise Refused("git %s failed: %s" % (" ".join(args), result.stderr.decode("utf-8", "replace").strip()), 3)
        return result

    def text(self, args, cwd):
        return self.run(args, cwd).stdout.decode("utf-8", "surrogateescape")


def pause(point, detail=""):
    if PAUSE is not None:
        PAUSE(point, detail)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def hook_path(path):
    """A non-test path under one of the hook folders."""
    for folder in HOOK_FOLDERS:
        if path.startswith(folder + "/"):
            return "tests" not in path[len(folder) + 1:].split("/")[:-1]
    return False


def inside(path):
    """A file or folder path under one of the hook folders and in no tests folder."""
    for folder in HOOK_FOLDERS:
        if path.startswith(folder + "/"):
            return "tests" not in path[len(folder) + 1:].split("/")
    return False


def hook_paths(names):
    return sorted(n for n in names.split("\0") if n and hook_path(n))


def control(path):
    return any(unicodedata.category(c) == "Cc" for c in path)


def git_mode(info):
    """The git mode of an lstat result: 120000 for a symlink, 100755 when executable by its owner, else 100644."""
    if stat.S_ISLNK(info.st_mode):
        return LINK
    return "100755" if info.st_mode & stat.S_IXUSR else "100644"


def code_span(text):
    """The text as a Markdown code span, fenced by one more backtick than its longest run of them."""
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if longest else ""
    return fence + pad + text + pad + fence


# QA approval: a qa/pass commit status from an admin of the repository origin/main names.

def repository(git, toplevel):
    """The slug in .process/project.json at exactly refs/remotes/origin/main (show-ref --verify matches only that full
    name, so no tag or branch named origin/main can stand in for it)."""
    ref = git.run(["show-ref", "--verify", "--hash", ORIGIN_MAIN], toplevel, check=False)
    commit = ref.stdout.decode().strip()
    if ref.returncode or not SHA.fullmatch(commit):
        raise Refused("%s is missing; the repository is read from .process/project.json there" % ORIGIN_MAIN)
    shown = git.run(["cat-file", "blob", commit + ":.process/project.json"], toplevel, check=False)
    try:
        if shown.returncode:
            raise ValueError(shown.stderr.decode("utf-8", "replace").strip())
        slug = json.loads(shown.stdout.decode("utf-8"))["repository"]["slug"]
    except (ValueError, KeyError, TypeError) as error:
        raise Refused("cannot read repository.slug of .process/project.json at %s: %s" % (ORIGIN_MAIN, error))
    if not isinstance(slug, str) or not REPOSITORY.fullmatch(slug):
        raise Refused("repository.slug %r of .process/project.json at %s is not owner/name" % (slug, ORIGIN_MAIN))
    return slug


def gh_api(path, paginate=False, missing=None):
    command = ["gh", "api", "--hostname", GITHUB] + (["--paginate", "--slurp"] if paginate else []) + [path]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        if missing is not None and "HTTP 404" in result.stderr:
            return missing
        raise Refused("gh api %s failed: %s" % (path, result.stderr.strip()), 3)
    return json.loads(result.stdout)


def qa_cause(slug, sha):
    """Why the commit is not QA-passed, or None when it is."""
    pages = gh_api("repos/%s/commits/%s/statuses" % (slug, sha), paginate=True)
    statuses = [s for page in pages for s in page if isinstance(s, dict) and s.get("context") == CONTEXT]
    newest = "the newest %s status of commit %s in %s" % (CONTEXT, sha, slug)
    if not statuses:
        cause = "commit %s has no %s status in %s" % (sha, CONTEXT, slug)
    else:
        status = max(statuses, key=lambda s: (str(s.get("created_at") or ""), s.get("id") or 0))
        login = (status.get("creator") or {}).get("login")
        if status.get("state") != "success":
            cause = "%s is %s, not success" % (newest, status.get("state"))
        elif not isinstance(login, str) or not LOGIN.fullmatch(login):
            cause = "%s has no valid creator" % newest
        else:
            permission = gh_api("repos/%s/collaborators/%s/permission" % (slug, login),
                                missing={"permission": "none"}).get("permission")
            if permission == "admin":
                return None
            cause = "%s was created by %s, who has %s permission, not admin" % (newest, login, permission)
    return "%s; QA publishes it with gh api repos/%s/statuses/%s -f state=success -f context=%s" % (
        cause, slug, sha, CONTEXT)


def pull_requests(slug, sha):
    pulls = gh_api("repos/%s/commits/%s/pulls" % (slug, sha))
    numbers = sorted(p["number"] for p in pulls if isinstance(p, dict) and isinstance(p.get("number"), int))
    return ", ".join("#%d" % n for n in numbers) or "none"


# The commit's tree: the authority every build is checked against.

def tree_entries(git, toplevel, sha):
    """The commit's non-test hook blobs, path -> (git mode, bytes, blob id), read without replacement objects."""
    listed = git.run(["ls-tree", "-r", "-z", sha, "--"] + HOOK_FOLDERS, toplevel, check=False)
    if listed.returncode:
        raise Refused("the tree of commit %s cannot be read, an object is missing: %s"
                      % (sha, listed.stderr.decode("utf-8", "replace").strip()))
    blobs = []
    for record in listed.stdout.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        mode, kind, oid = meta.decode().split(" ")
        path = path.decode("utf-8", "surrogateescape")
        if kind == "blob" and hook_path(path):
            if control(path):
                raise Refused("the build of %s has a path with a control character: %r" % (sha, path))
            blobs.append((path, mode, oid))
    out = git.run(["cat-file", "--batch"], toplevel, data="".join(oid + "\n" for _, _, oid in blobs).encode()).stdout
    entries = {}
    at = 0
    for path, mode, oid in blobs:
        end = out.index(b"\n", at)
        header = out[at:end].split(b" ")
        if header[1:] == [b"missing"]:
            raise Refused("object %s (%s) of commit %s is missing from the repository" % (oid, path, sha))
        size = int(header[2])
        entries[path] = (mode, out[end + 1:end + 1 + size], oid)
        at = end + 1 + size + 1
    return entries


def check_links(sha, entries):
    """Refuses a symlink unless it resolves, one component at a time against the staged tree and through staged
    symlinks, to a staged regular file: no absolute target, no '..' above the tree, no component that is a symlink,
    a file or missing on the way, no folder or missing file at the end, and no cycle."""
    folders = {"/".join(p.split("/")[:i]) for p in entries for i in range(1, p.count("/") + 1)}
    for path, (mode, data, _) in sorted(entries.items()):
        if mode != LINK:
            continue
        target = data.decode("utf-8", "surrogateescape")

        def unsafe(reason):
            return Refused("the build of %s has an unsafe symlink %s -> %s, which %s" % (sha, path, target, reason))

        seen, current, link = {path}, path, target
        while True:
            if link.startswith("/"):
                raise unsafe("is absolute")
            parts = current.split("/")[:-1]
            # Every component but the very last raw one, an empty or "." suffix included, must be a folder:
            # lib/common.sh/ and lib/common.sh/. require common.sh to be one.
            components = link.split("/")
            resolved = None
            for i, component in enumerate(components):
                last = i == len(components) - 1
                if component in ("", "."):
                    continue
                if component == "..":
                    if not parts:
                        raise unsafe("leaves the staged hook files")
                    parts = parts[:-1]
                    if last:
                        raise unsafe("has no target")
                    continue
                candidate = "/".join(parts + [component])
                if candidate in entries:
                    if not last:
                        raise unsafe("goes through a symlink or file")
                    resolved = candidate
                elif candidate in folders and not last:
                    parts = parts + [component]
                else:
                    raise unsafe("has no target" if inside(candidate) else "leaves the staged hook files")
            if resolved is None:
                raise unsafe("has no target")
            if resolved in seen:
                raise unsafe("is a cycle")
            if entries[resolved][0] != LINK:
                break
            seen.add(resolved)
            current, link = resolved, entries[resolved][1].decode("utf-8", "surrogateescape")


def sums_text(entries):
    return "".join("%s  %s\n" % (sha256(entries[p][1]), p) for p in sorted(entries))


# Folder descriptors: every output path is reached from an open folder without following a symlink.

def open_dir(parent, name, shown, create=False, private=False):
    """Opens the folder `name` in the open folder `parent`, creating it first when asked; refuses a symlink.
    A private folder is created, and kept, with mode 0700."""
    if create:
        try:
            os.mkdir(name, PRIVATE if private else 0o777, dir_fd=parent)
        except FileExistsError:
            pass  # an existing entry is fine here: the open below accepts it only if it is a real folder
    try:
        fd = os.open(name, DIRECTORY, dir_fd=parent)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refused("output path %s is a symlink or leaves .plans/hook-builds" % shown)
        raise
    if private:
        os.fchmod(fd, PRIVATE)
    return fd


def exists(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def write_new(parent, name, data, mode=0o644):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=parent)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(), mode)
        f.write(data)


def read_file(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
    with os.fdopen(fd, "rb") as f:
        return f.read()


def remove_tree(parent, name):
    """Removes `name` in the open folder `parent` and everything under it, never following a symlink."""
    try:
        fd = os.open(name, DIRECTORY, dir_fd=parent)
    except FileNotFoundError:
        return
    except OSError as error:
        if error.errno not in (errno.ELOOP, errno.ENOTDIR):
            raise
        os.unlink(name, dir_fd=parent)
        return
    try:
        for entry in list(os.scandir(fd)):
            if entry.is_dir(follow_symlinks=False):
                remove_tree(fd, entry.name)
            else:
                os.unlink(entry.name, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent)


def walk_to(top, path, shown, create=False):
    """Opens the folder holding `path` (a relative path) from the open folder `top`; returns it and the name."""
    parts = path.split("/")
    fd = os.dup(top)
    for part in parts[:-1]:
        child = open_dir(fd, part, shown, create)
        os.close(fd)
        fd = child
    return fd, parts[-1]


def read_staged(folder, prefix=""):
    """Every entry under the open folder, path -> (git mode, bytes or link target), never following a symlink."""
    found = {}
    for entry in sorted(os.scandir(folder), key=lambda e: e.name):
        path = prefix + entry.name
        info = os.stat(entry.name, dir_fd=folder, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            found[path] = (LINK, os.readlink(entry.name, dir_fd=folder).encode("utf-8", "surrogateescape"))
        elif stat.S_ISDIR(info.st_mode):
            child = os.open(entry.name, DIRECTORY, dir_fd=folder)
            try:
                found.update(read_staged(child, path + "/"))
            finally:
                os.close(child)
        elif stat.S_ISREG(info.st_mode):
            found[path] = (git_mode(info), read_file(folder, entry.name))
        else:
            raise Mismatch("%s is not a file, folder or symlink" % path)
    return found


def verify(folder, entries, shown):
    """Raises Mismatch unless the open build folder's files and SHA256SUMS equal the commit's tree entries."""
    files = open_dir(folder, "files", shown)
    try:
        staged = read_staged(files)
    finally:
        os.close(files)
    missing, extra = sorted(set(entries) - set(staged)), sorted(set(staged) - set(entries))
    if missing or extra:
        raise Mismatch("missing %s, extra %s" % (", ".join(missing) or "none", ", ".join(extra) or "none"))
    for path in sorted(entries):
        if staged[path] != entries[path][:2]:
            raise Mismatch("%s differs in bytes, type or mode" % path)
    if read_file(folder, "SHA256SUMS").decode("utf-8", "surrogateescape") != sums_text(entries):
        raise Mismatch("SHA256SUMS differs")


class Output:
    """The day's output folders, opened from the toplevel down; paths are kept only to name them."""

    def __init__(self, toplevel, day):
        self.root = os.path.join(toplevel, OUTPUT)
        self.day = os.path.join(self.root, day)
        self.request = os.path.join(self.day, REQUEST)
        top = os.open(toplevel, os.O_RDONLY | os.O_DIRECTORY)
        try:
            plans = open_dir(top, ".plans", os.path.join(toplevel, ".plans"), create=True)
        finally:
            os.close(top)
        try:
            self.root_fd = open_dir(plans, "hook-builds", self.root, create=True)
        finally:
            os.close(plans)
        try:
            self.day_fd = open_dir(self.root_fd, day, self.day, create=True, private=True)
        except BaseException:
            os.close(self.root_fd)
            raise

    def locked(self):
        fd = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644, dir_fd=self.root_fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def close(self):
        os.close(self.day_fd)
        os.close(self.root_fd)


def copy_build(scratch, sha, entries, day_fd, name, shown):
    """Writes the scratch checkout's copy of each tree entry, SHA256SUMS and build.json into the new private folder
    `name`."""
    folder = open_dir(day_fd, name, shown, create=True, private=True)
    try:
        os.mkdir("files", dir_fd=folder)
        files = open_dir(folder, "files", shown)
        try:
            sums = []
            for path in sorted(entries):
                source = os.path.join(scratch, path)
                parent, leaf = walk_to(files, path, shown, create=True)
                try:
                    if os.path.islink(source):
                        link = os.readlink(source)
                        os.symlink(link, leaf, dir_fd=parent)
                        data = link.encode("utf-8", "surrogateescape")
                    else:
                        with open(source, "rb") as f:
                            data = f.read()
                        write_new(parent, leaf, data, os.lstat(source).st_mode & 0o777)
                finally:
                    os.close(parent)
                sums.append("%s  %s\n" % (sha256(data), path))
        finally:
            os.close(files)
        write_new(folder, "SHA256SUMS", "".join(sums).encode("utf-8", "surrogateescape"))
        build = {"commit": sha, "stagedAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                 "files": sorted(entries)}
        write_new(folder, "build.json", (json.dumps(build, indent=2) + "\n").encode())
    finally:
        os.close(folder)


def check_folder(day_fd, name, entries, shown, message):
    """Reopens the build folder without following a symlink and verifies it, refusing with the message."""
    folder = open_dir(day_fd, name, shown)
    try:
        verify(folder, entries, shown)
    except Mismatch as error:
        raise Refused("%s: %s" % (message, error))
    finally:
        os.close(folder)


def checkout(git, toplevel, sha, work):
    """Checks the commit out in a fresh repository in the run's temporary folder, which has no hooks, filters,
    fsmonitor, conditional includes or replace refs of its own; the live repository is only read. Returns its path.
    The temporary folder, and with it this repository, is removed when the run ends."""
    scratch = os.path.join(work, "scratch")
    git.run(["init", "--quiet", "--template=", scratch], work)
    git.run(["fetch", "--quiet", "--no-tags", "--no-write-fetch-head", toplevel, sha], scratch)
    git.run(["checkout", "--quiet", "--detach", sha], scratch)
    return scratch


def stage(git, toplevel, today, commit, work):
    resolved = git.run(["rev-parse", "--verify", "--quiet", "--end-of-options", commit + "^{commit}"], toplevel,
                       check=False)
    if resolved.returncode or commit.startswith("-"):
        raise Refused("%s is not a commit" % commit)
    sha = resolved.stdout.decode().strip()
    slug = repository(git, toplevel)
    output = Output(toplevel, today)
    build = os.path.join(output.day, sha)
    temporary = ".tmp-" + sha
    try:
        lock = output.locked()
        try:
            if exists(output.day_fd, REQUEST):
                raise Refused("the install request for %s is already written at %s; stage this build tomorrow"
                              % (today, output.request))
            if exists(output.day_fd, sha):
                raise Refused("commit %s is already staged at %s" % (sha, build))
            cause = qa_cause(slug, sha)
            if cause:
                raise Refused(cause)
            entries = tree_entries(git, toplevel, sha)
            check_links(sha, entries)
            scratch = checkout(git, toplevel, sha, work)
            pause("after-checkout", scratch)
            dirty = git.text(["status", "--porcelain", "--untracked-files=all"], scratch).strip("\n")
            if dirty:
                raise Refused("the scratch worktree of %s is dirty: %s" % (sha, "; ".join(dirty.split("\n")[:5])))
            remove_tree(output.day_fd, temporary)
            try:
                shown = os.path.join(output.day, temporary)
                copy_build(scratch, sha, entries, output.day_fd, temporary, shown)
                check_folder(output.day_fd, temporary, entries, shown,
                             "the scratch checkout of %s does not match its tree" % sha)
                pause("before-publish")
                os.rename(temporary, sha, src_dir_fd=output.day_fd, dst_dir_fd=output.day_fd)
                try:
                    check_folder(output.day_fd, sha, entries, build,
                                 "the published build of %s does not match its tree" % sha)
                except Refused:
                    remove_tree(output.day_fd, sha)
                    raise
            finally:
                remove_tree(output.day_fd, temporary)
        finally:
            os.close(lock)
    finally:
        output.close()
    return build


def checked_build(git, toplevel, slug, output, name):
    """One staged build verified against its commit's tree and QA-passed now: (stagedAt, sha, shown folder,
    pull requests, tree entries)."""
    shown = os.path.join(output.day, name)
    folder = open_dir(output.day_fd, name, shown)
    try:
        try:
            build = json.loads(read_file(folder, "build.json").decode("utf-8"))
        except (OSError, ValueError) as error:
            raise Refused("build %s does not match commit %s: build.json is unreadable (%s)" % (shown, name, error))
        commit = build.get("commit")
        try:
            if commit != name:
                raise Mismatch("its build.json names commit %s" % commit)
            entries = tree_entries(git, toplevel, name)
            check_links(name, entries)
            verify(folder, entries, shown)
        except (Mismatch, OSError) as error:
            raise Refused("build %s does not match commit %s: %s" % (shown, commit, error))
    finally:
        os.close(folder)
    cause = qa_cause(slug, name)
    if cause:
        raise Refused("build %s is not QA-passed: %s" % (shown, cause))
    return str(build.get("stagedAt", "")), name, shown, pull_requests(slug, name), entries


def builds(git, toplevel, slug, output):
    found = []
    for name in sorted(os.listdir(output.day_fd)):
        if SHA.fullmatch(name):
            found.append(checked_build(git, toplevel, slug, output, name))
    return sorted(found)


def live_entry(toplevel, path):
    """(digest, git mode, note) of a live hook path, only read, None when it is missing. The folders are walked from
    the toplevel with no-follow folder descriptors and the leaf is opened with O_NOFOLLOW and checked with fstat,
    so nothing is followed: a symlinked or non-folder parent, or a leaf that is not a regular file or symlink, is
    ("-", "-", note) with its own type. A symlink leaf is its target's digest and mode 120000."""
    parts = path.split("/")
    fd = os.open(toplevel, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for i, part in enumerate(parts[:-1]):
            try:
                child = os.open(part, DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                return None
            except OSError as error:
                if error.errno not in (errno.ELOOP, errno.ENOTDIR):
                    raise
                kind = "a symlink" if os.path.islink(os.path.join(toplevel, *parts[:i + 1])) else "not a folder"
                return "-", "-", "live folder %s is %s" % ("/".join(parts[:i + 1]), kind)
            os.close(fd)
            fd = child
        leaf = parts[-1]
        try:
            info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode):
            return sha256(os.readlink(leaf, dir_fd=fd).encode("utf-8", "surrogateescape")), LINK, None
        try:
            leaf_fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except OSError as error:
            if error.errno != errno.ELOOP:
                raise
            return "-", "-", "live path is a symlink"
        with os.fdopen(leaf_fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode):
                return "-", "-", "live path is not a regular file or symlink"
            return sha256(f.read()), git_mode(info), None
    finally:
        os.close(fd)


def change(staged, live):
    """The change a staged (digest, mode) makes to the live entry: bytes, type and mode all count, and a live path
    that cannot be read without following a symlink is changed, naming why."""
    if live is None:
        return "added"
    digest, mode, note = live
    if note:
        return "changed (%s)" % note
    if (digest, mode) == staged:
        return "unchanged"
    return "changed" if mode == staged[1] else "changed (live mode %s)" % mode


def request(git, toplevel, today):
    slug = repository(git, toplevel)
    output = Output(toplevel, today)
    try:
        lock = output.locked()
        try:
            pause("request-locked")
            if exists(output.day_fd, REQUEST):
                raise Refused("an install request for %s already exists at %s (at most one a day)"
                              % (today, output.request))
            staged = builds(git, toplevel, slug, output)
            if not staged:
                raise Refused("no hook build is staged for %s" % today)
            live = hook_paths(git.text(["ls-tree", "-r", "-z", "--name-only", "HEAD", "--"] + HOOK_FOLDERS,
                                       toplevel))
            unsafe = [path for path in live if control(path)]
            if unsafe:
                raise Refused("the live checkout has a hook path with a control character: %r" % unsafe[0])
            lines = ["# Hook install request for %s" % today, ""]
            for _, sha, folder, pulls, entries in staged:
                lines += ["## Build %s" % sha, "", "- Commit: %s" % sha, "- PR: %s" % pulls,
                          "- Staged folder: %s" % folder, ""]
                for path in sorted(entries):
                    mode, data, oid = entries[path]
                    digest = sha256(data)
                    lines.append("- %s %s %s %s %s" % (code_span(path), digest, oid, mode,
                                                       change((digest, mode), live_entry(toplevel, path))))
                for path in live:
                    current = live_entry(toplevel, path)
                    if path not in entries and current is not None:
                        note = " (%s)" % current[2] if current[2] else ""
                        lines.append("- %s %s - %s deleted%s" % (code_span(path), current[0], current[1], note))
                lines.append("")
            lines += [OBJECTS_LINE, "", INSTALL_LINE, ""]
            write_new(output.day_fd, REQUEST, "\n".join(lines).encode("utf-8", "surrogateescape"))
        finally:
            os.close(lock)
    finally:
        output.close()
    return output.request


def main(argv):
    if len(argv) != 1 or not argv[0]:
        raise Refused("usage: stage-hook-build.sh <commit> | stage-hook-build.sh --request")
    work = tempfile.mkdtemp(prefix="stage-hook-build-")
    try:
        git = Git()
        toplevel = git.text(["rev-parse", "--show-toplevel"], os.getcwd()).strip()
        today = datetime.date.today().isoformat()
        if argv[0] == "--request":
            return request(git, toplevel, today)
        return stage(git, toplevel, today, argv[0], work)
    finally:
        shutil.rmtree(work, True)


def cli(argv):
    """Runs main, printing its path; returns the exit code."""
    try:
        print(main(argv))
        return 0
    except Refused as error:
        sys.stderr.write("stage-hook-build: %s\n" % error)
        return error.code


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
