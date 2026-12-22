"""A seat whose team does nothing is given to the next work, whatever the cause.

A lead that sits idle for fifteen minutes with a step owed, no worker turn out and nothing changed for its Task is
stood down. The Task keeps its stage and every record, and goes to the back of the slot queue with the reason. The
queue and selection have the seat first; the Task is seated again in its turn with a new lead that is told the step.
A Task that yields twice at the same step with nothing changed between goes to the Governor instead of cycling.

A seat is kept while a worker is at its turn, the lead is working, or the lead waits on the broker's answer. When the
process holds the next move (an await step, a file another Task edits, a stage the process carries, a turn that was
launched and returned nothing) the wait is bounded at thirty minutes without a change: then the seat yields as well,
and the Task stays out of the queue until its state changes. A launch the process delays is bounded by that delay."""
import hashlib
import re
import subprocess
import sys
import time
from pathlib import Path

from .journal import Conflict

IDLE_AFTER = 900
# How long the lead's terminal must have stood still, so what it just did is recorded before the seat is judged. A
# lead that a reminder wakes and that stops again without changing anything has not acted.
LEAD_STILL = 60
# How long a yielded Task leaves the seat to the queue and to selection before it may take one again.
REST = 300
# How long the process may hold the next move with nothing changed before the seat yields, and how long such a Task
# then stays out of the queue while its state is still the same.
HELD_AFTER = 1800
HELD_REST = 1800
# How long an existing pull request that is verified complete keeps its seat: only the hourly delivery review is left,
# and that review needs no team.
FINISHED_AFTER = 60
# How long a seat is kept while the next move is the process's own (a stage it carries, a step it holds, a gate outside
# the team): the lead has nothing to do, so the seat goes to the queue and to selection after the same short wait. None
# of these three waits for anything outside the process: they are the minute the lead's terminal must stand still (LEAD_STILL).
PROCESS_AFTER = 60
# How long a seat is kept while the next move waits on something outside the process or on another agent (hosted checks, the
# Governor, a review, a correction, the owner, another Task): a fresh lead session costs tokens, and the lead is told when it ends.
EXTERNAL_AFTER = 120
# The steps named `await-*` that the process runs for a long or open-ended wait, where the lead has nothing to do: they take
# PROCESS_AFTER. A step the process runs for this very Task and finishes in a minute or two (the start, the scope, the
# verification of the publication, the source readback) is not here: the seat stays with its lead, so no second lead is launched
# when the step ends. Every other `await-*` step, and an owner decision, waits on something else and takes EXTERNAL_AFTER.
PROCESS_RUN = ("await-security-launch", "await-process-defect-repair", "await-evidence", "await-admission", "await-project-admission")
# How long a seat is kept for a dispatch that waits for files another Task is editing. Nothing is the lead's to do
# and the process sends the dispatch itself, so the seat goes to the queue at once; the Task keeps its place in line
# for the files (admission.file_line) and for a seat (director.slot_queue).
FILES_AFTER = 60
# Worker stages whose idle turns idle_worker ends: an acknowledged turn of one of them has its own bound.
ATTENDED = ("plan", "conformance", "qa", "development", "security")
STAMPS = ("reservedAt", "sendClaimedAt", "acknowledgedAt", "settledAt")


def record_of(state, issue):
    """The Task, else the existing pull request, that this issue's seat belongs to."""
    return state.get("tasks", {}).get(str(issue)) or state.get("migrationInventory", {}).get(str(issue)) or {}


def last_change(state, issue):
    """When a turn of this issue was last reserved, sent, acknowledged or settled."""
    from .dispatch import unstarted
    rows = [row for row in state.get("actions", {}).values() if row.get("issue") == issue and not unstarted(row)]
    # A handoff the process refused became its lead's step when the refusal was recorded, not when its worker began.
    return max([int(row.get(stamp) or 0) for row in rows for stamp in STAMPS]
               + [int((row.get("receiptRefusal") or {}).get("at") or 0) for row in rows], default=0)


def own_turns(state, lead):
    """The stage turns the lead carries itself in its own terminal and has not settled."""
    return [row for row in state.get("actions", {}).values()
            if row.get("issue") == lead["issue"] and row.get("epoch") == state.get("epoch") and row.get("id") != lead["id"]
            and row.get("status") in ("reserved", "launched", "acknowledged")
            and (row.get("architectRequest") or {}).get("selfStage") and row.get("terminal") == lead.get("terminal")]


def mark(state, issue):
    """What tells one state of the Task from the next: where it stands and every turn of its work that delivered.
    A turn that was ended with a yielded seat, the turn that follows it, and a launch that failed before any worker
    started change nothing: none of them is a turn of the work (dispatch.uncounted)."""
    from .dispatch import uncounted
    record = record_of(state, issue)
    turns = sorted((row.get("id"), row.get("disposition")) for row in state.get("actions", {}).values()
                   if row.get("issue") == issue and row.get("stage") not in ("issue-team", "backlog-filing")
                   and row.get("status") == "settled" and not uncounted(row)
                   and not (isinstance(row.get("idleClosed"), dict) and row["idleClosed"].get("seatYielded")))
    # The plan the project's start was recorded for is part of where it stands: a Task that gave up its seat to
    # wait for its start is seated again when the start is recorded.
    where = [record.get(key) for key in ("stage", "correction", "head", "next")]
    if (record.get("started") or {}).get("plan"):
        where.append(record["started"]["plan"])
    return hashlib.sha256(repr((where, turns)).encode()).hexdigest()[:16]


def held_elsewhere(state, lead):
    """Whether something other than the lead holds the next move: a worker's turn that is out or a review that is
    running. A stage the lead carries itself is the lead's own move."""
    own = {row["id"] for row in own_turns(state, lead)}
    out = any(row.get("issue") == lead["issue"] and row.get("epoch") == state.get("epoch") and row.get("id") != lead["id"]
              and row.get("id") not in own and row.get("status") in ("reserved", "launched", "acknowledged")
              and row.get("stage") != "backlog-filing" and not row.get("receiptRefusal")
              for row in state.get("actions", {}).values())
    return out or any(review.get("running") and review.get("issue") == lead["issue"]
                      for review in state.get("taskPRReviewAttempts", {}).values())


