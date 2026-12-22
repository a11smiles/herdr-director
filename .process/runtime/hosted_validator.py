"""Whether the project's default branch carries the hosted validator this kit release ships.

The hosted train validation runs the copies under .github on the project's default branch. They are written by
`process-broker init-project` and reach the default branch as a pull request; nothing else updates them. A copy older
than the kit validates trains by older rules, so it is said once per kit release and shown in the place audit until
the default branch carries the kit's files."""
import json
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from .dispatch import Refused

KEY = "hosted-validator"


def export(binding, root, *, run=subprocess.run):
    """The .github folder of the checkout's copy of the default branch, written under `root`. False when it has none."""
    ref = "refs/remotes/origin/" + binding["branch"]
    with tempfile.TemporaryFile() as archive:
        done = run(["git", "-C", str(binding["root"]), "archive", "--format=tar", ref, ".github"], stdout=archive,
                   stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=120)
        if done.returncode:
            return False
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(root, filter="data")
    return True


def older(binding, *, read=export, files=None):
    """The hosted validator files on the default branch that differ from this kit's, by name. None when the default
    branch could not be read."""
    if files is None:
        from .registration import project_validator_files as files
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        if not read(binding, root):
            return None
        try:
            assets = files(root, strict=False)
        except Refused as error:
            return [" ".join(str(error).split())[:400]]
        return sorted(path.relative_to(root).as_posix() for path, content in assets.items()
                      if not path.is_file() or path.read_bytes() != content)


# The serving broker's journal. The train inventory is read in many places that hold no journal; the hold below needs
# to know which pull requests the process adopted, so the broker names its store here when it starts to serve.
JOURNAL = None
READS_ADOPTED = b"migrationInventory"
# A hosted copy that carries this name counts a recorded security pass for the head it reviewed, whatever the default
# branch is; an older copy counts it only on the exact default branch head the review was made on.
STANDS_FOR_HEAD = b"SECURITY_STANDS_FOR_HEAD"
VALIDATOR = ".github/process-validator/pr-metadata.py"
_CAPABLE = {}
_STANDS = {}
_SAID = {}


