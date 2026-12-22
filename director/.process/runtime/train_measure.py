"""What a train build spends its seconds on, and what it does not need to measure again.

A Ready pull request's measurement (does its block validate, is a security review owed) depends on a known set of
things: its head, its description and comments (the pull request's `updatedAt`), the hosted checks on its head, the
default branch's head, the head of the signed process state, and the kit's own validator. While all of those are what
they were, the measurement is what it was: an unchanged member costs one batched read, not the validator's dozens of
requests. A measurement that ran out of time ("not ready this build") is never kept."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from .registration import VALIDATOR_SCRIPTS

# Seconds a measurement is kept. Builds are an hour apart, and a build may start minutes late or be resumed by a later
# worker, so a measurement must outlive two builds to be served to the next one at all; what can change it (head,
# description, checks, default branch, signed state, agent notes, the kit's validator) is in its key, so the limit only
# bounds what the key cannot see.
TTL = 7500
# The pull requests that already ride this slot's draft train: measured before the other Ready candidates.
FIRST = frozenset()
NOTES = "refs/notes/agent"
# The directory the broker's cache holds measurements in; set for the span of one scheduled check, None otherwise.
MEASURED_DIR = None
# Seconds each phase of the last build took, and how many members were measured.
PHASES = {}
KIT_FILES = tuple("scripts/"+name for name in VALIDATOR_SCRIPTS)+("runtime/metadata_assessment.py",)
STATE_BRANCH = "process-state"
FINGERPRINT = """query($owner:String!,$name:String!,$main:String!,$state:String!,$notes:String!%s){repository(owner:$owner,name:$name){
  main: ref(qualifiedName:$main){target{oid}} state: ref(qualifiedName:$state){target{oid}}
  notes: ref(qualifiedName:$notes){target{oid}} %s}}"""
MEMBER = ("p%d: pullRequest(number:%d){headRefOid updatedAt body commits(last:1){nodes{commit{oid "
          "statusCheckRollup{state}}}}}")


def timed(phase):
    """A context manager that adds the seconds it spans to PHASES[phase]."""
    from contextlib import contextmanager

    @contextmanager
    def span():
        began = time.monotonic()
        try:
            yield
        finally:
            PHASES[phase] = PHASES.get(phase, 0)+time.monotonic()-began
    return span()


def kit_digest(kit=None):
    root = Path(kit) if kit else Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for name in KIT_FILES:
        try:
            digest.update((root/name).read_bytes())
        except OSError:
            digest.update(b"-")
    return digest.hexdigest()


def fingerprints(binding, numbers, read):
    """{pull request: key} from one GraphQL read of every member, or {} when it cannot be read. The validator reads the
    agent notes, and the process's own backfill writes a note without moving the pull request's `updatedAt`: the head of
    the notes is in every key, so a new note measures every member again."""
    owner, name = binding["slug"].split("/", 1)
    fields = " ".join(MEMBER % (n, n) for n in sorted(set(numbers)))
    document = FINGERPRINT % ("", fields)
    try:
        data = read(["api", "graphql", "-f", "query="+document, "-f", "owner="+owner, "-f", "name="+name,
                     "-f", "main=refs/heads/"+binding["branch"], "-f", "state=refs/heads/"+STATE_BRANCH, "-f", "notes="+NOTES])
        repository = data["data"]["repository"]
        base = [((repository.get(key) or {}).get("target") or {}).get("oid") for key in ("main", "state", "notes")]
        kit = kit_digest()
        found = {}
        for number in numbers:
            row = repository["p%d" % number]
            commit = (((row.get("commits") or {}).get("nodes") or [{}])[0].get("commit") or {})
            found[number] = hashlib.sha256(json.dumps(
                [number, row["headRefOid"], row["updatedAt"], hashlib.sha256((row.get("body") or "").encode()).hexdigest(),
                 (commit.get("statusCheckRollup") or {}).get("state"), base, kit]).encode()).hexdigest()
        return found
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError, subprocess.SubprocessError, Exception):
        return {}


def remembered(number, key, now=None):
    """(True, answer) when this member was measured under this key lately."""
    if not MEASURED_DIR:
        return False, None
    try:
        held = json.loads((Path(MEASURED_DIR)/("measured-%d.json" % number)).read_text())
        if held["key"] == key and (now or time.time())-held["at"] < TTL:
            return True, held["answer"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return False, None


def remember(number, key, answer, now=None):
    if not MEASURED_DIR or not key:
        return
    try:
        folder = Path(MEASURED_DIR)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        with tempfile.NamedTemporaryFile("w", dir=folder, prefix=".m-", delete=False) as handle:
            json.dump(dict(key=key, at=now or time.time(), answer=answer), handle)
        os.replace(handle.name, folder/("measured-%d.json" % number))
    except OSError:
        pass


def prefetch_notes(root, run=subprocess.run):
    """Fetch the remote notes into the checkout once for every validator that reads it. True when they are there."""
    try:
        listed = run(["git", "-C", root, "ls-remote", "origin", "refs/notes/agent"], capture_output=True, text=True,
                     stdin=subprocess.DEVNULL, timeout=60)
        if listed.returncode:
            return False
        if not listed.stdout.strip():
            return run(["git", "-C", root, "update-ref", "-d", "refs/notes/agent-remote"], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=60).returncode == 0
        return run(["git", "-C", root, "fetch", "--no-tags", "--quiet", "origin", "+refs/notes/agent:refs/notes/agent-remote"],
                   capture_output=True, stdin=subprocess.DEVNULL, timeout=120).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def report(slot=None, count=0):
    """The one line a build leaves about where its seconds went."""
    p = PHASES
    return ("Train build %s: %d candidates measured in %d s (clone %d, metadata %d, notes %d, threads %d, assembly %d)" % (
        (slot or "").rsplit("/", 1)[-1], count, sum(p.values()), p.get("clone", 0), p.get("metadata", 0), p.get("notes", 0),
        p.get("threads", 0), p.get("assembly", 0)))
