"""Bring a Task's base up to the project's default branch before a developer is given its checkout.

Workers are offline: they have no remote and no default-branch object, so they cannot rebase or merge main themselves.
A Task whose branch was created days ago would otherwise keep that base for good, and whatever main gained since
(files the Task's criteria name, changes its reviewers must see) would stay invisible to its developer and reviewers.

Before every development dispatch the process reads the default branch's head and, when main holds commits the Task's
head lacks, merges it into the Task's head itself: a merge commit (never a rebase, so a published branch is only ever
extended), authored and committed as the process, in a repository of its own. A clean merge is the developer's start
and is recorded on the Task (`baseRefreshed`). A conflicting merge is not forced: the developer is given the Task's
head with main's commit as the local ref `refs/process/main`, and merges and resolves it offline (`baseConflict`).
The developer's delivered head contains the merge, so the reviewers, built from it, see what main has.

Paths the criteria or plan name that the refreshed head lacks are recorded (`baseMissing`) and said to the developer in
one sentence of the brief; nothing is held."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .base_merge import TREE, default_head, merged_tree, store
from .dispatch import Refused
from .task_source import materialize_source
from .train_source import git

MAIN_REF = "refs/process/main"
HEAD_REF = "refs/process/base-refresh"
CITED = re.compile(r"`([A-Za-z0-9_.@-][A-Za-z0-9_./@+-]*)`")


def plain_source(cfg, state, issue):
    """Where the Task's developer would start with no refresh: its delivered head, else the base it was admitted on."""
    from .worker_receipts import plain_source as plain
    return plain(cfg, state, issue)


def record_for(task, revision):
    """The refresh (clean or conflicting) this Task holds for the commit `revision`, or None. It applies only while the
    Task is in development, to the very commit it was measured on."""
    if task.get("stage") != "development":
        return None
    for name in ("baseRefreshed", "baseConflict"):
        found = task.get(name)
        if found and found.get("head") == revision:
            return dict(found, clean=name == "baseRefreshed")
    return None


def repository(cfg, found):
    return store(cfg)/("refresh-"+found["key"]+".git")


def apply(cfg, task, plain):
    """The source the developer is given: `plain` itself, the process's merge of main into it, or `plain` with main's
    commit carried along for the developer to merge."""
    if not (task.get("baseRefreshed") or task.get("baseConflict")):
        return plain
    found = record_for(task, plain["revision"])
    if not found:
        return plain
    repo = repository(cfg, found)
    if not repo.is_dir() or git(repo, "rev-parse", "--verify", HEAD_REF+"^{commit}") != (found["merge"] if found["clean"] else found["head"]):
        raise Refused("the prepared refresh of the base is missing")
    if found["clean"]:
        return dict(repository=str(repo), revision=found["merge"], verifiedHistory=True, refreshedFrom=found["head"])
    return dict(repository=str(repo), revision=found["head"], verifiedHistory=True, main=found["base"], refreshedFrom=found["head"])


def key_of(head, base):
    return hashlib.sha256(f"{head}\0{base}".encode()).hexdigest()[:40]