def turns_out(state, lead):
    """The turns of this seat's Task that are out with somebody other than the lead. Work beside the teams (a
    delivery review, a Governor case) holds no seat and is not among them."""
    from .director import BESIDE_TEAMS
    own = {row["id"] for row in own_turns(state, lead)}
    return [row for row in state.get("actions", {}).values()
            if row.get("issue") == lead["issue"] and row.get("epoch") == state.get("epoch") and row.get("id") != lead["id"]
            and row.get("id") not in own and row.get("status") in ("reserved", "launched", "acknowledged")
            and row.get("stage") not in BESIDE_TEAMS and not row.get("receiptRefusal")]


def finished(state, issue):
    """The existing pull request of this issue when its completion is measured complete on its registered head: the
    tracker says so and only the delivery review is left. None for a registered Task and for any other state."""
    entry = state.get("migrationInventory", {}).get(str(issue)) or {}
    check = entry.get("completionCheck") or {}
    if (str(issue) in state.get("tasks", {}) or not entry.get("pr") or not entry.get("verifyCompletion")
            or entry.get("ownerDecision") or (check.get("next"), check.get("head")) != ("complete", entry.get("head"))):
        return None
    return entry


def needs_no_team(state, issue):
    """Why this existing pull request takes no seat, or None: it is verified complete on its head and waits for its
    hourly delivery review, or that review approved the head and it waits for the train. A review of this head that
    did not approve it is a correction, and a correction has a team."""
    entry = finished(state, issue)
    if not entry:
        return None
    from .issue_team import base_conflict
    from .review_repair import owed_threads
    if base_conflict(entry) or owed_threads(state, issue, entry):
        # A head that no longer merges, or review comments nobody answered, are its developer's to correct.
        return None
    reviews = sorted((row for row in state.get("actions", {}).values()
                      if row.get("issue") == issue and row.get("stage") == "delivery-review" and row.get("status") == "settled"
                      and row.get("head") == entry["head"] and row.get("assessment")),
                     key=lambda row: row.get("settledAt") or 0)
    where = f"PR #{entry['pr']} is verified complete on {str(entry['head'])[:12]}"
    from .task_completion import ready_given_on
    if not reviews and (entry.get("completionCheck") or {}).get("status")=="Ready" and ready_given_on(state,issue,entry["head"]):
        # The board still says Ready, which the hourly review does not list: the process returns it to Complete first.
        return where + " and the process returns it to Complete for the hourly delivery review, which needs no team"
    if not reviews:
        return where + " and waits for the hourly delivery review, which needs no team"
    if reviews[-1].get("disposition") == "approved":
        return where + " and its delivery review approved it: it waits for the train, which needs no team"
    return None


def awaits_train(state, issue):
    """Why this existing pull request is delivered and needs nobody, or None: it is verified complete on its head and a
    delivery review approved that head, so it waits for the train (Ready, or Complete about to be Ready)."""
    entry = finished(state, issue)
    if not entry:
        return None
    from .issue_team import base_conflict
    from .review_repair import owed_threads
    if base_conflict(entry) or owed_threads(state, issue, entry):
        return None
    for key in state.get("stages", {}).get(f"{issue}/delivery-review", []):
        row = state["actions"].get(key) or {}
        if row.get("disposition") == "approved" and row.get("head") == entry["head"]:
            return f"PR #{entry['pr']} is verified complete on {str(entry['head'])[:12]} and its delivery review approved it"
    return None


def attended(row):
    """Whether a worker has this turn and idle_worker ends it if the worker stops."""
    return row.get("status") == "acknowledged" and row.get("stage") in ATTENDED


def file_wait(state, lead):
    """The wait of a seat whose dispatch is in the file queue, or None. The process sends that dispatch itself when
    the files are free, so the step is nobody's meanwhile: the seat is never taken for it as an idle lead's."""
    from .admission import file_waits
    wait = next((row for number, row in file_waits(state) if number == lead["issue"]), None)
    return wait and dict(kind="files", bound=FILES_AFTER, ends=[], since=int(wait.get("since") or 0),
                         step="its dispatch waits for files another Task is editing: "
                         f"{' '.join(str(wait.get('reason') or '').split())[:200]}; the release of those files ends the wait")


def process_step_held(task):
    """Whether the Governor's ruling returned this Task to a step the process itself refused (stop_rulings): the process runs
    it again, and no lead is called for it until its measurement is recorded (task_publication clears the mark)."""
    mark = task.get("processStep") or {}
    return bool(mark and mark.get("head") == (task.get("publication") or {}).get("head")
                and task.get("stage") == mark.get("step") == "verify-task-completion")


