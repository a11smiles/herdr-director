"""Answer the review comments on the process's own validator update pull request.

The pull request the process opens to bring the kit's hosted validator to the default branch (validator_update) is
reviewed like any other, and a pull request with an unresolved review comment is never offered for merge. This pass
runs in the broker's regular place sweep, after the update pass, and does three things for that one pull request:

- While any review thread is unresolved the place audit does not present the pull request as waiting for the owner:
  it says how many review comments are being answered (hosted_validator.text).
- A thread whose code the pull request head no longer holds (GitHub marks it outdated: a newer kit release fixed it)
  is answered with the commit that fixed it and resolved.
- A thread on code the pull request head still holds, and that is the kit's current file, is a finding in the kit's
  own source. The process cannot change that source on this machine, so it says one process defect naming the thread
  and leaves the thread open: a thread is never resolved without an answer.

At most WRITES threads are answered in a pass, and the pull request and its threads are read once in EVERY seconds."""
import hashlib
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from .dispatch import Refused
from .security_threads import RESOLVE

EVERY = 120
WRITES = 3
FAULT = "validator-thread-"
THREADS = """query($owner:String!,$repo:String!,$number:Int!,$after:String){repository(owner:$owner,name:$repo){
  pullRequest(number:$number){headRefOid state reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor}
  nodes{id isResolved isOutdated path line originalLine
  first:comments(first:1){nodes{fullDatabaseId}} last:comments(last:1){nodes{body author{login}}}}}}}}"""
ANSWER = "Fixed in %s: kit release %s changed the code this comment was made on, so the pull request no longer holds it."


def read_threads(binding, pr, read):
    """(head, [unresolved thread rows]) of the pull request; an incomplete answer is a Refused."""
    owner, repo = binding["slug"].split("/")
    rows, cursor, cursors = [], None, set()
    while True:
        args = ["api", "graphql", "-f", "query=" + THREADS, "-f", "owner=" + owner, "-f", "repo=" + repo, "-F", f"number={pr}"]
        reply = read(args + (["-f", "after=" + cursor] if cursor else []))
        pull = (((reply or {}).get("data") or {}).get("repository") or {}).get("pullRequest") if isinstance(reply, dict) else None
        page = pull.get("reviewThreads") if isinstance(pull, dict) else None
        if (not isinstance(page, dict) or reply.get("errors") or not isinstance(page.get("nodes"), list)
                or not isinstance(page.get("pageInfo"), dict) or not isinstance(pull.get("headRefOid"), str)):
            raise Refused(f"GitHub answered without the review threads of validator update pull request #{pr}")
        for node in page["nodes"]:
            if node.get("isResolved"):
                continue
            first = ((node.get("first") or {}).get("nodes") or [{}])[0]
            last = ((node.get("last") or {}).get("nodes") or [{}])[0]
            rows.append(dict(thread=node["id"], path=node.get("path") or "", outdated=bool(node.get("isOutdated")),
                             line=node["line"] if node.get("line") is not None else node.get("originalLine"),
                             comment=first.get("fullDatabaseId"), last=((last.get("author") or {}).get("login"), last.get("body"))))
        if page["pageInfo"].get("hasNextPage") is not True:
            return pull["headRefOid"], rows
        cursor = page["pageInfo"].get("endCursor")
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise Refused("incomplete review thread pagination")
        cursors.add(cursor)


def blob(content):
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


def kit_blobs():
    """{path: git blob id} of the files the kit's release delivers."""
    from .registration import project_validator_files
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        return {path.relative_to(root).as_posix(): blob(content) for path, content in project_validator_files(root, strict=False).items()}


def holds_kit_file(binding, head, path, wanted, read):
    """Whether the pull request head holds `path` exactly as the kit's current release delivers it."""
    reply = read(["api", "--method", "GET", f"repos/{binding['slug']}/contents/{path}", "-f", "ref=" + head])
    return isinstance(reply, dict) and reply.get("sha") == wanted.get(path)


BLOCK = re.compile(r"<!-- pr-metadata:\n(.*?)\n-->", re.S)


def assessed(body):
    """Whether the description carries a pr-metadata block that somebody assessed: a confidence level C0..C4 and a
    named assessor of both its risk and its confidence."""
    try:
        sections = json.loads(BLOCK.search(body or "").group(1))["assessments"]
        return (sections["confidence"]["level"] in ("C0", "C1", "C2", "C3", "C4")
                and all(isinstance(sections[name].get("assessor"), str) and sections[name]["assessor"] not in ("", "unknown")
                        for name in ("risk", "confidence")))
    except (AttributeError, ValueError, KeyError, TypeError):
        return False


