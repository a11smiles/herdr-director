"""Read-only: for every seated, queued and parked Task and pull request, the next gates it will face and who would
own the outcome.

The gates are the process's own, run on a copy of the journal state that is thrown away: the admission of a new lead
for a Task that has none, the admission of the dispatch a Task would send next, and the step its lead owes now. A
gate that is not read-only is never run here and is named as skipped: the Requirement review (it can start a review
and file Tasks), the resource and file measurement, and everything a delegated dispatch of an existing pull request
does at the host. Nothing is written to the journal, to the tracker or to a terminal."""
import contextlib
import copy
import io
import sys
import time
from types import SimpleNamespace

from .dispatch import Refused
from .seat_yield import fault

SKIPPED = (
    "Requirement review (analyst.require_task_review): it can start a review and file Tasks",
    "resource and file measurement (admission.project_admission): it runs the project's launch rules",
    "the delegated dispatch of an existing pull request (review_repair, reviewer_launch): it reads and writes at the host",
    "the project's task-start command and every publication step",
)
FINISHED = ("complete", "done")


class Copy:
    """The journal state as it was read. Any write is refused: a gate that writes is not read-only."""

    def __init__(self, state):
        self.state = state

    def read(self):
        return "foresee", copy.deepcopy(self.state)

    def append(self, tip, state):
        raise Refused("foresee is read-only: a gate tried to write the journal")


def channel(cfg, state, *, capacity=None, iteration=None, clock=time.time):
    """A channel over the copy with the broker's admission and only its read-only gates."""
    from .broker import Broker
    store = Copy(state)
    admission = Broker(cfg["project"], store, None, {name: None for name in cfg.get("targets", {})}, clock=clock,
                       machine=cfg.get("machine"), capacity=capacity, archive_plan=lambda *_: None,
                       targets=cfg.get("targets", {}), check_iteration=iteration, premise_config=cfg)
    return SimpleNamespace(cfg=cfg, store=store, enabled=lambda: True, broker=admission)