def gates_measured(state, issue):
    """Why a registered Task whose published head the process is measuring needs no team, or None. Its failed
    delivery gates each have an owner outside the team's seat (gate_findings.OWNERS): the process returns the Task to
    a stage with the finding, or decides the gate, and the Task is seated again when a stage needs a worker."""
    from .gate_findings import OWNED
    task = state.get("tasks", {}).get(str(issue)) or {}
    check, published = task.get("completionCheck") or {}, task.get("publication") or {}
    if task.get("stage") == "publish-task-pr" and not task.get("active"):
        # The process publishes the pull request itself; a refusal it cannot lift goes to the Governor (task_publication).
        return "the process publishes this Task's pull request, which needs no team"
    if task.get("stage") != "verify-task-completion" or task.get("active"):
        return None
    if not published.get("pr"):
        return "the process takes this Task's completion check itself, which needs no team"
    if (task.get("publicationError") or {}).get("stage") == "verify-task-completion" or process_step_held(task):
        # The process's own step is refused and it runs it again every pass (task_publication): no step is left to the team,
        # whatever the recorded check says is next, and no ruling that resumes the Task changes whose step it is.
        return (f"the process's own completion step of PR #{published['pr']} was refused and it runs it again, which needs "
                "no team")
    if check.get("head") != published.get("head"):
        # No completion check of the published head yet (none, or one of an older head): the process measures it on its
        # own pass (task_publication, the process lane) and takes no seat for that. What the check then says decides.
        last = (f"its last recorded measurement is of {str(check['head'])[:12]} ({check.get('next')})" if check.get("head")
                else "none is recorded yet")
        return (f"the process measures the completion of PR #{published['pr']} on {str(published.get('head'))[:12]} and has "
                f"not yet recorded that measurement ({last}): its step is waiting for its turn in the process lane or is "
                "running, which needs no team")
    if check.get("next") == "review-task-security" and security_in_hand(state, issue, published.get("head")):
        return (f"the security review of PR #{published['pr']} on {str(published.get('head'))[:12]} is out or settled and the "
                "process publishes and records it, which needs no team")
    if check.get("next") not in OWNED:
        return None
    what = ("fails " + ", ".join(check.get("failed") or []) if check.get("next") == "resolve-task-gates"
            else "waits for its hosted checks" if check.get("next") == "await-task-checks" else "answers " + check["next"])
    return (f"PR #{published['pr']} is published on {str(published.get('head'))[:12]} and its completion {what}: the "
            "process owns that, which needs no team")


def security_in_hand(state, issue, head):
    """Whether a security review of this published head is out, or settled with a verdict, and is not yet recorded for
    it: the process reads its answer and records it itself, so a lead seated now would be asked to dispatch a review that
    is already out. Only a review the process can advance counts."""
    recorded = ((state.get("tasks", {}).get(str(issue)) or {}).get("securityReview") or {})
    if recorded.get("head") == head:
        return False
    from .dispatch import unstarted
    for key in state.get("stages", {}).get(f"{issue}/security", []):
        row = state.get("actions", {}).get(key) or {}
        if row.get("head") != head or unstarted(row) or row.get("disposition") in ("not-delivered", "interrupted"):
            # A launch that never started a worker, or a turn that ended without a verdict, leaves nothing for the
            # process to read or record: the review is owed again, and the dispatch is a team's step.
            continue
        if row.get("status") in ("reserved", "launched", "acknowledged") or (row.get("status") == "settled" and row.get("assessment")):
            return True
    return False


def no_team_reason(state, issue, now=None, *, asking=False):
    """Why no team step is owed to this Task now, or None while one is: the one predicate for whether the Task is
    queued for a seat, is launched a lead, and is kept a slot as a blocker. A lead that asks for admission (`asking`)
    is not refused for a recorded hold: the dispatch gate asks the hold again there, so a stale hold can lift. A Task with nothing for a team to take
    waits where it stands, takes no seat and costs none; it is queued again by the event that gives it a step (a
    review comment, a failed gate with a finding, a lifted hold, its files free)."""
    task = state.get("tasks", {}).get(str(issue))
    if not task:
        return needs_no_team(state, issue)
    stage = str(task.get("stage") or "")
    if stage in ("complete", "done", "owner-decision", "await-split-delivery") or str(issue) in state.get("landedTasks", {}):
        return f"the Task is at {stage}, which no team works"
    if task.get("active"):
        return None
    done = gates_measured(state, issue) or process_owned(state, issue)
    if done:
        return done
    check = task.get("completionCheck") or {}
    if stage == "verify-task-completion" and check.get("next") == "complete":
        return "the Task is verified complete and waits for its train, which needs no team"
    from .dispatch_wait import standing
    wait = None if asking else standing(state, issue)
    if wait:
        return "the process holds its dispatch: " + " ".join(str(wait.get("reason")).split())[:200]
    if stage == "development":
        # Its development edits files another Task holds: a lead seated for it would only wait for them and give the seat
        # up again, so it takes no seat until they are free (measured from the journal, as the dispatch gate measures).
        names = (task.get("resources") or {}).get("files") or []
        if names:
            from .admission import files_free
            if not files_free(state, issue, names, now):
                return "its development waits for files another Task edits, and takes a seat when they are free"
    if asking:
        return None
    last = (task.get("seatYields") or [{}])[-1]
    if last.get("kind") == "files" and last.get("blockers") and blockers_hold(state, issue, last["blockers"]):
        return "its dispatch waits for files Task " + ", ".join(f"#{n}" for n in last["blockers"]) + " still edits"
    waited = (state.get("fileWaits") or {}).get(str(issue)) or {}
    if waited.get("files"):
        from .admission import files_free
        if not files_free(state, issue, waited["files"], now):
            return "its dispatch waits for files another Task edits, and the process sends it when they are free"
    if last.get("kind") == "files":
        # A Task that gave its seat up for files is asked the dispatch gate's own question each pass: it takes no seat
        # while that gate would still refuse it, and joins the queue with its wait the moment the holder lets go.
        from .admission import FilesHeld, claim_conflict
        try:
            claim_conflict(state, issue)
        except FilesHeld as held:
            return "its dispatch waits for files another Task edits: " + " ".join(str(held).split())[:200]
    return None


def process_owned(state, issue):
    """Why a registered Task at an adjudicate stage needs no team now, or None: the Governor rules there, and the
    process returns the Task to a team stage itself. (publish-task-pr and the measured completion checks are named by
    gates_measured.) A plan draft owed to the Task is a step for a team role."""
    task = state.get("tasks", {}).get(str(issue)) or {}
    stage = str(task.get("stage") or "")
    from .workflow import draft_cause
    if draft_cause(state, issue):
        return None
    if stage.startswith("adjudicate"):
        return f"the Task is at {stage}, which the process carries and needs no team"
    return None


