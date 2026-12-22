"""Two presence checks the reviewers make on top of a Task's written criteria.

The plan reviewer rejects a plan that lacks the three elements of the architect's "Plan contents" rule, and the
conformance reviewer returns revision-required when the developer's "Before every push" record is missing or has a
blank item. Both reuse the existing `criterion-gap` finding (a new finding kind would reach the split, governor and
correction paths that read only the two kinds), name every missing element in one round, and check presence and
plausibility only: neither reviewer invents a requirement.

Each rule applies only to work begun after the kit that carries it is installed. A new draft turn (`refinement`) or
development turn is marked when its action is reserved; a plan is judged by the rule only when its latest draft turn
carries the mark, and a head only when the development turn that delivered it does. A plan already approved is never
reviewed again, and a developer already mid-turn was never told to write the record, so neither is judged by it."""
import os

PLAN_MARK,PUSH_MARK="planContents","beforePush"
RULE=1
RECORD="before-push.md"
RECORD_LIMIT=8000

# What the architect's draft brief says: the exact section and labels the plan reviewer looks for.
DRAFT_NOTE=(" End the plan with a `## Plan contents` section of exactly three lines, each starting with its label. "
            "`File types:` for each file type the plan touches (workflow YAML, shell, Terraform, SQL, HTML/SCSS), the "
            "conventions and review rules that apply and the self-check command for each. `Breaks:` every existing "
            "file or test the change breaks, or `none`. `Fact-checks:` one fact-check per platform assumption the plan "
            "makes, or `none`. The plan reviewer rejects a plan that lacks one of the three.")

# What the plan reviewer is told, in the packet prompt and in the broker brief alike.
PLAN_CHECK=("Plan contents check. Besides the criteria, the plan must end with a `## Plan contents` section of three "
            "labelled lines. Reject, with one `criterion-gap` finding for each missing element, when (i) `File types:` is "
            "absent, or a file type among the plan's `## Scope` paths has no conventions or review rules and no "
            "self-check command; (ii) `Breaks:` is absent or names neither an existing file or test the change breaks "
            "nor `none`; (iii) `Fact-checks:` is absent or gives no fact-check for a platform assumption the plan makes "
            "and is not `none`. In each finding cite in `criterion` the written criterion whose work the element "
            "belongs to (the first criterion when it belongs to all), begin `expected` with `Plan contents (i)`, "
            "`Plan contents (ii)` or `Plan contents (iii)`, and say in `observed` what the plan lacks. This check is of "
            "presence and plausibility against the plan's own `## Scope` list only: do not invent a requirement, do not "
            "judge whether a convention or command is the best one, and report every missing element in this one "
            "review. A plan that has all three is never rejected for this check.")

# What the developer is told, on every development turn.
PUSH_NOTE=(" Before you settle, write the \"Before every push\" record to /run/process-outbox/before-push.md (or "
           "$PROCESS_WORKER_OUTBOX/before-push.md): six numbered lines, one per item of the developer role's "
           "\"Before every push\", each saying what you ran or checked and the result. 1: the repository's linters and "
           "the full affected suites, each command with its exit status. 2: each claim in the PR body, README or comment "
           "checked against the diff. 3: each input the code accepts and the shared contract or schema it calls. 4: the "
           "hand-rolled parsers replaced. 5: each secret or identifier in the diff and what an untrusted dependency, "
           "branch workflow, client or re-run could do with it. 6: each guard and whether it fails when its condition "
           "is wrong. Where an item does not apply write `no inputs in this diff`, `no parsers in this diff` or `no "
           "secrets in this diff`. Conformance returns revision-required for a missing record or a blank item. Every "
           "correction push writes the record again, on the whole diff.")

# What the conformance reviewer is told when the head's developer turn was told to write the record.
PUSH_CHECK=(" Before-every-push check. The developer was told to hand off a six-item \"Before every push\" record (its "
            "text follows). Return revision-required when it is missing or any of its six items is blank. Spot-check it: "
            "re-run the stated linter or suite command where this worker can; where it cannot (it may be offline) "
            "verify the claim against the diff, for example `no hand-rolled parser` is false when the diff contains "
            "one. Report every failing item in this one review as a `criterion-gap` finding for each, citing in "
            "`criterion` the written criterion the diff most concerns (the first when it concerns all) and beginning "
            "`expected` with `Before every push item N`. Judge presence and truth only: do not add a requirement. "
            "A complete record whose claims hold is never rejected for this check.")


def mark(action):
    """Mark a newly reserved draft or development turn as one told about its rule."""
    if action.get("stage")=="refinement":
        action[PLAN_MARK]=RULE
    elif action.get("stage")=="development":
        action[PUSH_MARK]=RULE


def plan_applies(state,issue):
    """Whether the plan under review came from a draft turn that was told the Plan contents headings."""
    turns=state.get("stages",{}).get(f"{issue}/refinement",[])
    return bool(turns and (state.get("actions",{}).get(turns[-1]) or {}).get(PLAN_MARK))


def push_applies(state,task):
    """Whether the development turn that delivered the head was told to write the record."""
    turn=(state.get("actions",{}).get((task or {}).get("artifact")) or {})
    return bool(turn.get("stage")=="development" and turn.get(PUSH_MARK))


def read_record(cfg,turn):
    """The developer's record from its outbox, or None when it left none."""
    from .worker_receipts import action_area
    try:
        fd=os.open(action_area(cfg,turn)/"outbox"/RECORD,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as file:
            return file.read(RECORD_LIMIT).decode("utf-8","replace").strip() or None
    except (OSError,ValueError):
        return None


def push_brief(cfg,state,task):
    """The conformance reviewer's addition: the check and the record it judges, or nothing for work begun before."""
    if not push_applies(state,task):
        return ""
    record=read_record(cfg,task["artifact"])
    return "\n"+PUSH_CHECK+"\n"+(f"Record:\n{record}" if record else "Record: the developer left none.")