def owner_of(error):
    """Who has the next move when this gate refuses, in words."""
    from .admission import FilesHeld
    from .dispatch import BudgetExhausted, LaunchWaits
    from .dispatch_wait import GRACE, kind
    if error is None:
        return None
    if not isinstance(error, Refused):
        return "nobody yet: the gate could not be read here (%s)" % fault(error)
    if isinstance(error, FilesHeld):
        return "the process: the dispatch is queued and sent when the files are free"
    if isinstance(error, LaunchWaits):
        return "the process: the launch is delayed after failed launches and tried again"
    if isinstance(error, BudgetExhausted):
        return "the Governor: the Task is stopped for a ruling in the pass that sees it, and its seat is freed"
    if kind(error):
        return ("the process: a named wait (%s); a seat held under it is freed after %d minutes with nothing moving, and "
                "the Task is seated again when the same admission admits" % (kind(error), GRACE // 60))
    return ("the Governor, if the process named this dispatch as the lead's step (same-pass stop); otherwise the lead "
            "reads the refusal and its seat yields when it leaves the step undone")


def said(error):
    return None if error is None else (" ".join(str(error).split())[:300] or fault(error))


def standing(state, issue, now, seated):
    """Where the issue stands for a seat: (word, detail)."""
    from .director import slot_queue
    from .dispatch_wait import record_of, seated_lead, unseated
    from .owner_park import parked as entry_parked
    from .owner_stop import parked as task_parked
    from .seat_yield import no_team_reason, resting
    record = record_of(state, issue)
    task = state.get("tasks", {}).get(str(issue))
    own = record.get("ownerDecision") or {}
    if (task_parked(task) if task else entry_parked(record)) or (task or {}).get("stage") == "owner-decision":
        if own.get("waitsOn") and own.get("answering"):
            # The owner has answered: nothing waits on them, the process applies the answer.
            return "parked", "its %s is answered and is being applied by the process" % (
                " and ".join("Question #%d" % n for n in own["waitsOn"]))
        who = ("the Governor" if own.get("governor") else "the process" if own.get("process") else
               "the Tasks that block it" if own.get("waitsOnTasks") or own.get("waitsOnFiling") else
               "the answer to its Question" if own.get("waitsOn") else "the owner")
        text=" ".join(str(own.get("reason") or own.get("stopped") or own.get("question") or "").split())[:240]
        for number in own.get("waitsOnTasks") or []:
            # Each blocker names the step that owns its wait: the review, correction or Question that holds it back.
            step=" ".join(str(((state.get("slotLent") or {}).get(str(number)) or {}).get("reason") or "").split())[:160]
            if step:
                text+=f" [#{number} waits on {step}]"
        return "parked", "waits for %s%s: %s" % (who, " (process defect)" if own.get("defect") else "", text)
    if seated_lead(state, issue):
        return "seated", "lead %s" % seated_lead(state, issue)["id"][:12]
    if unseated(state, issue):
        return "held", " ".join(str(record["dispatchWait"].get("reason")).split())[:240]
    queue = slot_queue(state, now)
    if issue in queue:
        from .seat_chain import count, said
        chain = count(state, issue)
        from .head_refusal import reason
        refused = reason(state, issue, now)
        return "queued", "position %d of %d in the slot queue%s%s" % (queue.index(issue) + 1, len(queue), ": " + said(chain) if chain else "",
                                                                  "; its lead is refused (%s) and the Task behind it takes the free seat" % refused if refused else "")
    from .seat_chain import claim_wait, count, said
    waits = claim_wait(state, issue, queue) if task and task.get("stage") in ("development", "recover-development") else None
    if waits:
        from .seat_chain import claim_edges
        chain = count(state, issue)
        how = "claimed the same files first" if waits[0] in claim_edges(state).get(int(issue), ()) else "blocks it"
        return "claimant-wait", "waits for Task #%d, which %s%s" % (waits[0], how, "; " + said(chain) if chain else "")
    owned = task and task.get("stage") == "verify-task-completion" and no_team_reason(state, issue, now)
    if owned:
        return "process", owned
    if resting(state, issue, now):
        return "resting", "yielded its seat; the queue and selection go first"
    return "unseated", "no lead and not in the slot queue: selection or the repair queue seats it"


def lead_admission(desk, state, issue):
    """The refusal a new lead for this issue would meet now, or None."""
    from .issue_team import admit_team
    try:
        admit_team(desk, copy.deepcopy(state), issue, state["epoch"])
    except Refused as error:
        return error
    except Exception as error:  # a gate that cannot be read here is reported, never raised
        return error
    return None


def one(desk, state, issue, now):
    """What this issue faces next."""
    from .director_channel import bound_stage, dispatch_error
    from .dispatch_wait import OPEN, record_of, seated_lead
    from .issue_team import owed_step, team_status
    from .seat_yield import process_wait
    task = state.get("tasks", {}).get(str(issue))
    record = record_of(state, issue)
    place, detail = standing(state, issue, now, None)
    row = dict(issue=issue, kind="Task" if task else "PR #%s" % record.get("pr"), place=place, detail=detail,
               stage=(task or {}).get("stage") or record.get("next"), gates=[])
    out = [turn for turn in state["actions"].values() if turn.get("issue") == issue and turn.get("status") in OPEN
           and turn.get("stage") != "issue-team" and turn.get("epoch") == state.get("epoch")]
    row["turnsOut"] = ["%s %s" % (turn["stage"], turn["status"]) for turn in out]
    if place == "parked":
        row["owner"] = detail
        return row
    lead = seated_lead(state, issue)
    if lead:
        try:
            step = owed_step(desk, state, lead)
        except (KeyError, TypeError, ValueError) as error:
            step = None
            row["gates"].append(dict(gate="owed step", refused="could not be read: " + fault(error), owner="nobody yet"))
        row["step"] = step
        if step:
            row["owner"] = "the lead: " + " ".join(step.split())[:240]
        elif out:
            row["owner"] = "a worker or the process: " + ", ".join(row["turnsOut"])
        else:
            wait = process_wait(desk, state, lead)
            row["owner"] = ("the process: %s (seat bound %d minutes)" % (" ".join(str(wait["step"]).split())[:240], wait["bound"] // 60)
                            if wait else "the process: a wait with its own bound")
    else:
        error = lead_admission(desk, state, issue)
        row["gates"].append(dict(gate="lead admission", refused=said(error), owner=owner_of(error)))
    if task and not task.get("active"):
        stage = bound_stage(state, issue, task)
        try:
            error = dispatch_error(desk, state, issue, stage, strict=True)
        except Exception as unread:
            error = unread
        row["gates"].append(dict(gate="dispatch " + stage, refused=said(error), owner=owner_of(error)))
    elif not task:
        try:
            status = team_status(desk, state, issue)
            row["gates"].append(dict(gate="dispatch " + str(status.get("stage")), refused=None, skipped=True,
                                     owner="not run: an existing pull request's dispatch is delegated at the host; its "
                                           "lead would be told role %s%s" % (status.get("role"), ", next action %s" % status["nextAction"].get("next")
                                                                           if status.get("nextAction") else "")))
        except (KeyError, TypeError, ValueError) as error:
            row["gates"].append(dict(gate="dispatch", refused="status could not be read: " + fault(error), owner="nobody yet"))
    if "owner" not in row:
        refused = [gate for gate in row["gates"] if gate.get("refused")]
        row["owner"] = refused[0]["owner"] if refused else "selection or the slot queue: nothing refuses a lead for it now"
    return row


def foresee(cfg, state, *, capacity=None, iteration=None, now=None):
    """One row per Task and pull request that is not finished, with the gates it faces next."""
    now = int(time.time() if now is None else now)
    desk = channel(cfg, state, capacity=capacity, iteration=iteration, clock=lambda: now)
    rows = []
    for key in sorted({*state.get("tasks", {}), *state.get("migrationInventory", {})}, key=int):
        task = state.get("tasks", {}).get(key)
        entry = state.get("migrationInventory", {}).get(key) or {}
        if key in state.get("landedTasks", {}) or (task or {}).get("stage") in FINISHED:
            continue
        if not task and entry.get("next") != "resume-existing-pr":
            continue
        quiet = io.StringIO()
        with contextlib.redirect_stderr(quiet):
            try:
                rows.append(one(desk, state, int(key), now))
            except Exception as error:  # one unreadable Task never hides the rest
                rows.append(dict(issue=int(key), kind="Task" if task else "PR #%s" % entry.get("pr"), place="unread", gates=[],
                                 stage=(task or entry).get("stage"), detail="", owner="nobody yet: %s %s" % (fault(error), error)))
    return rows


def line(row):
    """The lines for one issue."""
    text = ["#%d %s at %s: %s%s" % (row["issue"], row["kind"], row.get("stage"), row["place"],
                                     " (" + row["detail"] + ")" if row.get("detail") else "")]
    if row.get("turnsOut"):
        text.append("    out: " + ", ".join(row["turnsOut"]))
    for gate in row["gates"]:
        verdict = "skipped" if gate.get("skipped") else "REFUSES: " + gate["refused"] if gate.get("refused") else "admits"
        text.append("    %s: %s%s" % (gate["gate"], verdict, " -> " + gate["owner"] if gate.get("owner") else ""))
    text.append("    next move: " + str(row.get("owner")))
    return text


def report(cfg, store, capacity=None, *, iteration=None, now=None):
    """The foresight as data and lines, for the broker's read-only `foresee` command."""
    from .config import project_binding
    _, state = store.read()
    binding = project_binding(cfg["worktree"])
    if not state or binding["slug"] != state.get("project"):
        raise Refused("the foresight belongs to another registered checkout")
    if iteration is None:
        from .iteration import check_iteration
        iteration = lambda issue: check_iteration(binding, issue)
    rows = foresee(cfg, state, capacity=capacity, iteration=iteration, now=now)
    lines = [text for row in rows for text in line(row)]
    lines += ["Gates not run because they are not read-only:", *("    " + name for name in SKIPPED)]
    return dict(project=binding["slug"], epoch=state.get("epoch"), rows=rows, lines=lines, skipped=list(SKIPPED),
                refused=[row["issue"] for row in rows if any(gate.get("refused") for gate in row["gates"])])


TOLD = set()     # what was said already, so a Task that stays dirty is said once


def said_once(text):
    if text not in TOLD:
        TOLD.add(text)
        print(text, file=sys.stderr, flush=True)


def numeric(value):
    return value is None or (type(value) in (int, float))


def dirty_reason(record):
    """Why this record cannot be read as a Task, or None: a value of the wrong type that the view would fail on."""
    if not isinstance(record, dict):
        return "its record is not a record"
    own, wait = record.get("ownerDecision"), record.get("dispatchWait")
    if own is not None and not isinstance(own, dict):
        return "its ownerDecision is not a record"
    if wait is not None and not isinstance(wait, dict):
        return "its dispatchWait is not a record"
    for name in ("publication", "completionCheck", "gateDecision"):
        if record.get(name) is not None and not isinstance(record[name], dict):
            return "its %s is not a record" % name
    for name in ("slotWait", "slotYielded"):
        if not numeric(record.get(name)):
            return "its %s is not a time" % name
    if not numeric((own or {}).get("at")) or not numeric((wait or {}).get("since")):
        return "a time of its stop or hold is not a time"
    for name in ("waitsOnTasks", "waitsOn"):
        found = (own or {}).get(name)
        if found is not None and not (isinstance(found, list) and all(type(n) is int for n in found)):
            return "its %s is not a list of numbers" % name
    rows = record.get("seatYields")
    if rows is not None and not (isinstance(rows, list) and all(isinstance(row, dict) for row in rows)):
        return "its seatYields are not records"
    return None


def clean(state):
    """(a copy of the state the view can read, {issue: why a Task was left out}). One Task's dirty value, or a table that
    is not a table, never stops the others from being read."""
    out, dirty = dict(state), {}
    for name in ("tasks", "migrationInventory", "landedTasks", "issueTeams", "fileWaits", "actions", "productQuestions", "questions"):
        if not isinstance(out.get(name), dict):
            out[name] = {}
    for name in ("tasks", "migrationInventory"):
        kept = {}
        for key, record in out[name].items():
            why = dirty_reason(record)
            if why:
                dirty[str(key)] = why
            else:
                kept[key] = record
        out[name] = kept
    out["fileWaits"] = {key: row for key, row in out["fileWaits"].items() if isinstance(row, dict)}
    out["actions"] = {key: row for key, row in out["actions"].items() if isinstance(row, dict) and "id" in row}
    return out, dirty


def seats_taken(state):
    """How many seats are taken: seated, reserved and replacing leads all count."""
    from .director import occupied_issues
    taken = {issue for issue in occupied_issues(state, ()) if type(issue) is int}
    for action in state.get("actions", {}).values():
        if (action.get("stage") == "issue-team" and action.get("status") in ("reserved", "launched", "acknowledged")
                and action.get("epoch") == state.get("epoch") and type(action.get("issue")) is int):
            taken.add(action["issue"])
    return len(taken)


def _registered(state):
    from .director import occupied_issues
    return {issue for issue in occupied_issues(state, ()) if type(issue) is int}


def queue_reason(state, record, detail, cap, issue=None, now=None):
    """Why a queued Task waits, in words: behind current-iteration work, or for a free seat."""
    from .director import NO_ITERATION, WORKING
    start = str(record.get("iterationStart") or NO_ITERATION)
    working = WORKING.get(state.get("project")) or (state.get("boardOrder") or {}).get("working")
    if working is not None and start > str(working) and start != NO_ITERATION:
        return "waits behind current-iteration work (its iteration starts %s)" % start
    if type(cap) is int and cap >= 1:
        taken = seats_taken(state)
        if taken >= cap:
            from .director import slot_queue
            from .seat_chain import count, said
            chain = count(state, issue) if issue is not None else 0
            queue = slot_queue(state, now) if chain else []
            where = ", position %d: %s" % (queue.index(int(issue)) + 1, said(chain)) if chain and int(issue) in queue else ""
            return "waits for a free seat (%d of %d taken)%s" % (taken, cap, where)
    return detail


def waiting(state, now, cap=None):
    """One row per Task the process has under work: where it stands for a seat, who it waits on and since when. Only
    the journal is read, so this is cheap and writes nothing; it is what the Director's control panel shows for a Task
    that has no terminal. `who` is one of: lead, owner, process, Task #N, Question #N. A Task whose record cannot be read
    is said once and left out; the others are served."""
    state, dirty = clean(state)
    for key, why in sorted(dirty.items()):
        said_once("Wait view: Task #%s is left out: %s" % (key, why))
    rows = []
    for key in sorted({*state.get("tasks", {}), *state.get("migrationInventory", {})}, key=lambda name: (not str(name).isdigit(), int(name) if str(name).isdigit() else 0)):
        try:
            row = waiting_row(state, key, now, cap)
        except Exception as error:
            said_once("Wait view: Task #%s is left out: %s" % (key, " ".join(("%s %s" % (fault(error), error)).split())[:200]))
            continue
        if row:
            rows.append(row)
    try:
        from .requirement_acceptance import rows as acceptance_rows
        rows.extend({k: v for k, v in row.items() if k != "status"} for row in acceptance_rows(state))
    except Exception as error:
        said_once("Wait view: the Requirement acceptance rows are left out: %s" % " ".join(str(error).split())[:200])
    return rows


def waiting_row(state, key, now, cap):
    from .places import PROCESS_STAGES
    task = state.get("tasks", {}).get(key)
    entry = state.get("migrationInventory", {}).get(key) or {}
    if key in state.get("landedTasks", {}) or (task or {}).get("stage") in FINISHED:
        return None
    if not task and entry.get("next") != "resume-existing-pr":
        return None
    from .seat_yield import awaits_train
    if not task and awaits_train(state, int(key)):
        # Delivered and reviewed on its current head: it waits for the train (places.ready_place says so) and no seat,
        # lead or queue is owed to it, so it is no wait row and no fault.
        return None
    record = task or entry
    place, detail = standing(state, int(key), now, None)
    own = record.get("ownerDecision") or {}
    wait = record.get("dispatchWait") or {}
    stage = record.get("stage") or record.get("next")
    if place == "parked":
        numbers = lambda name: ", ".join("#%d" % n for n in own.get(name) or [])
        who = ("process" if own.get("governor") or own.get("process") or own.get("waitsOnFiling")
               or own.get("waitsOn") and own.get("answering") else
               "Task " + numbers("waitsOnTasks") if own.get("waitsOnTasks") else
               "Question " + numbers("waitsOn") if own.get("waitsOn") else "owner")
        since = own.get("at")
    elif place == "seated":
        who, since = "lead", None
    else:
        who, since = "process", wait.get("since") or record.get("slotWait")
        if place == "queued":
            detail = queue_reason(state, record, detail, cap, int(key), now)
        if place == "unseated" and stage in PROCESS_STAGES:
            detail = "the process takes its %s step itself" % stage
        elif place == "unseated" and task and not task.get("active") and task.get("slotEpoch") == state.get("epoch") and not task.get("slotWait") and int(key) in _registered(state):
            # The seat is its own: it is registered for it and the lead is launched on it by the next pass.
            detail = "holds the seat registered for it; its lead is launched on it by the next pass"
        elif place == "unseated" and task and not task.get("active") and type(cap) is int and cap >= 1 and seats_taken(state) >= cap:
            # Every seat is taken: selection seats it when one is free, and a Requirement review or hold that is out passes it over.
            detail = ("waits for a free seat (%d of %d taken): selection seats it when one is free, and passes it over while its "
                      "Requirement's review or correction is out" % (seats_taken(state), cap))
    if place == "claimant-wait":
        who = "Task #" + detail.split("#")[1].split(",")[0]
    if task and place not in ("parked", "claimant-wait") and stage == "development" and not task.get("active"):
        from .admission import overlap_holder
        holder = overlap_holder(state, int(key))
        if holder:
            # Another Task's work writes the same files: an ordinary wait on that Task, never a fault.
            who, detail = "Task #%d" % holder, "waits for Task #%d, whose work writes the same files" % holder
    return dict(issue=int(key), stage=stage, place=place, who=who, reason=detail, since=since)


def apart(state, rows, now=None):
    """(the rows of the view, the classes). The view holds the seated Tasks, then the queue in the order seats are given, each
    entry with its position, whether it is ready and what it waits for. A Task an undelivered Task blocks, a Task that waits for
    the owner's answer and a Task that waits for a process fix are in no queue: each class is reported apart."""
    from .queue_first import classify
    classes = classify(state, rows, now)
    return [*classes["seated"], *classes["queue"]], classes


def under_work(store, *, now=None, cfg=None):
    """The broker's read-only `under-work` command: the waiting of every Task under work, from the journal alone."""
    _, state = store.read()
    if not state:
        raise Refused("the journal holds no state")
    now = int(time.time() if now is None else now)
    cap = None
    try:
        from .wait_faults import session_cap
        cap = session_cap(cfg) if cfg else None
    except Exception:
        pass
    every = waiting(state, now, cap)
    rows, classes = apart(state, every, now)
    reading = dict(project=state.get("project"), epoch=state.get("epoch"), rows=rows, blocked=classes["blocked"],
                   ownerWait=classes["owner"], processFix=classes["fix"])
    if type(cap) is int and cap >= 1:
        from .queue_first import guard
        count, limit = guard(state, classes["queue"], cap)
        reading["queueGuard"] = dict(entries=count, limit=limit)
    try:
        # Additive and read-only: the waits past their bound, for the control panel (wait_faults).
        from .wait_faults import faults
        reading["waitFaults"] = [{k: v for k, v in fault.items() if k not in ("text", "cleared")} for fault in faults(state, every, now, cap)]
        from .requirement_acceptance import faults as acceptance_faults
        reading["waitFaults"] += acceptance_faults(state, now)
    except Exception:
        reading["waitFaults"] = []
    return reading