def process_wait(channel, state, lead):
    """Why nobody owes this seat a step although no worker is at a turn, as dict(step, kind, bound, ends), or None
    while the wait has a bound of its own.

    kind "held": the process holds the next move, and what ends the wait is named in the step. kind "files": the
    dispatch is in the file queue; no ruling frees files, so it never goes to the Governor. kind "process": the
    Task is at a stage the process carries, which needs no team. kind "owed": the step would be the lead's, and the
    process refuses it."""
    from .issue_team import PROCESS_HELD, team_status
    issue = lead["issue"]
    try:
        out = turns_out(state, lead)
        if out:
            if any(attended(row) for row in out):
                return None
            row = out[0]
            return dict(kind="held", bound=HELD_AFTER, ends=sorted(item["id"] for item in out),
                        step=f"the {row['stage']} turn {row['id'][:12]} is {row['status']} and has returned nothing; "
                             "a worker that acknowledges it or a result ends the wait")
        if any(review.get("running") and review.get("issue") == issue for review in state.get("taskPRReviewAttempts", {}).values()):
            return None
        status = team_status(channel, state, issue)
        step = status.get("nextAction") or {}
        named = str(step.get("next") or "")
        if named in PROCESS_HELD or named.startswith("await"):
            why = " ".join(str(step.get("reason") or "").split())
            return dict(kind="held", bound=PROCESS_AFTER if named in PROCESS_RUN else EXTERNAL_AFTER, ends=[], step=f"{named}{': ' + why if why else ''}; the process holds "
                        "this step and a change of the Task's state ends the wait")
        wait = file_wait(state, lead)
        if wait:
            return wait
        if step:
            # A launch the process delays after failed launches: the delay is its bound.
            return None
        stage = status.get("stage")
        if status.get("role") and stage in channel.cfg.get("targets", {}):
            from .admission import FilesHeld
            from .director_channel import dispatch_error
            error = dispatch_error(channel, state, issue, stage)
            refused = error and (" ".join(str(error).split()) or fault(error))
            if isinstance(error, FilesHeld):
                # Files another Task edits: the dispatch joins the file queue and the process sends it when they are free.
                return dict(kind="files", bound=FILES_AFTER, ends=[], queue=(status["role"], error),
                            step=f"its {stage} dispatch waits for files another Task is editing: {refused[:200]}; the "
                                 "release of those files ends the wait")
            from .admission import LaunchHeld
            # A gate outside the team (an owner's Question, the iteration, a start) is no step the lead can take.
            return refused and dict(kind="owed", bound=EXTERNAL_AFTER if isinstance(error, LaunchHeld) else IDLE_AFTER, ends=[],
                                    step=f"dispatching {stage} is refused: {refused}")
        done = needs_no_team(state, issue) or gates_measured(state, issue)
        if done:
            return dict(kind="process", bound=FINISHED_AFTER, ends=[], step=done)
        error = " ".join(str(record_of(state, issue).get("publicationError") or "").split())[:200]
        return dict(kind="process", bound=PROCESS_AFTER, ends=[],
                    step=f"the process is at {stage} and has not moved it{': ' + error if error else ''}")
    except (KeyError, TypeError, ValueError):
        return None


def unread_result(cfg, state, lead):
    """The lead's own turn whose signed result lies in its outbox and was not read yet, or was refused only for its
    order (no acknowledgment before it, a request that ran out), or None. Such a turn is finished work: the receipt
    pass takes it up or hands it back with its command, and no seat is given up over it meanwhile."""
    from .dispatch import Refused
    from .worker_receipts import UNACKNOWLEDGED, action_area
    for row in own_turns(state, lead):
        if (row.get("receiptRefusal") or {}).get("reason") not in (None, UNACKNOWLEDGED, "expired request"):
            continue
        try:
            if (action_area(cfg, row["id"]) / "outbox/settle.json").is_file():
                return row["id"]
        except (OSError, KeyError, TypeError, Refused):
            continue
    return None


def end_turns(state, lead, now, ends=()):
    """End the stage turns the lead carried itself, and the turns that returned nothing, as not delivered, so the
    next lead is given the stage again."""
    task = state.get("tasks", {}).get(str(lead["issue"])) or {}
    for row in [*own_turns(state, lead), *(row for row in turns_out(state, lead) if row["id"] in ends)]:
        row.update(status="settled", disposition="interrupted", settledAt=now,
                   idleClosed=dict(terminal=row.get("terminal"), reminders=0, at=now, toolOutage=False, seatYielded=True))
        if task.get("active") == row["id"]:
            task["active"] = None
        # A recheck the turn took at its reservation was answered by nobody: it is owed again.
        from .workflow import restore_recheck
        restore_recheck(state, row)


def draft_scope(cfg, state, issue):
    """The files a successor plan's draft lists beyond the recorded scope decision, read from the drafts of the
    turns that ended with a yielded seat (refused for scope, or handed in and never taken); empty when there are none.
    The Governor can grant them, which is what such a Task has been waiting for."""
    return yielded_draft(cfg, state, issue)[0]


def stage_note(cfg, state, action, grant):
    """What the brief of a lead's own refinement turn says when the turn before it ended with a yielded seat and
    left a draft that needs more scope. The draft is put in the grant, so the work is not done a second time."""
    try:
        files, text = yielded_draft(cfg, state, action.get("issue")) if action.get("stage") == "refinement" else ([], "")
        if not files:
            return ""
        kept = Path(grant) / "yielded-draft.md"
        kept.write_text(text)
        kept.chmod(0o444)
    except (OSError, KeyError, TypeError, ValueError):
        return ""
    return ("\nThe lead before you drafted this plan and lost its seat before the draft was taken: read it in "
            "/run/process-grant/yielded-draft.md and start from it." + scope_note(cfg, state, action["issue"], files))


