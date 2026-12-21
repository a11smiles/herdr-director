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
    from .seat_yield import resting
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
        return "queued", "position %d of %d in the slot queue" % (queue.index(issue) + 1, len(queue))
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


def waiting(state, now):
    """One row per Task the process has under work: where it stands for a seat, who it waits on and since when. Only
    the journal is read, so this is cheap and writes nothing; it is what the Director's control panel shows for a Task
    that has no terminal. `who` is one of: lead, owner, process, Task #N, Question #N."""
    from .places import PROCESS_STAGES
    rows = []
    for key in sorted({*state.get("tasks", {}), *state.get("migrationInventory", {})}, key=int):
        task = state.get("tasks", {}).get(key)
        entry = state.get("migrationInventory", {}).get(key) or {}
        if key in state.get("landedTasks", {}) or (task or {}).get("stage") in FINISHED:
            continue
        if not task and entry.get("next") != "resume-existing-pr":
            continue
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
            who, since = "process", wait.get("since") or (task or {}).get("slotWait")
            if place == "unseated" and stage in PROCESS_STAGES:
                detail = "the process takes its %s step itself" % stage
        if task and place != "parked" and stage == "development" and not task.get("active"):
            from .admission import overlap_holder
            holder = overlap_holder(state, int(key))
            if holder:
                # Another Task's work writes the same files: an ordinary wait on that Task, never a fault.
                who, detail = "Task #%d" % holder, "waits for Task #%d, whose work writes the same files" % holder
        rows.append(dict(issue=int(key), stage=stage, place=place, who=who, reason=detail, since=since))
    return rows


def under_work(store, *, now=None, cfg=None):
    """The broker's read-only `under-work` command: the waiting of every Task under work, from the journal alone."""
    _, state = store.read()
    if not state:
        raise Refused("the journal holds no state")
    now = int(time.time() if now is None else now)
    rows = waiting(state, now)
    reading = dict(project=state.get("project"), epoch=state.get("epoch"), rows=rows)
    try:
        # Additive and read-only: the waits past their bound, for the control panel (wait_faults).
        from .wait_faults import faults, session_cap
        cap = None
        try:
            cap = session_cap(cfg) if cfg else None
        except Exception:
            pass
        reading["waitFaults"] = [{k: v for k, v in fault.items() if k not in ("text", "cleared")} for fault in faults(state, rows, now, cap)]
    except Exception:
        reading["waitFaults"] = []
    return reading