def measure(cfg, source, head, base, branch, trailer, *, cache=materialize_source):
    """None when `base` is already in `head`; else what bringing it in takes: a clean merge commit (`merge`), or the
    files left in conflict (no merge commit). Reproducible: the commit depends only on its parents."""
    root = store(cfg)
    main = cache(cfg, dict(ref="refs/heads/"+branch, revision=base))
    key = key_of(head, base)
    final = root/("refresh-"+key+".git")
    with (root/"lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=root) as private:
            repo = Path(private)/"refresh.git"
            git(root, "init", "--quiet", "--bare", "--template=", "--object-format="+("sha1" if len(head) == 40 else "sha256"), repo)
            for origin, revision in ((source, head), (main, base)):
                git(repo, "fetch", "--no-tags", "--no-write-fetch-head", "--update-shallow",
                    Path(origin["repository"]).resolve(strict=True).as_uri(), revision)
            if subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", base, head], capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=120).returncode == 0:
                return None
            tree, files = merged_tree(repo, head, base)
            git(repo, "update-ref", MAIN_REF, base)
            if files:
                git(repo, "update-ref", HEAD_REF, head)
                result = dict(key=key, head=head, base=base, files=files, merge=None)
            else:
                if git(repo, "ls-remote", Path(source["repository"]).resolve().as_uri(), "refs/notes/agent"):
                    git(repo, "fetch", "--no-tags", "--no-write-fetch-head", Path(source["repository"]).resolve().as_uri(),
                        "refs/notes/agent:refs/notes/agent")
                when = git(repo, "show", "-s", "--format=%ct", base)+" +0000"
                message = (f"Merge {branch} at {base[:12]} into the task branch\n\n"
                           f"The process merged {branch} into this branch before the next development turn, so that "
                           "the files and changes it gained since the branch was created are present.\n\n"+trailer)
                env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
                env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="Process",
                           GIT_AUTHOR_EMAIL="process@localhost", GIT_COMMITTER_NAME="Process",
                           GIT_COMMITTER_EMAIL="process@localhost", GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
                made = subprocess.run(["git", "--no-replace-objects", "-C", str(repo), "commit-tree", tree, "-p", head, "-p", base],
                                      input=message.encode(), capture_output=True, env=env, timeout=120)
                merge = made.stdout.decode().strip()
                if made.returncode or not TREE.fullmatch(merge):
                    raise Refused("the merge with the default branch could not be recorded")
                git(repo, "update-ref", HEAD_REF, merge)
                result = dict(key=key, head=head, base=base, files=[], merge=merge)
            if not final.exists():
                shutil.move(str(repo), str(final))
            return result


def cited(line, writes):
    """The repository paths one line names in backticks that the Task's work does not write."""
    named = []
    for token in CITED.findall(line):
        path = token.rstrip("/")
        if ("/" not in token or token.startswith(("refs/", ".process/", "/")) or ".." in path.split("/")
                or any(c in token for c in "*?<>$") or not re.search(r"[A-Za-z]", path)):
            continue
        if "." not in path.rsplit("/", 1)[-1] and not token.endswith("/"):
            continue
        if any(path == w or path.startswith(w.rstrip("/")+"/") or w.startswith(path+"/") for w in writes):
            continue
        if path not in named:
            named.append(path)
    return named


def inputs(cfg, task, text, writes):
    """The repository paths the Task needs to exist: those its written criteria name and its work does not write, and
    those its approved plan names beside them (in the same two leading directories). The plan's other paths (built
    output, files relative to another folder) are the plan's own business and never hold a dispatch."""
    required = [path for line in task.get("criteria", []) for path in cited(line, writes)]
    roots = {"/".join(path.split("/")[:2]) for path in required}
    beside = [path for path in cited(text or "", writes) if "/".join(path.split("/")[:2]) in roots]
    return [*dict.fromkeys([*required, *beside])]


def missing(repo, revision, paths):
    """Those of `paths` that are neither a file nor a directory at `revision`."""
    absent = []
    for path in paths:
        found = subprocess.run(["git", "--no-replace-objects", "-C", str(repo), "cat-file", "-e", f"{revision}:{path}"],
                               capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        if found.returncode:
            absent.append(path)
    return absent


def scope_involved(files, scope):
    """Whether a file left in conflict is one the approved plan writes (so resolving it is ordinary work)."""
    return any(name in scope or any(name.startswith(entry.rstrip("/")+"/") for entry in scope) for name in files)


def brief(task, revision):
    """What the developer is told when the process refreshed the base this turn starts on."""
    found = record_for(task, revision)
    if not found:
        return ""
    if found["clean"]:
        return (f"\nThe process merged main {found['base'][:7]} into this branch before your turn: the files and changes "
                "main gained since the branch was created are in your checkout. Do not merge or rebase it again, and "
                "do not treat what came from main as your change.")
    return (f"\nMain moved to {found['base'][:7]} and conflicts with this branch in {', '.join(found['files'])}. Your "
            f"repository holds main's commit as the local ref {MAIN_REF} (you are offline; there is no remote). Run "
            f"`git merge {MAIN_REF}`, resolve the conflicts within the approved plan's scope, remove every conflict "
            "marker, run the project's checks and commit the result. Do not rebase or reset, and do not change anything "
            "else on account of main.")


def missing_note(task, revision):
    """The one sentence a developer is told when paths the criteria or plan name are not in the repository the turn
    starts on, or "". Nothing is held: the developer reports a blocker only if its work needs them."""
    found = task.get("baseMissing") or {}
    if not found.get("paths") or revision not in (found.get("head"), found.get("start")):
        return ""
    return (f"\nThese paths named by the criteria or plan are not in the repository at {found['main'][:7]}: "
            f"{', '.join(found['paths'])}; if your work needs them and does not create them, report that as a blocker "
            "naming the Task that should create them.")



STALE = re.compile(r"\b(?:base|rebase|predates|stale|no main object|merge main|main at or after)\b", re.IGNORECASE)
LOST = ("referred-to-owner", "revision-required", "exhausted", "interrupted")
GRACE = 600


def held_for_base(task):
    """Whether this Task is parked for process repair by a Governor ruling or a stop that cites a stale base: nothing
    in the team can repair it, and the process does by bringing the base up to the default branch."""
    own = task.get("ownerDecision") or {}
    if (task.get("stage") != "owner-decision" or task.get("active") or not own.get("defect") or own.get("governor") != "stop"
            or own.get("resume") != "development" or own.get("productQuestion") or own.get("ownerChoice")):
        return False
    rulings = [row for row in task.get("governorRulings", []) if row.get("stage") == "stop"]
    said = " ".join(str(part) for part in (own.get("stopped"), own.get("reason"),
                                           *(rulings[-1:] and [rulings[-1].get("reason"), rulings[-1].get("statement")])) if part)
    return bool(STALE.search(said))


def due(task):
    """Whether the Task's next development turn is owed a look at the base."""
    if task.get("active") or not task.get("approvedPlan") or not (task.get("artifact") or (task.get("launchAdmission") or {}).get("source")):
        return False
    if task.get("stage") != "development":
        return held_for_base(task)
    return not (task.get("baseMerge") and task.get("gateCorrection"))


def writes_of(task):
    return [*((task.get("launchAdmission") or {}).get("writeFiles") or (task.get("resources") or {}).get("files") or [])]


def lost_turns(state, issue, task):
    """The development turns that ended without a delivered change before the base was brought up to date: each was
    sent to a checkout that lacked what main holds, and is credited as a turn lost to a fault of the process."""
    if task.get("artifact"):
        return []
    return [key for key in state.get("stages", {}).get(f"{issue}/development", [])
            if (state["actions"].get(key) or {}).get("disposition") in LOST and key not in task.get("processFaultTurns", [])]


def refresh_task(cfg, state, issue, main, now, *, make=measure, plain=plain_source, lane_of=None, text_of=None,
                 absent_of=None, branch="main"):
    """The changes to record on Task `issue` so that its next development turn starts on a base that holds `main`
    (`measure`, `inputs`, `missing`), or None when nothing needs recording. Nothing is written here."""
    task = state["tasks"][str(issue)]
    source = plain(cfg, state, issue)
    head = source["revision"]
    plan = task.get("approvedPlan")
    seen = task.get("baseChecked") or {}
    if (seen.get("head"), seen.get("main"), seen.get("plan")) == (head, main, plan):
        return None
    if lane_of is None:
        from .scope_intake import delivery_lane as lane_of
    from .base_merge import trailer_for
    made = make(cfg, source, head, main, branch, trailer_for(issue, lane_of(cfg, task)))
    changes = dict(baseChecked=dict(head=head, main=main, plan=plan, at=now), baseRefreshed=None, baseConflict=None)
    if made:
        found = dict(head=head, base=main, main=main, key=made["key"], at=now)
        if made["merge"]:
            changes["baseRefreshed"] = dict(found, merge=made["merge"])
        else:
            changes["baseConflict"] = dict(found, files=made["files"],
                                           involved=scope_involved(made["files"], writes_of(task)))
            if not changes["baseConflict"]["involved"]:
                # Main moved under the branch and the conflict is in files this plan does not write: the turn that
                # resolves it is the process's fault, not the Task's own (the turn is added back).
                turns = dict(task.get("ownerTurns", {}))
                turns["development"] = turns.get("development", 0) + 1
                changes["ownerTurns"] = turns
    absent, tip = [], source
    if absent_of is not None:
        tip = apply(cfg, dict(task, stage="development", baseRefreshed=changes["baseRefreshed"],
                              baseConflict=changes["baseConflict"]), source)
        absent = absent_of(tip, inputs(cfg, task, text_of(task) if text_of else "", writes_of(task)))
    changes["baseMissing"] = dict(main=main, head=head, start=tip["revision"], paths=absent) if absent else None
    changes["_refreshed"] = bool(made)
    return changes


def record(state, issue, changes, now):
    """Write `refresh_task`'s changes to the live journal state: the record itself, the turns the stale base cost the
    Task as process-fault turns, and, for a Task parked on that cause, its return to development."""
    task = state["tasks"][str(issue)]
    refreshed = changes.pop("_refreshed")
    parked = held_for_base(task)
    if refreshed or parked and any(changes.get(name) for name in ("baseRefreshed", "baseConflict")):
        lost = lost_turns(state, issue, task)
        if lost:
            changes["processFaultTurns"] = [*task.get("processFaultTurns", []), *lost]
    for name, value in changes.items():
        if value is None:
            task.pop(name, None)
        else:
            task[name] = value
    if parked and refreshed:
        from .owner_stop import resume
        resume(state, issue, task, grant=0)
        task.pop("slotResumed", None)
        task.update(slotWait=now)
    return refreshed