def yielded_draft(cfg, state, issue):
    """(files beyond the recorded scope decision, draft text) of the newest such draft, or ([], "")."""
    import json
    from .dispatch import Refused
    from .plans import extract_scope
    from .scope_amendment import successor_task
    from .worker_receipts import action_area
    task = successor_task(state, issue)
    if not task or not cfg or "checkoutRoot" not in cfg:
        return [], ""
    decided = set(task["scopeDecisions"][task["scopeDecision"]]["resources"]["files"])
    for key in reversed(state.get("stages", {}).get(f"{issue}/refinement", [])):
        row = state["actions"].get(key) or {}
        if not (row.get("architectRequest") or {}).get("selfStage") or row.get("disposition") not in (None, "interrupted"):
            continue
        area = action_area(cfg, key)
        digests = []
        for name, field in (("grant/settle-refused.json", None), ("outbox/settle.json", "request")):
            try:
                packet = json.loads((area / name).read_bytes()[:1 << 20])
                digests.append(str((packet[field] if field else packet)["assessment"]))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        for digest in digests:
            try:
                raw = (area / "outbox" / (digest + ".assessment")).read_bytes()[:1 << 20]
                gap = sorted(set(extract_scope(json.loads(raw)["text"], task["criteria"])) - decided)
            except (OSError, ValueError, KeyError, TypeError, Refused):
                continue
            if gap:
                return gap, json.loads(raw)["text"]
    return [], ""


def wrote_since(area):
    """When the lead last wrote something the process has to take up: a request, or a file of a stage it carries.
    A lead that handed something in is not idle, whatever the journal has recorded of it yet."""
    newest = 0
    for folder in (area / "outbox", area / "stage-out"):
        try:
            for path in folder.rglob("*"):
                if path.is_file():
                    newest = max(newest, int(path.stat().st_mtime))
        except OSError:
            continue
    return newest


def fault(error):
    """An error in words for a log line or a recorded reason: never an exception's bare name. A fault of the process
    is named with what it missed and its place, `KeyError 'head' at issue_team.py:612 in owed_step`. Only a missing
    key or index is named, since that is the program's own name for what it looked up; the text of any other error
    is left out here, as it may repeat what a worker or a remote wrote. A refusal or a journal conflict is the
    process's own answer, worded where it is raised: it is named alone and its caller adds those words."""
    import traceback
    from .dispatch import Refused
    if isinstance(error, (Refused, Conflict)):
        return type(error).__name__
    frames = traceback.extract_tb(error.__traceback__)
    frames = [frame for frame in frames if "/runtime/" in frame.filename] or frames
    place = f"{Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}" if frames else "an unknown place"
    missed = " " + " ".join(str(error).split())[:80] if isinstance(error, LookupError) and str(error) else ""
    return f"{type(error).__name__}{missed} at {place}"


def idle_step(channel, state, lead):
    """The step nobody is taking for this seat, in words, or None while the process holds the next move. An error
    of the process is the caller's to name."""
    from .issue_team import owed_step, team_status, unowned_existing
    step = owed_step(channel, state, lead)
    if step or held_elsewhere(state, lead):
        return step
    # A Task that has no step for anyone holds its seat for nothing as well.
    return unowned_existing(state, lead["issue"], team_status(channel, state, lead["issue"]))


def failed_check(channel, state, lead, failure):
    """The idle judgement of a seat whose minute check the process itself fails on. The lead cannot be reminded and
    its dispatch cannot be sent while that lasts, so the seat is judged on the failure: after the idle bound the Task
    is held as a process defect. A worker at its turn keeps the seat."""
    if held_elsewhere(state, lead):
        return None
    return dict(kind="defect", bound=IDLE_AFTER, ends=None,
                step=f"the process fails on the minute check of this seat with {failure}, so its lead is neither reminded nor relieved")


def still_since(lead, info):
    """When the lead's terminal last stopped, or None while it works or is not the lead's own."""
    from .idle_worker import IDLE
    if (not info or info.get("state") != "live" or info.get("address") != lead.get("terminal")
            or (info.get("status") or {}).get("state") not in IDLE):
        return None
    return int(info.get("status_ms") or 0) // 1000


def delivered(lead, step):
    """When this step was first delivered to this lead by the process (issue_team.remind_idle_lead), or None. A
    lead's idle time on a step it owes starts there, never before: time a worker spent, or time before the lead was
    told, is not the lead's."""
    told = lead.get("idleReminders") or {}
    if told.get("step") != hashlib.sha256(str(step).encode()).hexdigest()[:16]:
        return None
    return int(told.get("first") or told.get("at") or 0) or None


def due(state, lead, step, since, now, changed=0, *, bound=IDLE_AFTER, ends=None):
    """Whether this seat yields now. `changed` is when the broker last saw the Task's state differ. `ends` names
    the turns that returned nothing, when those are what the seat waits on."""
    if not step or since is None or now - since < LEAD_STILL:
        return False
    if ends is None and held_elsewhere(state, lead):
        return False
    if ends is not None and (sorted(row["id"] for row in turns_out(state, lead)) != sorted(ends)
                             or any(attended(row) for row in turns_out(state, lead))):
        return False
    if any("releasedAt" not in hold for hold in lead.get("rateHolds", {}).values()):
        return False
    return now - max(last_change(state, lead["issue"]), changed) >= bound


IDLE_REPLACEMENTS = 2   # fresh leads seated for a step the lead left undone, for each stage, before the Governor rules


def step_key(step):
    """The step without the receipts it names: the same step given again as a new turn is the same step."""
    return hashlib.sha256(re.sub(r"[0-9a-f]{12,}", "#", " ".join(str(step).split())).encode()).hexdigest()[:16]


def reason(step, bound=IDLE_AFTER):
    minutes = f"{bound // 60} idle minute{'s' if bound >= 120 else ''}"
    return f"yielded its seat after {minutes}: {' '.join(str(step).split())[:900]}"


