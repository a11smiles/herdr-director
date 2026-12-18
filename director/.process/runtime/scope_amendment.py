"""The lead's decision on a developer handoff the process refused for files outside the approved plan.

The lead either admits the files, which records a plan scope decision and returns the Task to its plan for the
successor, or has the developer revert them. Only the Task's lead may decide, only while that refusal is its
registered step, only for files the refusal names, and a bounded number of times for each Task.
"""
import hashlib
import json
import os
import stat
import subprocess
import sys
import time

from .dispatch import Refused

MARK = "developer changes exceed the approved plan scope: "
LIMIT = 2
REVERTS = 2
SIZE = 16384


def refused_handoff(state, issue):
    """The open worker turn of this Task whose handoff the process keeps refusing for plan scope, or None."""
    return next((row for row in state.get("actions", {}).values()
                 if row.get("issue") == issue and row.get("epoch") == state.get("epoch") and row.get("status") != "settled"
                 and (row.get("scopeRefusal") or MARK in (row.get("receiptRefusal") or {}).get("reason", ""))), None)


def refused_files(action):
    if action.get("scopeRefusal"):
        return list(action["scopeRefusal"]["files"])
    reason = action["receiptRefusal"]["reason"]
    return [name.strip() for name in reason[reason.index(MARK) + len(MARK):].split(", ") if name.strip()]