PHASES = {"assessing": "its metadata is being assessed",
          "reviewing": "its security review is out",
          "faulted": "its %(step)s step failed and is reported as a process fault",
          "untrained": "assessed, reviewed and comment-free, but the train assembler skips a pull request with no Ready issue"}


def job_phase(seen, pr, head, body):
    """(phase, step) of the open update pull request: what its journal job (validator_job) says for this head, else
    that its metadata is being assessed. A job that says assessed stands only while the description holds an assessed block."""
    row = seen.get("jobPhase") or {}
    if (row.get("pr"), row.get("head")) == (pr, head) and row.get("phase") in PHASES:
        if row["phase"] != "untrained" or assessed(body):
            return row["phase"], row.get("step")
    return ("untrained" if assessed(body) and not row else "assessing"), None


def clear_faults(cfg, keep=()):
    from .defects import folder
    try:
        for name in folder(cfg).glob(FAULT + "*.json"):
            if name.stem not in keep:
                name.unlink()
    except OSError:
        pass


def raise_fault(cfg, key, words, clock):
    from .defects import folder
    name = folder(cfg) / (key + ".json")
    try:
        before = json.loads(name.read_text())
    except (OSError, ValueError):
        before = {}
    name.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    name.write_text(json.dumps(dict(key=key, step="validator update review comment", text=words, since=before.get("since") or int(clock()))))
    return before.get("text") != words


def answer(binding, pr, row, words, read, fence):
    """Reply to the thread once, resolve it, and say whether it is resolved."""
    caller = read(["api", "user"])["login"]
    fence()
    if row["last"] != (caller, words):
        read(["api", "--method", "POST", f"repos/{binding['slug']}/pulls/{pr}/comments/{row['comment']}/replies", "-f", "body=" + words])
    fence()
    reply = read(["api", "graphql", "-f", "query=" + RESOLVE, "-f", "id=" + row["thread"]])
    return not (isinstance(reply, dict) and reply.get("errors"))


def advance(cfg, binding, seen, *, release=None, read=None, fence=lambda: None, out=None, clock=time.time, force=False,
            blobs=kit_blobs):
    """One pass over the open validator update pull request's review threads. Returns how many are unresolved after
    it, or None when nothing was read."""
    from . import hosted_validator, validator_update
    if not validator_update.enabled(binding, cfg):
        return None
    if not force and clock() - seen.get("threadsAt", 0) < EVERY:
        return None
    seen["threadsAt"] = clock()
    if read is None:
        from .tracker import query as read
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    release = release or validator_update.kit_release() or ""
    found = validator_update.open_updates(binding, read, read(["api", "user"]))
    if not found:
        seen.pop("answering", None)
        clear_faults(cfg)
        return None
    pr = found[0]["number"]
    head, threads = read_threads(binding, pr, read)
    wanted, writes, standing, keys = None, 0, [], []
    for row in threads:
        if row["outdated"]:
            if writes >= WRITES:
                continue
            writes += 1
            fixed = ANSWER % (head, release[:12])
            if answer(binding, pr, row, fixed, read, fence):
                row["closed"] = True
            continue
        wanted = blobs() if wanted is None else wanted
        if row["path"] in wanted and not holds_kit_file(binding, head, row["path"], wanted, read):
            continue  # The head is not the kit's current file yet: the update pass brings it, and this thread is read again.
        standing.append(row)
    for row in standing:
        key = FAULT + hashlib.sha1(row["thread"].encode()).hexdigest()[:10]
        keys.append(key)
        words = (f"Validator update PR #{pr}: a review finding is still present in the kit release {release[:12]}: "
                 f"{row['path']}:{row['line']} — needs a kit fix")
        if raise_fault(cfg, key, words, clock) and seen.setdefault("said", {}).get(key) != words:
            seen["said"][key] = words
            say(words)
    clear_faults(cfg, keys)
    left = sum(1 for row in threads if not row.get("closed"))
    phase, step = job_phase(seen, pr, head, found[0].get("body"))
    if seen.get("answering") != left:
        seen["answering"] = left
        if left:
            say(f"Validator update PR #{pr}: {left} review comment{'s are' if left != 1 else ' is'} being answered")
    if not left:
        seen.pop("answering", None)
    if seen.get("phase") != phase:
        seen["phase"], seen["phaseStep"] = phase, step
        say(f"Validator update PR #{pr}: " + PHASES[phase] % dict(step=step or "assessment"))
    hosted_validator.retext(cfg, binding, pr, left, phase, seen.get("phaseStep"))
    return left
