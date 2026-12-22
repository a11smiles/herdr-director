"""Who owns each reason a pull request's metadata block is refused, and what a train does about it.

Every refusal the validator (scripts/pr-metadata.py) can give has one of three owners. The process rewrites the block
from the notes and the recorded verdicts; one it cannot repair in BOUND passes is a process defect, and nobody's code
is wrong. A role owes a turn the process dispatches (a security review): the pull request stays Ready and complete,
and rides a later train once the review has passed. What neither can repair is wrong in the description its author
wrote: the member is returned Not Ready with the reason, as for a failed check. In each case the member leaves this
train; a train never waits on a block without an owner."""
import json
import re
import subprocess
import sys

from .dispatch import Refused
from .seat_yield import fault

AUTHOR = "author"

PROCESS, ROLE, DROP = "process", "role", "drop"

# (kind, the validator's wording, owner). The first match names the kind. test_metadata_owners reads the validator's
# source and fails when it words a refusal that no row here matches.
KINDS = (
    ("security-review-owed", r"needs a completed security review; securityReview is ", ROLE),
    ("several-blocks", r"the description has \d+ \S+ blocks; it must have one", DROP),
    ("not-json", r"the \S+ block isn't JSON", DROP),
    ("not-an-object", r"the \S+ block isn't a JSON object", DROP),
    ("several-lanes", r"the PR body has \d+ Lane: lines ", DROP),
    ("agent-id-invalid", r"agents has an entry whose id is not text", DROP),
    ("agent-id-repeated", r"agents has \d+ entries with the id ", DROP),
    ("agent-text-invalid", r"agent \S+ has a role, model or harness that is not text", DROP),
    ("agent-count-invalid", r"agent \S+ (?:has a count that is negative or not a whole number)", DROP),
    # What the notes do not back is the process's to clear first (the writer does); one the rewrite leaves is the author's (ONCE).
    ("unearned", r"agent \S+ carries time, tokens or sessions but no commits or lines", PROCESS),
    ("notes-do-not-credit", r"agent \S+ carries commits or lines the notes do not credit to it", PROCESS),
    ("agents-not-list", r"agents is not a list of agent entries", DROP),
    ("no-block", r"(?:the description has|#\d+ has) no pr-metadata block", PROCESS),
    ("stale-block", r"pr-metadata block is stale at ", PROCESS),
    # The writer keeps the version a block states, so a wrong one is its author's to correct.
    ("schema-version", r"schemaVersion is .*, not 1", DROP),
    ("missing-key", r"the key \S+ is missing", PROCESS),
    ("domain-unknown", r"assessments\.risk\.domains has .*, which isn't in the domain vocabulary", PROCESS),
    ("domain-missing", r"assessments\.risk\.domains lacks the computed domain ", PROCESS),
    ("domain-extra", r"assessments\.risk\.domains has the extra domain ", PROCESS),
    ("risk-below-floor", r"assessments\.risk\.level \S+ is below the floor ", PROCESS),
    ("confidence-above-ceiling", r"assessments\.confidence\.level \S+ is above the ceiling ", PROCESS),
    ("band-differs", r"attribution\.contributionBand .* differs from the computed ", PROCESS),
    ("assessor-unnamed", r" is neither an agents\[\]\.id nor human:@<handle>", PROCESS),
    ("lane-unknown", r"the lane is unknown: no Lane: line ", PROCESS),
    ("lane-below-risk", r"lane \S+ is below \S+, which risk \S+ requires", PROCESS),
    ("value-not-allowed", r"\S+ is .*, not one of ", PROCESS),
    # Out of compliance: the data a train needs is not there. The process fills it from the journal (the recorded
    # verdicts, the developer turns' notes); what it still cannot compute goes back to the stage that owns the field.
    ("confidence-unknown", r"assessments\.confidence\.level is unknown: ", PROCESS),
    ("band-unknown", r"attribution\.contributionBand is unknown: ", PROCESS),
)
# Refusals the process itself words from the journal, not the validator: a head whose developer turns have commits no note
# names yet. The process records them and rewrites the block.
JOURNALED = (("attribution-unrecorded", r"attribution not yet recorded for \d+ developer commits", PROCESS),
             ("attribution-pending", r"not ready this build: (?:notes|metadata|inventory) pending", PROCESS))
