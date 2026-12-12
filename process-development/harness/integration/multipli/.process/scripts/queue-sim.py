"""queue-sim: replay every open pull request's head onto the default branch's head, in creation order, in a scratch
repository under $TMPDIR, and report each PR's first conflict with its files. It changes no branch: the scratch
repository borrows the checkout's objects read-only (objects/info/alternates), fetches into its own refs, merges with
`git merge-tree --write-tree` (git 2.43 or later, for its -X option) and is removed at the end.

Values come from .process/project.json at the repository root. Its optional `repository` key names the code-host
repository (`slug`, passed to `gh pr list --repo`) and the default branch (`defaultBranch`). Without that key, gh
infers the repository from the checkout and the default branch is origin's HEAD. No other key is read. Each PR's
head is fetched from origin as refs/pull/<number>/head.

Output, one line per PR in creation order (createdAt, then number), after a header line:
  #<n> <head> replay=clean|conflict onto-<branch>=clean|conflict github=<mergeable>/<mergeStateStatus>[ inherited=#<m>]
replay is the merge onto the branch plus every clean PR ahead of it; onto-<branch> is the merge onto the branch alone,
the merge the code host checks. A conflicting PR is left out of the replay, and its next line lists its conflicting
files. inherited=#<m> marks a PR that only inherits PR #<m>'s conflict: #<m> conflicted earlier, its head is an
ancestor of this head, and once #<m> merges onto the same replay with each of its conflicts resolved its own way
(merge-tree -X theirs), this head merges onto that result cleanly. A PR the code host reports DIRTY or
CONFLICTING whose head git merges onto the branch cleanly gets a flag line with the fix. The last line counts each
outcome.

A SIGINT, SIGTERM or SIGHUP removes the scratch repository, prints `queue-sim: interrupted by <signal>` and exits 128
plus the signal's number. These signals are blocked while allocating the directory and restoring their previous
mask happens inside the cleanup block, so even an interruption before mkdtemp returns cannot leave it behind.

Exit codes: 0 every PR replays cleanly; 1 a PR conflicts (inherited included); 2 bad arguments, a project.json that
is missing, unreadable or of the wrong shape, gh output that isn't a JSON list of PRs, a TMPDIR that is set but isn't
a writable existing folder, or a gh, git or fetch failure, with one line on stderr.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile

GH_FIELDS = "number,title,headRefName,headRefOid,createdAt,mergeable,mergeStateStatus"
IDENTITY = ["-c", "user.name=queue-sim", "-c", "user.email=queue-sim@localhost.invalid"]
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Failure(Exception):
    """A failure that exits 2 with its message."""


class Interrupted(Exception):
    """A SIGINT, SIGTERM or SIGHUP, raised where the script is, so the scratch repository is still removed."""


def interrupt(signum, frame):
    raise Interrupted(signum)


def local_env_names():
    """The variables git names as local to one repository (GIT_DIR and the like)."""
    result = subprocess.run(["git", "rev-parse", "--local-env-vars"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode != 0:
        raise Failure("git rev-parse --local-env-vars failed")
    return set(result.stdout.split())


_SCRATCH_ENV = []


def scratch_env():
    """The caller's environment without git's local variables, so a scratch git call stays in its own folder."""
    if not _SCRATCH_ENV:
        drop = local_env_names()
        _SCRATCH_ENV.append({name: value for name, value in os.environ.items() if name not in drop})
    return _SCRATCH_ENV[0]


def run(argv, cwd=None, codes=(0,), env=None, text=True):
    """The finished process; text=False keeps stdout as bytes, with no newline translation."""
    result = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=text)
    if result.returncode not in codes:
        stderr = result.stderr if text else os.fsdecode(result.stderr)
        message = (stderr.strip().splitlines() or ["exit %d" % result.returncode])[-1]
        raise Failure("%s failed: %s" % (" ".join(argv[:3]), message))
    return result


def git(repo, *args, **kwargs):
    return run(["git", "-C", repo] + list(args), **kwargs)


def git_path(repo, *args):
    """The one path a git command prints, whole: only git's terminating newline is dropped, and the bytes are decoded
    as the file system names them."""
    out = git(repo, *args, text=False).stdout
    return os.fsdecode(out[:-1] if out.endswith(b"\n") else out)


def scratch_git(scratch, *args, **kwargs):
    return git(scratch, *args, env=scratch_env(), **kwargs)


def load_project(root):
    """project.json's `repository` object ({} without the key); a wrong type exits 2."""
    path = os.path.join(root, ".process", "project.json")
    if not os.path.isfile(path):
        raise Failure("no .process/project.json in %s" % root)
    try:
        with open(path) as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise Failure("cannot read .process/project.json: %s" % error)
    if not isinstance(project, dict):
        raise Failure(".process/project.json is not a JSON object")
    scripts = os.path.dirname(os.path.realpath(__file__))
    if os.path.isfile(os.path.join(scripts, "..", "config.json")):
        sys.path.insert(0, scripts)
        from train_project import effective_project
        project = effective_project(project)
    repository = project.get("repository", {})
    if not isinstance(repository, dict):
        raise Failure(".process/project.json: repository is not an object")
    for key in ("slug", "defaultBranch"):
        if key in repository and not (isinstance(repository[key], str) and repository[key]):
            raise Failure(".process/project.json: repository.%s is not a non-empty string" % key)
    return repository


