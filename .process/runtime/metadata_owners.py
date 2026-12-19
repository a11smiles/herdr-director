"""Who owns each reason a pull request's metadata block is refused, and what a train does about it.

Every refusal the validator (scripts/pr-metadata.py) can give has one of three owners: the process, which rewrites the
block from the notes and the recorded verdicts; a role, whose turn the process dispatches; or nobody, and then the
member leaves the train with the reason. A train never waits on a block without an owner, and it waits on an owned
one for a bounded number of passes."""
import re
import subprocess
import sys

from .dispatch import Refused

PROCESS, ROLE, DROP = "process", "role", "drop"

# (kind, the validator's wording, owner). The first match names the kind. test_metadata_owners reads the validator's
# source and fails when it words a refusal that no row here matches.
KINDS = (
    ("security-review-owed", r"needs a completed security review; securityReview is ", ROLE),
    ("several-blocks", r"the description has \d+ \S+ blocks; it must have one", DROP),
    ("not-json", r"the \S+ block isn't JSON", DROP),
    ("not-an-object", r"the \S+ block isn't a JSON object", DROP),
    ("several-lanes", r"the PR body has \d+ Lane: lines ", DROP),
    ("no-block", r"(?:the description has|#\d+ has) no pr-metadata block", PROCESS),
    ("stale-block", r"pr-metadata block is stale at ", PROCESS),
    ("schema-version", r"schemaVersion is .*, not 1", PROCESS),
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
)
ROLES = {"security-review-owed": "security"}
BOUND = 3
SAID = {}


def kind(reason):
    """(kind, owner) of one refusal line, or None for a wording no row names."""
    return next(((name, owner) for name, pattern, owner in KINDS if re.search(pattern, reason)), None)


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


def settle(cfg, state, binding, preparation, previous, *, fence=lambda: None, repair=rewrite):
    """The preparation to record for a train whose members' blocks are refused. The process rewrites what is its own
    now; a role's turn is waited for; a member nobody can repair, or one still refused after BOUND passes, is
    dropped from the train with the reason, through the step that drops a member for a failed check."""
    members = preparation.get("blockedMembers") or []
    again = (previous.get("next") == "repair-included-metadata"
             and previous.get("invalidMetadata") == preparation.get("invalidMetadata"))
    passes = (previous.get("metadataPasses", 0) if again else 0) + 1
    failed = {}
    for member in members:
        lines, whose = member["reasons"], owner(member["reasons"])
        if whose == DROP or passes >= BOUND:
            why = ("neither the process nor a role repairs this" if whose == DROP else
                   "the process did not repair this in %d passes" % passes if whose == PROCESS else
                   "its %s review did not come in %d passes" % (ROLES.get((kind(lines[0]) or ("",))[0], "role's"), passes))
            failed[str(member["pr"])] = dict(pr=member["pr"], issue=member["issue"], head=member["head"],
                                             message="its metadata block is refused (%s): %s" % (why, "; ".join(lines)[:600]))
            continue
        outcome = None
        if whose == PROCESS:
            try:
                outcome = repair(cfg, state, binding, member, fence)
            except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                outcome = "not rewritten (%s)" % (str(error)[:200] or type(error).__name__)
        said = (member["head"], whose, outcome)
        if SAID.get(member["pr"]) != said:
            SAID[member["pr"]] = said
            print("Train member PR #%d metadata refused: %s; %s; it leaves the train if still refused at pass %d"
                  % (member["pr"], lines[0][:300],
                     "the process rewrote its block: %s" % outcome if whose == PROCESS else
                     "it waits for its %s review" % ROLES.get((kind(lines[0]) or ("",))[0], "role's"), BOUND),
                  file=sys.stderr, flush=True)
    if failed:
        return dict(next="drop-failed-member-checks", failedMembers=failed)
    return dict(preparation, metadataPasses=passes)