# The stage that owns a field the process could not compute after BOUND passes: the member is returned to it.
STAGES = {"confidence-unknown": "qa", "band-unknown": "development", "attribution-unrecorded": "development", "attribution-pending": "development", "value-not-allowed": "conformance",
          "assessor-unnamed": "conformance"}
ROLES = {"security-review-owed": "security"}
# Process-owned kinds the process rewrites once: a block still refused for one after that rewrite is its author's.
ONCE = ("unearned", "notes-do-not-credit")
# What a rewrite reports when the writer ran to the end (the block is now what it wrote, or it had nothing to change): only
# then is a refusal that stays the author's. A write that failed, a block found valid, a field the process cannot compute
# and a wait wrote nothing, and are tried again on the next pass, to BOUND.
WROTE = ("repaired", "invalid")
BOUND = 3
SAID = {}


def kind(reason):
    """(kind, owner) of one refusal line, or None for a wording no row names."""
    return next(((name, owner) for name, pattern, owner in (*KINDS, *JOURNALED) if re.search(pattern, reason)), None)


def reasons(measurement):
    """The refusal lines of one measured block: the validator's, or the staleness the attribution check found."""
    lines = []
    if measurement.get("valid") is False:
        lines = [line[2:] for line in (measurement.get("validationReport") or "").splitlines() if line.startswith("- ")]
    if not lines and not measurement.get("current"):
        lines = [(measurement.get("attributionReport") or "").strip().splitlines()[-1:] or ["its block is not current"]][0]
    return lines or ["its block is refused without a reason"]


def owner(lines):
    """The one owner of a member's refusals: nobody when any of them has none, else a role before the process."""
    owners = [(kind(line) or (None, DROP))[1] for line in lines] or [DROP]
    return DROP if DROP in owners else ROLE if ROLE in owners else PROCESS


def rewrite(cfg, state, binding, member, fence):
    from .metadata_assessment import repair_pull
    from .pull_review import _read_metadata, review_checkout
    with review_checkout(binding) as source:
        return repair_pull(cfg, state, source, member["pr"], member["head"], member["issue"], measure=_read_metadata,
                           fence=fence, log=lambda line: print(line, file=sys.stderr, flush=True))


def defect_file(cfg, pr):
    from .defects import folder
    return folder(cfg) / ("member-metadata-%d.json" % pr)


def raise_defect(cfg, member, lines, passes, *, clock=None):
    """Record that the process could not repair its own part of a block. `places` lists it until the block validates."""
    import time
    words = ("the process could not repair the metadata block of PR #%d at %s in %d passes (%s); the pull request stays "
             "Ready and is left out of the train until its block validates" % (member["pr"], member["head"][:12], passes,
                                                                             "; ".join(lines)[:400]))
    try:
        path = defect_file(cfg, member["pr"])
        try:
            before = json.loads(path.read_text())
        except (OSError, ValueError):
            before = {}
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(key=path.stem, step="member metadata", text=words, head=member["head"], pr=member["pr"],
                                        since=before.get("since") or int((clock or time.time)())), sort_keys=True))
        if before.get("text") == words:
            return
    except (OSError, KeyError, TypeError):
        pass
    print("Process defect: " + words, file=sys.stderr, flush=True)


def held(cfg):
    """{pull request: head} of every block the process has on record as one it could not repair."""
    from .defects import open_defects
    return {row["pr"]: row.get("head") for row in open_defects(cfg)
            if str(row.get("key", "")).startswith("member-metadata-") and type(row.get("pr")) is int}


def without_held(observed, defects):
    """A train inventory without the pull requests whose block is an open process defect at that head: such a pull
    request stays Ready and joins a train once its block validates."""
    if not defects or "candidates" not in observed:
        return observed
    out = [row for row in observed["candidates"] if defects.get(row["pr"]) == row["head"]]
    if not out:
        return observed
    dropped = [dict(issue=issue, pr=row["pr"], head=row["head"], reason="metadata-process-defect")
               for row in out for issue in row["issues"]]
    return dict(observed, candidates=[row for row in observed["candidates"] if row not in out],
                excluded=[*observed.get("excluded", []), *dropped])


def end_defect(cfg, pr):
    """The block validates again: the defect ends."""
    try:
        path = defect_file(cfg, pr)
        if path.exists():
            path.unlink()
            print("Process defect ended: the metadata block of PR #%d validates" % pr, file=sys.stderr, flush=True)
    except (OSError, KeyError, TypeError):
        pass