def read_decision(area, digest):
    """The decision file the lead's command wrote beside its request: {"add": [paths], "reason": text} or
    {"revert": true, "reason": text}."""
    fd = os.open(area / "outbox" / ("scope-" + digest), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("scope decision must be a regular file")
        raw = stream.read(SIZE + 1)
    if len(raw) > SIZE or hashlib.sha256(raw).hexdigest() != digest:
        raise Refused("scope decision differs from its request")
    return checked(json.loads(raw))


def checked(decision):
    reason = decision.get("reason") if isinstance(decision, dict) else None
    if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 4000:
        raise Refused("a scope decision needs its reason, at most 4000 characters")
    if decision.get("revert") is True and set(decision) == {"revert", "reason"}:
        return decision
    added = decision.get("add")
    if (set(decision) != {"add", "reason"} or not isinstance(added, list) or not added
            or not all(isinstance(name, str) and name for name in added) or len(set(added)) != len(added)):
        raise Refused("a scope decision names the files to add with --add, or --revert, and its reason")
    return decision


def successor_request(state, cfg, issue, handoff, decision, lead, text, *, clock=time.time):
    """The plan scope decision this amendment records: the approved plan's criteria unchanged, its files and the
    named ones, and the lead's reason."""
    from .plans import extract_scope
    task = state["tasks"][str(issue)]
    outside = refused_files(handoff)
    extra = [name for name in decision["add"] if name not in outside]
    if extra:
        raise Refused("only files the refused handoff changed outside the plan can be added: "
                      + ", ".join(extra) + " is not among " + ", ".join(outside))
    if len(task.get("scopeAmendments", [])) >= LIMIT:
        raise Refused(f"the plan scope of Task #{issue} was already widened {LIMIT} times: have the developer revert the "
                      "files, or report the Task to the Director as a blocker")
    if task.get("approvedPlan") != handoff.get("plan") or task.get("active") != handoff["id"]:
        raise Refused("the refused handoff is not the Task's current turn on its approved plan")
    files = sorted({*extract_scope(text(task["approvedPlan"]), task["criteria"]), *decision["add"]})
    resources = task.get("resources") or {}
    return dict(operation="authorize-successor", schema=1, project=cfg["project"], issue=issue, epoch=state["epoch"],
                expires=int(clock()) + 300, approved=task["approvedPlan"], criteria=list(task["criteria"]),
                resources=dict(files=files, sql=bool(resources.get("sql")), heavy=bool(resources.get("heavy"))),
                source=f"lead {lead['id'][:12]} of Task #{issue}, on the refused handoff of {handoff['stage']} worker "
                       f"{handoff['id'][:12]}",
                reason=decision["reason"].strip())


def end_handoff(state, handoff, now):
    """End the refused turn without counting it: the plan it worked to is being replaced."""
    handoff.update(status="settled", disposition="interrupted", settledAt=now,
                   idleClosed=dict(terminal=handoff.get("terminal"), reminders=0, at=now, toolOutage=False, scopeAmended=True))
    handoff.pop("receiptRefusal", None)
    handoff.pop("scopeRefusal", None)
    task = state["tasks"][str(handoff["issue"])]
    if task.get("active") == handoff["id"]:
        task["active"] = None


def amend(channel, state, lead, decision, *, clock=time.time, close=None):
    """Record the lead's decision to widen the plan. One journal write ends the refused turn and records the scope
    decision; the Task is at `plan` for its successor afterwards."""
    from .journal import Conflict
    issue = lead["issue"]
    broker = channel.broker
    for _ in range(8):
        tip, live = channel.store.read()
        handoff = refused_handoff(live, issue)
        if not handoff or live.get("issueTeams", {}).get(str(issue)) != lead["id"]:
            raise Refused("no handoff of this Task waits on a plan scope decision")
        request = successor_request(live, channel.cfg, issue, handoff, decision, lead, broker.read_plan_text, clock=clock)
        now = int(clock())
        end_handoff(live, handoff, now)
        result, _ = broker.decide_successor(live, request)
        task = live["tasks"][str(issue)]
        task.setdefault("scopeAmendments", []).append(
            dict(decision=result["decision"], files=list(decision["add"]), handoff=handoff["id"], head=handoff.get("head"),
                 lead=lead["id"], at=now))
        try:
            channel.store.append(tip, live)
        except Conflict:
            continue
        print(f"Task #{issue} plan scope widened by its lead: {', '.join(decision['add'])} "
              f"(decision {result['decision'][:12]}); the Task is at plan for the successor", file=sys.stderr, flush=True)
        try:
            from .owner_stop import close_lead
            (close or close_lead)(channel.cfg, live, handoff)
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        return dict(next="draft-successor-plan", issue=issue, decision=result["decision"], files=request["resources"]["files"],
                    reason="The scope decision is recorded and the refused developer turn is ended without being counted. "
                           "The Task is at plan: run process-director resume and take the step it names. Draft the successor "
                           "plan with the approved plan's criteria unchanged and a Scope section that lists exactly these "
                           "files, then dispatch its plan review. Development follows on the approved successor.")
    raise Conflict("plan scope decision changed")


def revert(channel, state, lead, decision, *, send=None, clock=time.time):
    """Record the lead's decision to keep the plan: the developer is told to revert the files and settle again."""
    from .journal import Conflict
    from .worker_receipts import action_area, notify_worker
    issue = lead["issue"]
    for _ in range(8):
        tip, live = channel.store.read()
        handoff = refused_handoff(live, issue)
        if not handoff or live.get("issueTeams", {}).get(str(issue)) != lead["id"]:
            raise Refused("no handoff of this Task waits on a plan scope decision")
        asked = handoff.get("scopeReverts", 0)
        if asked >= REVERTS:
            raise Refused(f"the developer was already told {REVERTS} times to revert these files: report the Task to the "
                          "Director as a blocker")
        files = refused_files(handoff)
        if (handoff.get("receiptRefusal") or {}).get("also") == "expired request":
            # Its signed receipt has expired, so this developer can settle nothing more: the turn is ended without
            # being counted and the lead dispatches development again for the head without those files.
            end_handoff(live, handoff, int(clock()))
            try:
                channel.store.append(tip, live)
            except Conflict:
                continue
            print(f"Task #{issue} plan scope kept by its lead: the expired developer turn {handoff['id'][:12]} is ended "
                  "and development is dispatched again", file=sys.stderr, flush=True)
            return dict(next="dispatch-role", issue=issue, files=files,
                        reason="The developer's receipt had expired, so its turn is ended without being counted. Run "
                               "process-director resume and dispatch development again; tell the developer to deliver "
                               "the change without " + ", ".join(files) + ".")
        handoff["scopeReverts"] = asked + 1
        handoff.pop("receiptRefusal", None)
        handoff.pop("scopeRefusal", None)
        try:
            channel.store.append(tip, live)
        except Conflict:
            continue
        # The collector counts this refusal afresh, so the lead is told again if the same handoff comes back.
        try:
            (action_area(channel.cfg, handoff["id"]) / "refusal-reset").touch(mode=0o600)
        except OSError:
            pass
        told = False
        if handoff.get("terminal"):
            try:
                (send or notify_worker)(handoff["terminal"],
                    "Your lead decided the plan's scope stays as approved. Revert your changes to " + ", ".join(files)
                    + ", commit, and settle again. The lead's reason: " + " ".join(decision["reason"].split())[:1000])
                told = True
            except (OSError, subprocess.SubprocessError):
                pass
        print(f"Task #{issue} plan scope kept by its lead: the developer {handoff['id'][:12]} "
              + ("was told" if told else "could not be told") + f" to revert {', '.join(files)}", file=sys.stderr, flush=True)
        return dict(next="await-developer-handoff", issue=issue, files=files, told=told,
                    reason="The developer was told to revert these files and settle again. End your turn: resume is typed "
                           "into this session when the handoff is in." if told else
                           "The decision is recorded, but the developer's terminal could not be reached. Report this "
                           "to the Director as a blocker.")
    raise Conflict("plan scope decision changed")


def decide(channel, area, state, lead, packet):
    """Serve the lead's amend-plan-scope request."""
    decision = read_decision(area, packet["id"])
    if decision.get("revert"):
        return revert(channel, state, lead, decision)
    return amend(channel, state, lead, decision)