def give_up(state, lead, step, now, *, kind="owed", bound=IDLE_AFTER, ends=(), cfg=None, told=False):
    """Stand the lead down and queue its Task behind the rest, or stop it for the Governor on the second yield at the
    same step with nothing changed. A Task at a stage the process carries is never stopped here: a stop would take
    it out of the process's hands. Returns "yielded" or "stopped"."""
    issue = lead["issue"]
    record = record_of(state, issue)
    if kind == "owed" and str(issue) in state.get("tasks", {}):
        from .scope_amendment import park_handoff, refused_handoff
        handoff = refused_handoff(state, issue)
        if handoff and record.get("active") == handoff["id"]:
            # A plan scope decision its lead left unmade is not yielded with: the Governor's scope kind decides it.
            park_handoff(cfg, state, handoff, now)
            lead.update(status="settled", disposition="owner-decision", settledAt=now)
            return "scope"
    key = step_key(step)
    marked = mark(state, issue)
    before = record.get("seatYields") or []
    # The same state twice is the cycle, whatever words the step has: a new turn of the same stage reads differently.
    again = bool(before) and before[-1].get("mark") == marked
    scope = draft_scope(cfg, state, issue) if again and kind not in ("process", "defect", "files") else []
    end_turns(state, lead, now, ends)
    row = dict(at=now, step=key, mark=marked, lead=lead["id"], kind=kind, reason=reason(step, bound))
    if kind == "files":
        row["blockers"] = sorted({int(number) for number in re.findall(r"task #(\d+)", str(step))})
    record["seatYields"] = [*before[-4:], row]
    stage = str(record.get("stage") or "")
    replaced = (record.get("idleReplacements") or {}).get(stage, 0)
    idle = (told or again) and kind not in ("process", "files", "defect", "refused")
    if kind == "defect" or (idle and replaced >= IDLE_REPLACEMENTS):
        # A step its leads were told and left undone is the Governor's only after the leads that replace them are spent:
        # a lead that sits idle is no decision for anyone but the process, which seats another.
        stop(state, issue, record, step, now, scope=scope, defect=kind == "defect",
             told=bound if told and not again else None)
        lead.update(status="settled", disposition="owner-decision", settledAt=now)
        return "stopped"
    if idle:
        record["idleReplacements"] = {**(record.get("idleReplacements") or {}), stage: replaced + 1}
        print(f"Task #{issue}: its lead left the step undone ({' '.join(str(step).split())[:200]}); a fresh lead replaces it "
              f"({replaced + 1} of {IDLE_REPLACEMENTS} at {stage}) and no Governor turn or owner Alert is spent",
              file=sys.stderr, flush=True)
    record.update(slotWait=now, slotYielded=now)
    record.pop("slotResumed", None)
    # An interrupted lead is the one the team service replaces through the normal admission.
    lead.update(status="settled", disposition="interrupted", settledAt=now, seatYield=dict(step=key, at=now))
    return "yielded"


def stop(state, issue, record, step, now, *, scope=(), defect=False, told=None):
    """The Governor stop of a Task whose lead left its step undone: one lead that was told the step (`told` is the
    idle bound it passed), or two leads in turn in the same state. `scope` names the files its successor plan needs
    beyond the recorded scope decision: the Governor can then grant them. `defect`: the process failed on the seat
    itself, which no ruling repairs; the Task is held for repair and examined again when the kit changes."""
    from .stop_rulings import entry_stop, task_stop
    why = f"two leads in turn left the same step undone with nothing changed between: {' '.join(str(step).split())[:300]}"
    if told:
        why = (f"its lead was told this step and left it undone for {told // 60} idle minutes, and it is not a step the "
               f"process can take for it: {' '.join(str(step).split())[:300]}")
    if defect:
        why = " ".join(str(step).split())[:300]
        stop(state, issue, record, step, now)
        from .stop_rulings import examined
        own = record["ownerDecision"]
        for key in ("noticed", "quiet"):
            own.pop(key, None)
        own.update(reason=why, stopped=why, defect=True, examined=examined(state, issue))
        return
    if str(issue) in state.get("tasks", {}):
        stage = record.get("stage")
        receipt = hashlib.sha256(repr((state.get("project"), issue, "seat-yield", record["seatYields"][-1]["step"],
                                       record["seatYields"][-1]["mark"])).encode()).hexdigest()
        asked = dict(stage=stage, resume=stage, receipt=receipt, reason=why)
        if scope:
            asked.update(stage="refinement", resume="plan", reason=f"the successor plan needs {', '.join(scope)} beyond its recorded "
                         "scope decision, and two leads in turn left that undecided")
        record["ownerDecision"] = dict(task_stop(state, issue, record, asked, now), **(dict(scope=list(scope)) if scope else {}))
        record.update(stage="owner-decision", active=None)
        return
    from .owner_park import needed_stage
    record["ownerDecision"] = entry_stop(state, issue, record, dict(pr=record["pr"], head=record["head"], reason=why, quiet=True,
                                                                    stage=needed_stage(state, issue, record) or "development"), now)


def resting(state, issue, now):
    """Whether this Task yielded its seat a moment ago: the queue and selection have the seat first."""
    record = record_of(state, issue)
    since = record.get("slotYielded")
    if not since or record.get("slotWait") != since:
        return False
    last = (record.get("seatYields") or [{}])[-1]
    if comments_since(state, issue, record, last):
        # Review comments (a draft train's too) were recorded after the seat was given up: the Task owes a correction
        # or a reason now, so the yield no longer says it has nothing for a team.
        return False
    if last.get("kind") == "files":
        # It waits for files: a new lead has nothing to send until a Task that holds them lets go. A refusal that
        # names no Task is not seated for again and again: it rests until the Task's own state changes.
        wait = state.get("fileWaits", {}).get(str(issue)) or {}
        if wait.get("files"):
            # It is not seated to learn that it must still wait: it takes no seat while the files it asked for are
            # not free for it, whoever the refusal named then.
            from .admission import files_free
            if not files_free(state, issue, wait["files"], now):
                return True
        if last.get("blockers"):
            return blockers_hold(state, issue, last["blockers"])
        return mark(state, issue) == last.get("mark")
    if last.get("kind") in ("held", "process", "refused"):
        # The process held the next move: a new lead has nothing to do until the Task's state changes. A stage the
        # process carries needs no team at all; any other such wait is looked at again by a lead after a while.
        if last["kind"] == "process":
            from .review_wait import PROCESS_STAGES
            stage = str(record.get("stage") or "")
            if stage in PROCESS_STAGES or stage.startswith("adjudicate"):
                # Rests while the process owns the step; the moment the completion check says a team is owed
                # (review-task-security, a gate to develop) the Task is in the queue.
                return bool(record.get("active") or no_team_reason(state, issue, now))
            return mark(state, issue) == last.get("mark")
        return mark(state, issue) == last.get("mark") and now - since < HELD_REST
    # Any other yield rests for the queue and selection to have the seat first; a change of the Task's own state ends the rest.
    return now - since < REST and mark(state, issue) == last.get("mark")