def is_pr(pr):
    return (isinstance(pr, dict) and isinstance(pr.get("number"), int) and not isinstance(pr["number"], bool)
            and isinstance(pr.get("createdAt"), str))


def open_prs(root, slug):
    argv = ["gh", "pr", "list"] + (["--repo", slug] if slug else []) + [
        "--state", "open", "--limit", "1000", "--json", GH_FIELDS]
    result = subprocess.run(argv, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode != 0:
        message = (result.stderr.strip().splitlines() or ["exit %d" % result.returncode])[-1]
        raise Failure("gh pr list failed: %s" % message)
    try:
        prs = json.loads(result.stdout)
    except ValueError as error:
        raise Failure("gh pr list output is not JSON: %s" % error)
    if not isinstance(prs, list):
        raise Failure("gh pr list output is not a JSON list")
    if not all(is_pr(pr) for pr in prs):
        raise Failure("gh pr list output has a PR without an integer number and a string createdAt")
    return sorted(prs, key=lambda pr: (pr["createdAt"], pr["number"]))


def scratch_parent():
    """$TMPDIR when set (it must be an existing folder), else None for tempfile's default."""
    parent = os.environ.get("TMPDIR")
    if parent is not None and not os.path.isdir(parent):
        raise Failure("TMPDIR is not an existing folder: %s" % parent)
    return parent


def default_branch(root, url):
    for line in git(root, "ls-remote", "--symref", url, "HEAD").stdout.splitlines():
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            return line[len("ref: refs/heads/"):-len("\tHEAD")]
    raise Failure("origin has no HEAD branch; add repository.defaultBranch to .process/project.json")


def merge(scratch, ours, theirs, *options):
    """(tree, conflicting files) of merging theirs into ours, with merge-tree's `options` (such as -X theirs)."""
    result = scratch_git(scratch, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", *options,
                         ours, theirs, codes=(0, 1))
    fields = [field for field in result.stdout.split("\0") if field]
    if result.returncode == 0:
        return fields[0], []
    return fields[0], sorted(set(fields[1:]))


def commit_merge(scratch, tree, ours, theirs, message):
    """The commit of a merge's tree, with parents ours and theirs."""
    return scratch_git(scratch, *(IDENTITY + ["commit-tree", tree, "-p", ours, "-p", theirs,
                                              "-m", message])).stdout.strip()


def is_ancestor(scratch, older, newer):
    return scratch_git(scratch, "merge-base", "--is-ancestor", older, newer, codes=(0, 1)).returncode == 0


def inherits(scratch, tip, earlier, head):
    """Whether head's conflict onto tip only inherits the conflict of earlier, an earlier conflicting head: earlier is
    an ancestor of head and, once earlier merges onto tip with each of its conflicts resolved its own way (-X theirs),
    head merges onto that result cleanly."""
    if not is_ancestor(scratch, earlier, head):
        return False
    resolved = commit_merge(scratch, merge(scratch, tip, earlier, "-X", "theirs")[0], tip, earlier,
                            "queue-sim: resolved")
    return not merge(scratch, resolved, head)[1]


def github_dirty(pr):
    return pr.get("mergeStateStatus") == "DIRTY" or pr.get("mergeable") == "CONFLICTING"


def replay(scratch, base_name, base, prs, heads):
    counts = {"clean": 0, "conflict": 0, "inherited": 0, "flag": 0}
    conflicted = []
    tip = base
    for pr in prs:
        number, head = pr["number"], heads[pr["number"]]
        tree, files = merge(scratch, tip, head)
        onto_files = files if tip == base else merge(scratch, base, head)[1]
        inherited = None
        if not files:
            tip = commit_merge(scratch, tree, tip, head, "queue-sim #%d" % number)
            counts["clean"] += 1
        else:
            inherited = next((m for m, m_head in conflicted if inherits(scratch, tip, m_head, head)), None)
            counts["inherited" if inherited else "conflict"] += 1
            conflicted.append((number, head))
        print("#%d %s replay=%s onto-%s=%s github=%s/%s%s" % (
            number, head[:7], "conflict" if files else "clean", base_name, "conflict" if onto_files else "clean",
            pr.get("mergeable") or "UNKNOWN", pr.get("mergeStateStatus") or "UNKNOWN",
            " inherited=#%d" % inherited if inherited else ""))
        if files:
            print("  conflict files: " + ", ".join(files))
        if github_dirty(pr) and not onto_files:
            counts["flag"] += 1
            print("  flag: GitHub DIRTY, git clean: merge current %s into %s (merge only, no other edit) and push"
                  % (base_name, pr.get("headRefName") or "its branch"))
    print("%d PRs: %d clean, %d conflict, %d inherited, %d GitHub DIRTY with git clean" % (
        len(prs), counts["clean"], counts["conflict"], counts["inherited"], counts["flag"]))
    return 1 if counts["conflict"] or counts["inherited"] else 0


def simulate(root):
    parent = scratch_parent()
    repository = load_project(root)
    prs = open_prs(root, repository.get("slug"))
    url = git_path(root, "remote", "get-url", "origin")
    if "://" not in url and ":" not in url.split("/", 1)[0] and not os.path.isabs(url):
        url = os.path.join(root, url)  # a relative local path names a folder next to the checkout, not the scratch one
    base_name = repository.get("defaultBranch") or default_branch(root, url)
    objects = os.path.join(git_path(root, "rev-parse", "--path-format=absolute", "--git-common-dir"), "objects")
    scratch = None
    try:
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
        try:
            scratch = tempfile.mkdtemp(prefix="queue-sim-", dir=parent)
        except OSError as error:
            raise Failure("cannot make a scratch repository in TMPDIR: %s" % error)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        scratch_git(scratch, "init", "-q", "--bare")
        try:
            with open(os.path.join(scratch, "objects", "info", "alternates"), "w") as f:
                f.write(objects + "\n")
        except OSError as error:
            raise Failure("cannot link the scratch repository to the objects: %s" % error)
        refspecs = ["+refs/heads/%s:refs/queue/base" % base_name] + [
            "+refs/pull/%d/head:refs/queue/pr/%d" % (pr["number"], pr["number"]) for pr in prs]
        scratch_git(scratch, "fetch", "-q", "--no-tags", url, *refspecs)
        base = scratch_git(scratch, "rev-parse", "refs/queue/base").stdout.strip()
        heads = {pr["number"]: scratch_git(scratch, "rev-parse", "refs/queue/pr/%d" % pr["number"]).stdout.strip()
                 for pr in prs}
        print("queue-sim: %d open PRs onto %s at %s, in creation order" % (len(prs), base_name, base[:7]))
        return replay(scratch, base_name, base, prs, heads)
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


def main(argv):
    if argv:
        sys.stderr.write("usage: queue-sim\n")
        return 2
    for signum in STOP_SIGNALS:
        signal.signal(signum, interrupt)
    try:
        root = git_path(os.getcwd(), "rev-parse", "--show-toplevel")
        return simulate(root)
    except Failure as error:
        sys.stderr.write("queue-sim: %s\n" % error)
        return 2
    except Interrupted as error:
        signum = error.args[0]
        sys.stderr.write("queue-sim: interrupted by %s\n" % signal.Signals(signum).name)
        return 128 + signum


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