def hosted_reads(binding, marker, seen, *, run=subprocess.run, tip=None):
    """Whether the hosted validator on the default branch carries `marker`. A copy that cannot be read is taken as
    able: nothing is held on a guess. Read once for each default branch head."""
    head = (tip or default_head)(binding)
    if head not in seen:
        shown = run(["git", "-C", str(binding["root"]), "show", f"refs/remotes/origin/{binding['branch']}:{VALIDATOR}"],
                    capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        if shown.returncode:
            return True
        seen.clear()
        seen[head] = marker in shown.stdout
    return seen[head]


def reads_adopted(binding, *, run=subprocess.run, tip=None):
    """Whether the hosted validator on the default branch looks for a recorded security review on an adopted pull
    request's inventory entry. A copy older than that lookup finds no review for such a pull request and fails every
    train that carries it."""
    return hosted_reads(binding, READS_ADOPTED, _CAPABLE, run=run, tip=tip)


def reads_standing(binding, *, run=subprocess.run, tip=None):
    """Whether the hosted validator on the default branch counts a recorded security pass for the head it reviewed
    whatever the default branch is. An older copy counts it only on the default branch head it was made on, and fails
    every train that carries a pull request whose pass was made on an earlier one."""
    return hosted_reads(binding, STANDS_FOR_HEAD, _STANDS, run=run, tip=tip)


def unverifiable(binding, rows, *, journal=None, capable=reads_adopted, standing=reads_standing, tip=None, out=None):
    """{pull request: reason} for each Ready candidate that is certain to fail hosted validation: an adopted existing
    pull request whose security review is recorded on its inventory entry, while the hosted validator on the default
    branch does not read that entry; or a pull request whose recorded security pass was made on an earlier default
    branch head, which the kit counts and an older hosted copy does not. A pull request the principal review does not
    cover never reaches this: the kit's validator owes it the review on that head already and it is not a candidate. Each stays Ready, is not sent for another
    review because the default branch moved, and joins a train once the default branch carries the kit's validator.
    Without the serving broker's journal nothing is held."""
    store = journal or JOURNAL
    if store is None or not rows:
        return {}
    _, state = store.read()
    adopted, tasks = (state or {}).get("migrationInventory", {}), (state or {}).get("tasks", {})
    reads, stands, live = capable(binding), standing(binding), None
    if reads and stands:
        return {}
    if not stands:
        live = (tip or default_head)(binding)
    actions = (state or {}).get("actions", {})
    found = {}
    for row in rows:
        for issue in row.get("issues", ()):
            entry = adopted.get(str(issue)) or {}
            if not reads and (entry.get("securityReview") or {}).get("head") == row["head"] and not (
                    (tasks.get(str(issue)) or {}).get("securityReview") or {}).get("head") == row["head"]:
                found[row["pr"]] = f"the hosted validator on {binding['branch']} cannot verify its security review"
            review = (tasks.get(str(issue)) or entry).get("securityReview") or {}
            made = {review.get("base"), (actions.get(review.get("action")) or {}).get("reviewBase")} - {None, ""}
            if (not stands and live and review.get("head") == row["head"] and review.get("verdict") == "pass"
                    and made - {live}):
                found[row["pr"]] = (f"the hosted validator on {binding['branch']} counts its security review only on the "
                                    "default branch head it was made on")
    for number, why in sorted(found.items()):
        row = next(row for row in rows if row["pr"] == number)
        head = row["head"]
        doing = ("a review does not clear it: only the kit's validator on the default branch does" if "cannot verify" in why
                 else repeat_status(state or {}, row, live, binding["branch"]))
        if _SAID.get(number) != (head, why, doing):
            _SAID[number] = (head, why, doing)
            (out or (lambda line: print(line, file=sys.stderr, flush=True)))(
                f"PR #{number} is held out of the train at {head[:12]}: {why}; {doing}; it joins a train once "
                f"{binding['branch']} carries the kit's validator")
    return found


def repeat_status(state, row, live, branch):
    """What is being done about a pull request held for its security review's base: the review on the current default
    branch head is out, has settled and awaits its record, or is not out and the process sends it."""
    mark = live[:12] if live else "its head"
    for issue in row.get("issues", ()):
        for name in reversed((state.get("stages") or {}).get(f"{issue}/security", [])):
            action = (state.get("actions") or {}).get(name) or {}
            if action.get("head") != row["head"] or (live and action.get("reviewBase") != live):
                continue
            if action.get("status") != "settled":
                return f"its security review on {branch} {mark} is out, action {name[:12]}"
            if action.get("disposition") == "approved":
                return f"its security review on {branch} {mark} settled, action {name[:12]}, and is being recorded"
    return f"no security review on {branch} {mark} is out for it: the process sends it"


def text(slug, branch, names, pr=None, answering=0, phase=None, step=None):
    """What the place audit says of an older hosted validator. The update pull request is never presented as waiting
    for the owner: while it has unresolved review comments the process is answering them; with none, `phase` says what
    the process is still doing ("assessing": its metadata is being assessed; "reviewing": its security review is out;
    "faulted": a step failed twice and is reported as a process fault; "untrained": assessed, reviewed and
    comment-free, but no train can carry a pull request with no Ready issue) and, when it lacks nothing, that it
    rides the next train."""
    if pr and answering:
        how = (f"(pull request #{pr} opened by the process; {answering} review comment{'s are' if answering != 1 else ' is'} "
               "being answered)")
    elif pr and phase in ("assessing", "unassessed"):
        how = f"(pull request #{pr} opened by the process; its metadata is being assessed)"
    elif pr and phase == "reviewing":
        how = f"(pull request #{pr} opened by the process; its security review is out)"
    elif pr and phase == "faulted":
        how = (f"(pull request #{pr} opened by the process; its {step or 'assessment'} step failed and is reported as a "
               "process fault)")
    elif pr and phase == "untrained":
        how = (f"(pull request #{pr} opened by the process, assessed, reviewed and comment-free; the train assembler skips a "
               "pull request with no Ready issue, so no train carries it yet)")
    elif pr and phase == "ready":
        how = f"(pull request #{pr} opened by the process; it rides the next train)"
    else:
        how = (f"(pull request #{pr} opened by the process)" if pr else
               "(process-broker init-project in a checkout, delivered as a pull request)")
    return (f"Hosted validator on {slug} {branch} is older than the kit: {', '.join(names)}; trains may need re-runs "
            f"until it is updated {how}")


def retext(cfg, binding, pr, answering, phase=None, step=None):
    """Rewrite the words of the recorded older-validator condition for the open update pull request `pr` and the
    number of its review comments still unresolved. Returns whether the record changed."""
    from .defects import folder
    name = folder(cfg) / (KEY + ".json")
    try:
        record = json.loads(name.read_text())
        words = text(binding["slug"], binding["branch"], record["names"], pr, answering, phase, step)
        if record.get("text") == words:
            return False
        record["text"] = words
        name.write_text(json.dumps(record))
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


_HEADS = {}
HEAD_AGE = 60


def default_head(binding, *, run=None, remote=None, clock=time.monotonic):
    """The default branch's head on the remote, the head every security review is made on (base_merge.default_head) and
    the one the hosted validator is read at. The checkout's remote-tracking ref is brought to it first: nothing else
    fetches it, and a ref left at an earlier head made every review made on the real head look like one made on another
    base. A remote that cannot be read leaves the checkout's own ref."""
    run = run or subprocess.run
    ref = "refs/remotes/origin/" + binding["branch"]
    key = (str(binding["root"]), binding["branch"])
    if key in _HEADS and clock() - _HEADS[key][0] < HEAD_AGE:
        return _HEADS[key][1]
    def local():
        return run(["git", "-C", str(binding["root"]), "rev-parse", "--verify", "-q", ref],
                   capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30).stdout.strip()
    try:
        if remote is None:
            from .base_merge import default_head as remote
        head = remote(binding)
    except (Refused, OSError, subprocess.SubprocessError):
        return local()
    if local() != head:
        try:
            run(["git", "-C", str(binding["root"]), "fetch", "-q", "origin", f"+refs/heads/{binding['branch']}:{ref}"],
                capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
        except (OSError, subprocess.SubprocessError):
            pass
    _HEADS[key] = (clock(), head)
    return head


def check(cfg, binding, seen, *, release=None, find=older, tip=default_head, clock=time.time, out=None):
    """Compare once per kit release and default-branch head, record what differs for the place audit and say it once
    per kit release. `seen` is the caller's memory between passes. Returns the files that differ, or None when
    nothing was compared."""
    from .defects import folder
    from .kit_refresh import manifest
    if release is None:
        found = manifest(Path(__file__).resolve().parents[1])
        release = found[0] if found else None
    head = tip(binding)
    mark = (release, head)
    if seen.get("mark") == mark:
        return None
    names = find(binding)
    if names is None:
        return None
    seen["mark"] = mark
    record = folder(cfg) / (KEY + ".json")
    if not names:
        record.unlink(missing_ok=True)
        return names
    words = text(binding["slug"], binding["branch"], names, (seen.get("pr") or {}).get(release), seen.get("answering") or 0,
                 seen.get("phase"), seen.get("phaseStep"))
    try:
        before = json.loads(record.read_text())
    except (OSError, ValueError):
        before = {}
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(dict(key=KEY, step="hosted validator", text=words, release=release, names=names,
                                      since=before.get("since") or int(clock()))))
    if before.get("release") != release or before.get("text") != words:
        (out or (lambda line: print(line, file=sys.stderr, flush=True)))(words)
    return names