def comments_since(state, issue, record, last):
    """Whether unresolved review comments were recorded for this Task's pull request after its last yielded seat."""
    from .review_threads import recorded
    task = state.get("tasks", {}).get(str(issue))
    pr = ((task or {}).get("publication") or {}).get("pr") if task else record.get("pr")
    seen = (state.get("reviewThreads") or {}).get(str(pr)) or {}
    return bool(pr and recorded(state, pr) and int(seen.get("at") or 0) > int(last.get("at") or 0))


def blockers_hold(state, issue, blockers):
    """Whether a Task that gave its seat up for files still waits on the Tasks it named: one of them still edits
    (holds_files) and, when it records a claim, claims (admission.claimed_files, the reading the dispatch uses) a file
    this Task needs. A blocker with no recorded claim, or a repair of its pull request out, holds as before."""
    from .admission import claimed_files
    task = state.get("tasks", {}).get(str(issue)) or {}
    files = set(((state.get("fileWaits") or {}).get(str(issue)) or {}).get("files") or (task.get("resources") or {}).get("files") or [])
    for number in blockers:
        if not holds_files(state, number):
            continue
        row = state.get("tasks", {}).get(str(number)) or {}
        if files and row.get("launchAdmission") and not repair_out(state, number) and not files & set(claimed_files(row, state, number)):
            continue
        return True
    return False


def repair_out(state, number):
    return any(row.get("repairPr") and row.get("status") != "settled" and row.get("issue") == number
               for row in state.get("actions", {}).values())


def holds_files(state, number):
    """Whether this Task still edits: it is not landed and writes now (admission.writes_now), or a repair of its pull
    request is out."""
    from .admission import writes_now
    task = state.get("tasks", {}).get(str(number))
    if task and str(number) not in state.get("landedTasks", {}) and writes_now(state, number, task):
        return True
    return repair_out(state, number)


def yields(record):
    return len((record or {}).get("seatYields") or [])


def place_note(record):
    """What `process-broker places` adds for a Task that waits because its seat yielded."""
    rows = (record or {}).get("seatYields") or []
    if not rows or not record.get("slotYielded") or record.get("slotWait") != record["slotYielded"]:
        return ""
    return f"; {rows[-1]['reason']} (yielded {len(rows)} time{'s' if len(rows) != 1 else ''})"


OWN_TURN = re.compile(r"\byour \w[\w-]* assignment [a-f0-9]+ is ready in this session")


def brief_note(state, issue, cfg=None):
    """What a new lead is told when the lead before it yielded the seat."""
    rows = record_of(state, issue).get("seatYields") or []
    if not rows:
        return ""
    return _brief(rows) + scope_note(cfg, state, issue)


def scope_note(cfg, state, issue, files=None):
    """The scope the last lead's draft needed and the command that admits it, so the new lead does not draft the
    same plan into the same refusal."""
    try:
        files = draft_scope(cfg, state, issue) if files is None else files
    except (OSError, KeyError, TypeError, ValueError):
        files = []
    if not files:
        return ""
    return (f" The draft of the lead before you lists {', '.join(files)} beyond the recorded plan scope decision, and a "
            f"draft with them is refused until they are admitted. If the criteria need those files, run process-director "
            f"amend-plan-scope {issue} " + " ".join("--add " + name for name in files) + " --reason \"<why the criteria need "
            "them>\" before you settle the draft; if they do not, draft the plan without them.")


def _brief(rows):
    if rows[-1].get("kind") in ("held", "process", "files", "refused"):
        return ("\nThe lead before you was stood down because nothing moved this Task while the process held its next "
                f"step: {rows[-1]['reason'].split(': ', 1)[-1]}. Run process-director resume and take the step it names "
                "now, if it names one.")
    step = rows[-1]["reason"].split(": ", 1)[-1]
    if OWN_TURN.search(step):
        # Its own assignment ended with its seat: the new lead is not sent to read an assignment that is gone.
        step = ("an assignment of its own, which ended with its seat and is not yours; the step process-director "
                "resume names gives you a new one")
    return ("\nThe lead before you was stood down because it left this Task's owed step undone for "
            f"{IDLE_AFTER // 60} minutes. The step was: {step}. Run process-director resume "
            "and take the step it names now. If the same step is left undone again, the Task goes to the Governor.")


def clock_of(clock):
    """The monotonic clock of the bound of a failed read: the caller's own clock when it passes one (a rehearsal's)."""
    return clock if clock is not time.time else time.monotonic