def settle(cfg, state, binding, preparation, previous, *, fence=lambda: None, repair=rewrite):
    """The preparation to record for a train whose members' blocks are refused, by the owner of each refusal.
    Nobody's: the member is returned Not Ready with the reason, to the author of its description. A role's: the
    member leaves this train at once and nothing about its Task changes. The process's: the block is rewritten on
    each pass, and at BOUND passes the member leaves this train and a process defect says why."""
    members = preparation.get("blockedMembers") or []
    again = (previous.get("next") == "repair-included-metadata"
             and previous.get("invalidMetadata") == preparation.get("invalidMetadata"))
    passes = (previous.get("metadataPasses", 0) if again else 0) + 1
    returned, held = {}, {}
    # What the process rewrote, as "pull request|head|kind": a rewrite that failed is not recorded, and is tried again.
    rewritten = set(previous.get("metadataRewritten") or []) if again else set()
    for member in members:
        lines, whose = member["reasons"], owner(member["reasons"])
        keys = ["%s|%s|%s" % (member["pr"], member["head"], (kind(line) or ("",))[0]) for line in lines]
        made = set(keys)
        if whose == PROCESS and any((kind(line) or ("",))[0] in ONCE and key in rewritten for line, key in zip(lines, keys)):
            whose = DROP  # the process rewrote the block for this kind on an earlier pass and it is still refused
        if whose == DROP:
            returned[str(member["pr"])] = dict(
                pr=member["pr"], issue=member["issue"], head=member["head"], owner=AUTHOR,
                message="its metadata block is refused for what only the description's author can correct: %s. Correct "
                        "the pull request description; the process rewrites the rest of the block itself"
                        % "; ".join(lines)[:600])
            continue
        role = ROLES.get(next((kind(line)[0] for line in lines if (kind(line) or (None, None))[1] == ROLE), ""), "role")
        if whose == ROLE:
            held[str(member["pr"])] = dict(head=member["head"], owner=role, reason="; ".join(lines)[:600])
            said, words = (member["head"], role), "it leaves this train and stays Ready; it rides a train once its %s review has passed" % role
        else:
            try:
                outcome = repair(cfg, state, binding, member, fence)
            except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                outcome = "not rewritten (%s)" % (str(error)[:200] or fault(error))
            else:
                if outcome in WROTE:
                    rewritten |= made
            if passes >= BOUND:
                stages = sorted({STAGES.get((kind(line) or ("",))[0]) for line in lines})
                if len(stages) == 1 and stages[0]:
                    # The process filled what it could and the field still has no data: its stage owes it.
                    returned[str(member["pr"])] = dict(
                        pr=member["pr"], issue=member["issue"], head=member["head"], owner=stages[0],
                        message="its metadata is out of compliance and the process could not compute the field in %d "
                                "passes: %s. This is %s's to supply; the pull request rides a train once its block "
                                "validates" % (passes, "; ".join(lines)[:600], stages[0]))
                    print("Train member PR #%d is kept off the train: %s; returned to %s" % (member["pr"], lines[0][:300], stages[0]),
                          file=sys.stderr, flush=True)
                    continue
                held[str(member["pr"])] = dict(head=member["head"], owner=PROCESS, reason="; ".join(lines)[:600])
                raise_defect(cfg, member, lines, passes)
                continue
            said = (member["head"], PROCESS, outcome)
            if outcome == "not written" or outcome.startswith("not rewritten ("):
                # Nothing was written: the block is as it was, and the next pass tries again.
                words = "the process could not write its block: %s; tried again next pass" % (
                    outcome[len("not rewritten ("):-1] if outcome.startswith("not rewritten (") else "the project writer did not write")
            else:
                words = "the process rewrote its block: %s; it leaves this train at pass %d if still refused" % (outcome, BOUND)
        if SAID.get(member["pr"]) != said:
            SAID[member["pr"]] = said
            print("Train member PR #%d metadata refused: %s; %s" % (member["pr"], lines[0][:300], words), file=sys.stderr, flush=True)
    if returned:
        # The members held for another owner are found again by the preparation that follows the drop.
        return dict(next="drop-failed-member-checks", failedMembers=returned)
    if held:
        return dict(next="refresh-train-assembly", metadataHeld=held)
    return dict(preparation, metadataPasses=passes, metadataRewritten=sorted(rewritten))