def yield_idle_seat(channel, area, state, lead, *, clock=time.time, observe=None, close=None, waiting=None, out=None,
                    failure=None):
    """Give up the seat of a lead that has left its owed step undone. True when the seat was given up. `failure`
    names an error the process made earlier in this lead's minute check: the seat is judged all the same."""
    if not channel.enabled() or lead.get("status") != "acknowledged":
        return False
    if waiting is None:
        from .issue_team import unanswered_request as waiting
    if waiting(area):
        return False
    if unread_result(channel.cfg, state, lead):
        # The receipt is examined first: a result handed in is never interrupted unread.
        return False
    step = owed = None
    if not failure:
        try:
            step = idle_step(channel, state, lead)
        except Exception as error:  # the step could not be computed: that is judged, not skipped
            from .dispatch import transient
            from .read_faults import hold
            if transient(error) and hold(channel, "Seat judgement", error, issue=lead["issue"], clock=clock_of(clock), out=out):
                # A read that failed says nothing of the seat: it is not judged this minute and is read again, for
                # five minutes. The same failure standing longer is judged as a failure of the process, as it was before.
                raise
            failure = fault(error)
        else:
            from .read_faults import clear
            clear(channel, "Seat judgement", lead["issue"])
    if step and not failure:
        try:
            from .issue_team import owed_step
            owed = owed_step(channel, state, lead)
        except Exception:  # not known to be the lead's own step: the seat is judged as one nobody was told of
            owed = None
    if failure:
        found = failed_check(channel, state, lead, failure)
    else:
        found = file_wait(state, lead) if step else None
        found = found or (dict(kind="owed", bound=IDLE_AFTER, ends=None, step=step) if step else process_wait(channel, state, lead))
    if found and found["kind"] == "owed" and step:
        # A lead whose call for this step the process refused or answered with no turn did not leave it undone: the step is
        # the process's to answer. The seat is held for that answer and no lead is replaced for it. Only for a correction
        # development already answered on its head: any other refusal (a launch that failed before the worker started) stays
        # the lead's step, replaced and at its bound the Governor's.
        from .answered_correction import answered
        from .lead_calls import unanswered
        task = state.get("tasks", {}).get(str(lead.get("issue"))) or {}
        call = unanswered(area, delivered(lead, step) or 0) if answered(state, task, task.get("reviewStop")) else None
        if call:
            found = dict(kind="refused", bound=PROCESS_AFTER, ends=[], step=f"{call['answer']}; the process refused this "
                         f"dispatch when the lead called it ({call.get('role') or 'role'}), so the step is the process's and "
                         "a change of the Task's state ends the wait")
    if not found:
        return False
    if found.get("queue"):
        # The refusal is put in the file queue, as a lead's own refused dispatch is: the process sends it from there.
        from .issue_team import queue_file_wait
        role, held = found["queue"]
        queue_file_wait(channel, lead, dict(operation="dispatch-role", issue=lead["issue"], role=role), held, clock=clock)
        return False
    step, how = found["step"], dict(bound=found["bound"], ends=found["ends"] or None if found["kind"] == "owed" else found["ends"])
    if observe is None:
        from .herdr import launch_info as observe
    from .herdr import worker_launch_parent
    now = int(clock())
    # The broker notes when it sees the Task's state differ, so a change no turn records still counts as activity.
    seen = channel.__dict__.setdefault("seatWatch", {})
    marked = mark(state, lead["issue"])
    if lead["id"] in seen and seen[lead["id"]][0] != marked:
        seen[lead["id"]] = (marked, now)
    seen.setdefault(lead["id"], (marked, 0))
    # What the lead handed in counts as its activity, also while the process has not taken it up.
    # A wait for files counts from when the dispatch joined the file queue.
    seen[lead["id"]] = (seen[lead["id"]][0], max(seen[lead["id"]][1], wrote_since(area), found.get("since") or 0))
    told = None
    if found["kind"] == "owed" and step and step == owed:
        # The step is this lead's own: its idle time starts when the step was delivered to it. Until then nothing
        # is counted against the seat; the reminder that follows in this same check delivers it.
        told = delivered(lead, step)
        if told is None:
            return False
        seen[lead["id"]] = (seen[lead["id"]][0], max(seen[lead["id"]][1], told))
    since = still_since(lead, observe(lead["id"], worker_launch_parent(state, lead["id"]), channel.cfg["worktree"]))
    if not due(state, lead, step, since, now, seen[lead["id"]][1], **how):
        return False
    tip, live = channel.store.read()
    current = live["actions"].get(lead["id"], {})
    if (live["epoch"] != state["epoch"] or live.get("owner") != state.get("owner") or current.get("status") != "acknowledged"
            or live.get("issueTeams", {}).get(str(lead["issue"])) != lead["id"]
            or not due(live, current, step, since, now, seen[lead["id"]][1], **how)):
        return False
    done = give_up(live, current, step, now, kind=found["kind"], bound=found["bound"], ends=found["ends"] or (), cfg=channel.cfg,
                   told=told is not None)
    try:
        channel.store.append(tip, live)
    except Conflict:
        return False
    seen.pop(lead["id"], None)
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    if done == "stopped" and found["kind"] == "defect":
        say(f"Task #{lead['issue']} is held as a process defect and its seat is free: {' '.join(str(step).split())[:300]}. "
            "This is a defect in the process")
    elif done == "scope":
        own = live["tasks"][str(lead["issue"])]["ownerDecision"]
        say(f"Task #{lead['issue']} stopped for a Governor ruling: its lead {lead['id'][:12]} left the plan scope decision "
            f"on {', '.join(own['scope'])} unmade for {found['bound'] // 60} idle minutes; the Governor can grant the "
            "scope; its seat is free and the stage is not given again meanwhile")
    elif done == "stopped" and told is not None and "two leads in turn" not in str((record_of(live, lead["issue"]).get("ownerDecision") or {}).get("reason")):
        say(f"Task #{lead['issue']} stopped for a Governor ruling: its lead {lead['id'][:12]} was told its step and left it "
            f"undone for {found['bound'] // 60} idle minutes; its seat is free. The step: {' '.join(str(step).split())[:200]}")
    elif done == "stopped":
        say(f"Task #{lead['issue']} yielded its seat twice at the same step with nothing changed: the Governor rules on it "
            f"and its seat is free. The step: {' '.join(str(step).split())[:200]}")
    else:
        say(f"Task #{lead['issue']} {reason(step, found['bound'])[:260]}. Its lead {lead['id'][:12]} is stood down, the Task "
            "keeps its stage and " + ("waits at the back of the slot queue" if found["kind"] == "owed" else
                                      "takes a seat again when its state changes"))
    try:
        if close is None:
            from .owner_stop import close_lead as close
        close(channel.cfg, live, current)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return True
