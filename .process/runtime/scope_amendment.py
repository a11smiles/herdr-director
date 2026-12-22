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
    from .referral import is_path
    return next((row for row in state.get("actions", {}).values()
                 if row.get("issue") == issue and row.get("epoch") == state.get("epoch") and row.get("status") != "settled"
                 and (row.get("scopeRefusal") or MARK in (row.get("receiptRefusal") or {}).get("reason", ""))
                 # A refusal an earlier release recorded for a pull request's description names no file: there is
                 # no scope to decide, and the handoff settles as what it is (referral.note_body).
                 and any(is_path(name) for name in refused_files(row))), None)


def no_file_stop(task):
    """Whether a published Task is stopped for a plan scope decision about something that is no file: the
    description of its pull request, which an earlier release took for one."""
    from .referral import is_path
    own = task.get("ownerDecision") or {}
    return bool(task.get("stage") == "owner-decision" and own.get("scopeHandoff") and own.get("scope")
                and not any(is_path(name) for name in own["scope"]) and (task.get("publication") or {}).get("pr")
                and not task.get("active") and not own.get("ownerAnswer"))


def lift_no_file_stops(cfg, store, snapshot, enabled, *, write=None, out=None):
    """Return every such Task to its completion check: the published head is measured again, and a line of the
    description the check still faults goes back to its writer (gate_findings.description_returned). No ruling and
    no Alert is spent on a scope that holds no file."""
    from .owner_stop import _write
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for key, task in snapshot.get("tasks", {}).items():
        if not no_file_stop(task):
            continue
        named = list(task["ownerDecision"]["scope"])

        def lift(state, live):
            if not no_file_stop(live):
                return
            own = live.pop("ownerDecision")
            from .spend_brake import grant
            grant(state, key, int(time.time()), live)
            if live.get("correction"):
                live.setdefault("resolved", []).append(live["correction"])
            live.pop("gateCorrection", None)
            live.update(stage="verify-task-completion", correction=None,
                        bodyReferred=dict(receipt=own["scopeHandoff"].get("id"), head=live["publication"].get("head"), named=named))

        if (write or _write)(store, snapshot, enabled, key, task, lift):
            changed = True
            say(f"Task #{key} is no plan scope decision: {', '.join(named)[:300]} names the description of its pull "
                "request and no file. Its stop is lifted and the published head is measured again")
    return changed


NO_FILE = ("a plan scope lists files of the repository, and this names none: {names}. The description of a pull request "
           "is no file: the process measures it again and returns a faulted line to the architect whose handoff "
           "wrote it. Nothing is added to the plan")


def need_files(names):
    """Refuse a scope amendment none of whose names can be a path of the repository, whoever decides it."""
    from .referral import is_path
    if names and not any(is_path(name) for name in names):
        raise Refused(NO_FILE.format(names=", ".join(map(str, names))[:300]))


def void_amendment(task):
    """The Task's recorded scope amendment that names no file and has not been withdrawn, or None."""
    from .referral import is_path
    return next((row for row in task.get("scopeAmendments", [])
                 if not row.get("void") and row.get("files") and not any(is_path(name) for name in row["files"])), None)


def in_progress(cfg):
    """The status of a Task under work as this project's settings spell it, In Progress when they cannot be read."""
    try:
        from .config import project_binding
        from .tracker import status_names
        helper = status_names()
        return helper["spelled"]("In Progress", helper["names_of"](project_binding(cfg["worktree"])["project"].get("tracker")))
    except (OSError, KeyError, TypeError, ValueError):
        return "In Progress"


def start_record(cfg, state, key, task, approved, *, read=None):
    """The start record of a published Task, as far as the journal and the pull request handoff still show it, for
    an amendment recorded before a withdrawal could give the record back: the branch its handoff published, the
    revision it started from and the review that approved the plan. None when any of them cannot be read."""
    import json
    from pathlib import Path
    from .plans import read_plan
    try:
        handoff = json.loads((read or read_plan)(Path(cfg["witness"]).with_suffix(".pr-evidence"), task["publication"]["handoff"]))
        review = next(state["actions"][ident] for ident in reversed(state.get("stages", {}).get(f"{key}/plan") or [])
                      if state["actions"][ident].get("plan") == approved and state["actions"][ident].get("disposition") == "approved")
        return dict(plan=approved, receipt=review["id"], head=task["launchAdmission"]["source"]["revision"],
                    branch=handoff["branch"], status=in_progress(cfg), restored=True)
    except (OSError, KeyError, TypeError, ValueError, StopIteration, Refused):
        return None


def withdraw(state, key, task, now, *, started=None):
    """Withdraw a recorded scope amendment that names no file. While its successor is still being drafted or
    reviewed the decision is taken back whole: the draft or review turn that is out ends uncounted, the plan that
    was approved stands again with its resources, and a published Task returns to its completion check. The same
    holds for a successor that was approved and that no developer has delivered a head to: nothing was built on it,
    and the published head was reviewed against the plan before it. A stop of that successor's dispatch goes with
    it. Once a head was delivered to the successor the plan stands, and only its resources lose the names that are
    no files. Returns what was done, or None."""
    from .referral import is_path
    row = void_amendment(task)
    if not row:
        return None
    resources = dict(task.get("resources") or {})
    resources["files"] = [name for name in resources.get("files") or [] if is_path(name)]
    decision = (task.get("scopeDecisions") or {}).get(row.get("decision")) or {}
    built = (state.get("actions", {}).get(task.get("artifact")) or {}).get("plan")
    drafting = bool(task.get("scopeDecision") == row.get("decision") and decision.get("approved") and not row.get("successor")
                    and (not task.get("approvedPlan") and task.get("stage") == "plan"
                         or task.get("approvedPlan") and built == decision["approved"]))
    row["void"] = dict(at=now, reason="it names no file of the repository")
    task["resources"] = resources
    admission = task.get("launchAdmission") or {}
    if admission.get("writeFiles"):
        task["launchAdmission"] = dict(admission, writeFiles=[name for name in admission["writeFiles"] if is_path(name)])
    if not drafting:
        return "its resources lose " + ", ".join(row["files"])[:300] + "; the plan stands"
    superseded = task.get("approvedPlan")
    if superseded:
        # What was recorded for the successor goes with it: its start record, and a stop of its dispatch.
        task.pop("ownerDecision", None)
        if (task.get("started") or {}).get("plan") == superseded:
            task.pop("started")
    turn = state.get("actions", {}).get(task.get("active")) or {}
    if turn and turn.get("status") != "settled":
        # Uncounted, like a turn whose handoff the process kept refusing: the work it was given never existed.
        turn.update(status="settled", disposition="interrupted", settledAt=now,
                    idleClosed=dict(terminal=turn.get("terminal"), reminders=0, at=now, toolOutage=False, refusedHandoff=True,
                                    voidScope=row.get("decision")))
    task["scopeDecisions"].pop(row["decision"])
    earlier = [old["decision"] for old in task.get("scopeAmendments", [])
               if not old.get("void") and old.get("decision") in task["scopeDecisions"]]
    if earlier:
        task["scopeDecision"] = earlier[-1]
    else:
        task.pop("scopeDecision", None)
    task.update(approvedPlan=decision["approved"], candidatePlan=decision["approved"], criteria=list(decision["criteria"]),
                active=None)
    for name, value in dict(dict(started=started) if started else {}, **(row.get("kept") or {})).items():
        task.setdefault(name, value)
    published = (task.get("publication") or {}).get("pr")
    gate = task.pop("gateCorrection", None) if published else None
    if gate and gate.get("digest") and gate["digest"] not in task.setdefault("resolved", []):
        task["resolved"].append(gate["digest"])
    task.update(stage="verify-task-completion" if published else "development", correction=None)
    return ("the plan " + decision["approved"][:12] + " stands as approved"
            + (", the " + str(turn.get("stage")) + " turn " + turn["id"][:12] + " ends uncounted" if turn else "")
            + (", and the published head is measured again" if published else ", and the Task is at development"))


def unbound_gate(state, task):
    """'rebind', 'answer' or 'close' for an idle Task at development whose delivery gate correction is not bound to the
    head the Task stands on, else None. A scope decision cleared the correction and left the finding: on the head it was
    found on it is owed again. On a head the Task has since replaced the finding measures nothing that exists: it is
    answered when the turn that delivered the new head was given it (workflow.answered_gate), and closed when no head
    answers it, so the gate is measured again on the published head."""
    gate = task.get("gateCorrection") or {}
    if task.get("stage") != "development" or task.get("active") or not gate.get("digest"):
        return None
    head = (state.get("actions", {}).get(task.get("artifact")) or {}).get("head")
    if gate.get("head") == head:
        return "rebind" if task.get("correction") is None else None
    from .workflow import answered_gate
    return "answer" if answered_gate(state, task) else "close"


def close_gate(task):
    """Close the delivery gate correction no head answers: it is resolved, and a published Task returns to its completion
    check, which measures the head that is published now."""
    gate = task.pop("gateCorrection")
    if task.get("correction") == gate["digest"]:
        task["correction"] = None
    if gate["digest"] not in task.setdefault("resolved", []):
        task["resolved"].append(gate["digest"])
    if (task.get("publication") or {}).get("pr") and not task.get("correction"):
        task["stage"] = "verify-task-completion"


def settle_gates(cfg, store, snapshot, enabled, *, write=None, out=None):
    """Bind every such gate correction to its Task again, answer it by the head that delivered it, or close it and return
    a published Task to its completion check, which measures the head that is published now. Otherwise the development
    dispatch the process names is refused as belonging to another head, and no turn of anybody gets past that."""
    from .owner_stop import _write
    from .workflow import settle_answered_gate
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for key, task in snapshot.get("tasks", {}).items():
        what = unbound_gate(snapshot, task)
        if not what or key in snapshot.get("landedTasks", {}):
            continue
        found = dict(task["gateCorrection"])

        def change(state, live, what=what):
            if unbound_gate(state, live) != what:
                return
            if what == "rebind":
                live["correction"] = live["gateCorrection"]["digest"]
                return
            if what == "answer":
                settle_answered_gate(state, live)
                return
            close_gate(live)

        if (write or _write)(store, snapshot, enabled, key, task, change):
            changed = True
            say(f"Task #{key} delivery gate correction {found['digest'][:12]} "
                + ("is its correction again: the plan was succeeded and the finding on this head is still owed" if what == "rebind"
                   else "is answered by the head development delivered for it: the Task stands at its review and the gate is "
                        f"measured again on that head (the finding was found on {str(found.get('head'))[:12]})" if what == "answer"
                   else f"is closed: it was found on {str(found.get('head'))[:12]}, which the Task has replaced, and no head "
                        "answers it; the published head is measured again"))
    return changed


def release_repairs(cfg, store, snapshot, enabled, *, write=None, clock=time.time, out=None):
    """What this release takes back of what an earlier one recorded: a stop for a scope that names no file, a scope
    amendment that names none, a gate correction bound to no head of the Task. None of it is a decision of anybody,
    so it runs before a held Task is examined again and before the Governor is asked about its stop: a stop whose
    cause the release removes is never ruled on."""
    from .operational import park_stopped
    changed = park_stopped(cfg, store, snapshot, enabled, write=write, clock=clock, out=out)
    changed = lift_no_file_stops(cfg, store, snapshot if not changed else store.read()[1], enabled, write=write, out=out) or changed
    changed = withdraw_void(cfg, store, snapshot if not changed else store.read()[1], enabled, write=write, clock=clock, out=out) or changed
    changed = settle_gates(cfg, store, snapshot if not changed else store.read()[1], enabled, write=write, out=out) or changed
    from .risk_correction import sweep as route_risk_corrections
    changed = route_risk_corrections(cfg, store, snapshot if not changed else store.read()[1], enabled, write=write, clock=clock, out=out) or changed
    if cfg.get("checkoutRoot") and cfg.get("project"):
        from .choice_ruling import backfill_requests
        changed = backfill_requests(cfg, store, snapshot if not changed else store.read()[1], enabled) or changed
    changed = reroute_referred(store, snapshot if not changed else store.read()[1], enabled, write=write, out=out) or changed
    from .text_correction import sweep as correct_texts
    return correct_texts(cfg, store, snapshot if not changed else store.read()[1], enabled, write=write, clock=clock) or changed


def referred_target(state, key, task):
    """The stage a Task whose completion worker referred the delivered head goes to instead of completion, for a Task parked
    to resume at completion or registered there with no turn out, else None. A Task registered at completion is moved only
    to a review that never judged its head: the process measures a published pull request again only from a resume."""
    from .workflow import referred_route
    if task.get("active") or key in state.get("landedTasks", {}):
        return None
    if task.get("stage") == "owner-decision" and (task.get("ownerDecision") or {}).get("resume") == "completion":
        return referred_route(state, int(key), task)
    if task.get("stage") == "completion":
        route = referred_route(state, int(key), task)
        return route if route in ("conformance", "qa") else None
    return None


def reroute_referred(store, snapshot, enabled, *, write=None, out=None):
    """Take a Task off a completion stage its worker referred without a change and no review of its head allows: a Task
    parked for that referral is resumed at the stage that can move it (workflow.referred_route) with one turn more in each
    used-up stage, a Task registered at completion is registered there. The Governor is not asked: the loop is the
    process's routing, not the work."""
    from .owner_stop import _write, resume
    from .workflow import route_referred
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for key, task in snapshot.get("tasks", {}).items():
        target = referred_target(snapshot, key, task)
        if not target:
            continue

        def change(state, live, key=key):
            if live.get("stage") == "owner-decision":
                resume(state, int(key), live, grant=1)
            else:
                route_referred(state, int(key), live)

        if (write or _write)(store, snapshot, enabled, key, task, change):
            changed = True
            say(f"Task #{key} is not sent back to completion: its worker referred the delivered head without a change and "
                f"no turn of anyone can deliver it there; the Task goes to {target}")
    return changed


def withdraw_void(cfg, store, snapshot, enabled, *, write=None, clock=time.time, out=None):
    """Withdraw every recorded scope amendment that names no file (an earlier release let a lead add the description
    of a pull request to a plan). One journal write for each Task."""
    from .owner_stop import _write
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for key, task in snapshot.get("tasks", {}).items():
        row = void_amendment(task)
        if not row or key in snapshot.get("landedTasks", {}):
            continue
        done, now = [], int(clock())
        decision = (task.get("scopeDecisions") or {}).get(row.get("decision")) or {}
        started = None if ((row.get("kept") or {}).get("started") or not decision.get("approved")
                           or (task.get("started") or {}).get("plan") == decision["approved"]) \
            else start_record(cfg, snapshot, key, task, decision["approved"])

        def change(state, live, done=done, now=now, key=key, started=started):
            done[:] = [withdraw(state, key, live, now, started=started)]

        if (write or _write)(store, snapshot, enabled, key, task, change) and done and done[0]:
            changed = True
            say(f"Task #{key} scope decision {str(row.get('decision'))[:12]} withdrawn: {', '.join(row['files'])[:300]} "
                f"names no file of the repository; {done[0]}")
    return changed


def carried(state, issue):
    """The files this Task's approved development turns changed beyond the plan they worked to. A correction the
    process dispatched for a failed delivery gate may reach such files, and conformance ruled on them: they are on
    the branch, so every later plan of the Task carries them in its scope and an approved successor can start."""
    return sorted({name for row in state.get("actions", {}).values()
                   if row.get("issue") == issue and row.get("stage") == "development" and row.get("status") == "settled"
                   and row.get("disposition") == "approved" for name in row.get("outOfPlan") or []})


def refused_files(action):
    if action.get("scopeRefusal"):
        return list(action["scopeRefusal"]["files"])
    reason = action["receiptRefusal"]["reason"]
    return [name.strip() for name in reason[reason.index(MARK) + len(MARK):].split(", ") if name.strip()]


def asked_files(cfg, state, action, *, read=None):
    """The files this refused handoff needs beyond its plan, from the developer's own referral where it wrote one:
    the refusal's wording is cut to a length and can end inside a path."""
    from .referral import classify, written
    task = state.get("tasks", {}).get(str(action.get("issue"))) or {}
    said = (read or written)(cfg, action["id"]) if cfg else None
    found = classify(said, (task.get("resources") or {}).get("files") or []) if said is not None else None
    if found and found["class"] == "scope" and found["files"]:
        return list(found["files"])
    return refused_files(action)


WORK_SIZE = 1024 * 1024
WORK_COMMITS = 50


def start_of(task, handoff):
    """The commit this turn started on: the head it was given, else the revision the Task was started from."""
    return handoff.get("inputHead") or ((task.get("launchAdmission") or {}).get("source") or {}).get("revision")


def keep_work(cfg, state, handoff, *, run=subprocess.run):
    """Keep the commits a refused turn made on top of its start, as a patch in the Task's evidence archive: the turn
    is ended for a plan scope decision and what it had already corrected is not lost with it. Returns
    dict(turn, base, head, patch, commits), or None when the turn committed nothing or its checkout cannot be read.
    The worker's repository is only fetched from, into a private one: no command runs inside it."""
    import tempfile
    from pathlib import Path
    from .plans import save_bytes
    from .worker_receipts import action_area
    task = state.get("tasks", {}).get(str(handoff.get("issue"))) or {}
    base = start_of(task, handoff)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    try:
        checkout = action_area(cfg, handoff["id"]) / "checkout"
        if not base or not (checkout / ".git").exists():
            return None
        with tempfile.TemporaryDirectory() as private:
            def git(*args, text=True):
                done = run(["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=always",
                            "-C", private, *args], env=env, capture_output=True, text=text, timeout=120)
                if done.returncode:
                    raise ValueError(args[0])
                return done.stdout
            git("init", "--template=", "--bare", "--object-format=" + ("sha1" if len(base) == 40 else "sha256"), ".")
            git("fetch", "--no-tags", "--update-shallow", checkout.resolve(strict=True).as_uri(), "HEAD")
            head = git("rev-parse", "FETCH_HEAD").strip()
            if head == base:
                return None
            git("merge-base", "--is-ancestor", base, head)
            commits = [line for line in git("log", "--reverse", "--format=%h %s", f"{base}..{head}").splitlines() if line]
            patch = git("format-patch", "--stdout", "--no-ext-diff", "--no-textconv", "--binary", f"{base}..{head}", text=False)
        if not commits or len(commits) > WORK_COMMITS or len(patch) > WORK_SIZE:
            return None
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"), patch)
        return dict(turn=handoff["id"], base=base, head=head, patch=digest, commits=[line[:200] for line in commits])
    except (OSError, KeyError, TypeError, ValueError, Refused, subprocess.SubprocessError):
        return None


def unkept(state, key, task):
    """The Task's last development turn when it ended without delivering a head (it referred its correction, or was
    ended for a plan scope decision) and nobody has looked at what it committed, or None. Its tree is removed half
    an hour after it ended (temp_cleanup), so it is looked at in the pass after it ends."""
    history = state.get("stages", {}).get(f"{key}/development") or []
    last = state.get("actions", {}).get(history[-1]) if history else None
    closed = (last or {}).get("idleClosed")
    if (not last or last.get("status") != "settled" or last.get("head") or last.get("workChecked") or last.get("repairPr")
            or (task.get("carriedWork") or {}).get("turn") == last["id"] or key in state.get("landedTasks", {})):
        return None
    ended = (last.get("disposition") == "referred-to-owner" or last.get("scopeReverts") or last.get("scopeKept")
             or (isinstance(closed, dict) and closed.get("scopeAmended")))
    return last if ended else None


def keep_ended(cfg, store, snapshot, enabled, *, write=None, out=None):
    """Keep what every such turn committed, for the developer that follows it: a turn that ended before the process
    kept work at its end, or by a route that ends it elsewhere, loses nothing while its tree is still there."""
    from .owner_stop import _write
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for key, task in snapshot.get("tasks", {}).items():
        turn = unkept(snapshot, key, task)
        if not turn:
            continue
        work = keep_work(cfg, snapshot, turn)

        def record(state, live, turn=turn, work=work, key=key):
            row = unkept(state, key, live)
            if not row or row["id"] != turn["id"]:
                return
            row["workChecked"] = True
            if work:
                live["carriedWork"] = work

        if (write or _write)(store, snapshot, enabled, key, task, record):
            changed = True
            if work:
                say(f"Task #{key}: the development turn {turn['id'][:12]} ended without delivering a head and had committed "
                    f"{len(work['commits'])} commit(s) on {work['base'][:12]} ({'; '.join(work['commits'])[:300]}); they are "
                    "kept and given to the next developer that starts on that commit")
    return keep_repairs(cfg, store, snapshot, enabled, out=out) or changed


def repair_unkept(state):
    """The repair turns of existing pull requests that ended without delivering a head and that nobody has looked
    at for commits. Such a pull request may have no Task record, so what its turn committed is kept on the turn."""
    return [row for row in state.get("actions", {}).values()
            if row.get("stage") == "development" and row.get("repairPr") and row.get("status") == "settled"
            and row.get("epoch") == state.get("epoch") and not row.get("head") and not row.get("workChecked")
            and isinstance(row.get("inputHead"), str)]


def keep_repairs(cfg, store, snapshot, enabled, *, out=None):
    """Keep what every such repair turn committed on the head it was given, for the repair developer that follows
    on that head (repair_carried). The turn is marked as looked at either way, and its tree then goes like any other."""
    from .dispatch import check_epoch
    from .journal import Conflict
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for turn in repair_unkept(snapshot):
        work = keep_work(cfg, snapshot, turn)
        for _ in range(8):
            tip, state = store.read()
            check_epoch(state, snapshot["epoch"])
            row = state.get("actions", {}).get(turn["id"])
            if not enabled() or state["owner"] != snapshot["owner"] or row != turn:
                break
            row["workChecked"] = True
            if work:
                row["keptWork"] = work
            try:
                store.append(tip, state)
            except Conflict:
                continue
            changed = True
            if work:
                say(f"PR #{turn['repairPr']} of Task #{turn['issue']}: the repair turn {turn['id'][:12]} ended without "
                    f"delivering a head and had committed {len(work['commits'])} commit(s) on {work['base'][:12]} "
                    f"({'; '.join(work['commits'])[:300]}); they are kept and given to the next repair developer that "
                    "starts on that commit")
            break
    return changed


def repair_carried(state, action):
    """The commits an earlier repair turn of this pull request made on the head this repair turn starts on and never
    delivered, or None: the newest such turn's."""
    if not action.get("repairPr") or action.get("stage") != "development" or not action.get("inputHead"):
        return None
    for key in reversed(state.get("stages", {}).get(f"{action.get('issue')}/development") or []):
        row = state.get("actions", {}).get(key) or {}
        work = row.get("keptWork") or {}
        if (key != action.get("id") and row.get("repairPr") == action["repairPr"] and work.get("patch")
                and work.get("base") == action["inputHead"]):
            return dict(work)
    return None


def carried_work(task, start):
    """The kept commits of an ended turn that the next development turn starts with: those made on the commit it
    starts on, or None."""
    work = task.get("carriedWork") or {}
    start = start or ((task.get("launchAdmission") or {}).get("source") or {}).get("revision")
    return dict(work) if work.get("patch") and work.get("base") == start else None


def work_brief(cfg, action, correction, *, read=None):
    """What the developer is told about the commits kept from the turn before it, and its correction packet with
    them: (text, packet)."""
    from pathlib import Path
    from .plans import read_plan
    work = action["carriedWork"]
    try:
        patch = (read or read_plan)(Path(cfg["witness"]).with_suffix(".pr-evidence"), work["patch"]).decode()
    except (OSError, KeyError, ValueError, Refused):
        return "", correction
    packet = dict(correction) if isinstance(correction, dict) else dict(finding=correction) if correction else {}
    packet["carriedWork"] = dict(base=work["base"], head=work["head"], commits=work["commits"], patch=patch)
    return ("\nThe developer before you made " + str(len(work["commits"])) + " commit(s) on " + work["base"][:12]
            + (" before its turn ended without delivering them: " if action.get("repairPr")
               else " before its turn was ended for a plan scope decision: ") + "; ".join(work["commits"]) + ". They are kept as "
            "a patch under carriedWork.patch in /run/process-grant/correction.json. Write that text to a file and apply "
            "it with git am before anything else, so your head carries those commits; what their messages say was "
            "corrected or answered there (review comments included) is done and is not redone. Then continue with "
            "what is still owed."), packet


def repair_packet(cfg, state, action, data, *, read=None):
    """The packet of a repair turn with the commits the repair turn before it made on the same head and never
    delivered, and what to do with them. Every repair brief tells its developer to read packet.json first."""
    import json
    from .authority import canonical
    kept = repair_carried(state, action)
    if not kept:
        return data
    try:
        said, packet = work_brief(cfg, dict(action, carriedWork=kept), json.loads(data), read=read)
    except (ValueError, TypeError):
        return data
    if not said:
        return data
    packet["carriedWork"]["note"] = said.strip().replace("/run/process-grant/correction.json", "this packet")
    return canonical(packet)


def scope_history(cfg, state, action, *, read=None):
    """What a developer is told of the plan scope its Task was already refused: an earlier turn needed files beyond
    the plan, and its lead or the Governor kept the plan. It does not find that out by walking the same path."""
    key = str(action.get("issue"))
    task = state.get("tasks", {}).get(key) or {}
    history = [state.get("actions", {}).get(ident) or {} for ident in state.get("stages", {}).get(f"{key}/development") or []
               if ident != action.get("id")]
    earlier = next((row for row in reversed(history) if row.get("scopeKept") or row.get("scopeReverts")), None)
    declined = list(task.get("scopeDeclined") or [])
    if not earlier and not declined:
        return ""
    kept = (earlier or {}).get("scopeKept") or {}
    try:
        files = kept.get("files") or (asked_files(cfg, state, earlier, read=read) if earlier else []) or declined
    except (OSError, KeyError, TypeError, ValueError, Refused):
        files = declined
    granted = {name for row in task.get("scopeAmendments") or [] for name in row.get("files") or []}
    files = [name for name in files if name not in granted]
    if not files:
        return ""
    said = ("\nAn earlier development turn of this Task" + (f" ({earlier['id'][:12]})" if earlier else "") + " reported "
            "that its correction could not be answered without changing files outside the approved plan: "
            + ", ".join(files)[:1500] + ". " + ("The Governor" if declined and not earlier else "The Task's lead")
            + " kept the plan as approved" + (": " + kept["reason"] if kept.get("reason") else "") + ". Those files are "
            "still outside your scope and a handoff that changes them is refused.")
    if action.get("carriedWork"):
        said += " Where the kept patch changes them, take those changes out again before you settle."
    asked = sorted(row["number"] for row in state.get("productQuestions", {}).values()
                   if row.get("issue") == action.get("issue") and row.get("number"))
    if asked:
        said += (" Product Question " + ", ".join(f"#{number}" for number in asked) + " was raised from that stop; an "
                 "answer the owner gave is in this brief and binds this Task.")
    return said + (" Deliver what is owed inside the plan. If you too find that it cannot be done without those files, "
                   "do not change them: write referral.json naming them and why, and settle as a referral.")


def undecided(state, handoff):
    """Whether the lead this plan scope decision was routed to gave up its seat with the decision unmade."""
    lead = state.get("actions", {}).get(state.get("issueTeams", {}).get(str(handoff["issue"]))) or {}
    return bool(lead.get("status") == "settled" and lead.get("disposition") == "interrupted" and lead.get("seatYield"))


def park_handoff(cfg, state, handoff, now, *, read=None):
    """Send the plan scope decision of a refused developer handoff to the Governor, whose scope kind can grant the
    files: the lead it was routed to did not decide within its bound. The refused turn ends without being counted,
    as it does when the lead decides, and the stage is not given to another developer before the decision exists."""
    from .referral import classify, written
    from .stop_rulings import task_stop
    issue = handoff["issue"]
    task = state["tasks"][str(issue)]
    files = asked_files(cfg, state, handoff, read=read)
    said = (read or written)(cfg, handoff["id"]) if cfg else None
    found = classify(said) if said is not None else {}
    kept = dict(id=handoff["id"], plan=handoff.get("plan"), head=handoff.get("head"),
                finding=found.get("finding") or "", reason=found.get("reason") or "")
    reason = (f"the correction of the development worker {handoff['id'][:12]} needs {', '.join(files)} beyond the approved "
              "plan scope; its lead was told the command that admits them and did not decide")
    work = keep_work(cfg, state, handoff) if cfg else None
    if work:
        task["carriedWork"] = work
    from .referral import CASES
    if len([row for row in task.get("scopeAmendments", []) if row.get("governor") and not row.get("void")]) >= CASES:
        # The Governor has widened this plan as often as it may: a ruling that grants more could not be carried out. The
        # plan stands as approved, the turn ends uncounted, and the next developer is told these files stay outside it
        # (scope_history); one that finds it cannot be done without them refers it, and that goes through, not to a lead.
        handoff["scopeKept"] = dict(files=list(files), at=now, reason="the plan scope was widened as often as the process allows")
        task["scopeDeclined"] = sorted({*(task.get("scopeDeclined") or []), *files})
        end_handoff(state, handoff, now)
        return files
    end_handoff(state, handoff, now)
    own = dict(task_stop(state, issue, task, dict(stage="development", resume="development", receipt=handoff["id"],
                                                    reason=reason), now), noticed=True, scope=list(files), scopeHandoff=kept)
    if own.get("defect"):
        own.pop("noticed")
    task.update(stage="owner-decision", ownerDecision=own, active=None)
    lead = state["actions"].get(state.get("issueTeams", {}).get(str(issue)))
    if lead and lead.get("epoch") == state.get("epoch") and lead.get("status") != "settled":
        lead.update(status="settled", disposition="owner-decision", settledAt=now)
    return files


def scope_stop(state, issue, task, turn, asked, now, *, why=None):
    """Stop a Task for the decision on files a development turn asked for beyond the plan, when its lead has no
    decision left for them: the Governor's scope kind can grant them, and the stage is given to nobody meanwhile."""
    from .stop_rulings import task_stop
    files = list(asked["files"])
    kept = dict(id=turn["id"], plan=turn.get("plan"), head=turn.get("head"), finding=asked.get("finding") or "",
                reason=asked.get("reason") or "")
    reason = why or (f"the development worker {turn['id'][:12]} referred its correction as right and outside the approved "
                     f"plan scope: it needs {', '.join(files)}, and its lead has no decision left for them")
    own = dict(task_stop(state, issue, task, dict(stage="development", resume="development", receipt=turn["id"], reason=reason),
                         now), noticed=True, scope=files, scopeHandoff=kept)
    if own.get("defect"):
        own.pop("noticed")
    task.update(stage="owner-decision", ownerDecision=own, active=None)
    return own


def looped(cfg, state, key, task, *, read=None):
    """A Task that stopped after development turns in a row referred the same unchanged head for files outside its
    plan, each followed by a new review of that head: (last turn, what it asks, the turns after the first), or None.
    Nobody decided the files; more turns and reviews could only repeat."""
    from .referral import classify, decided, written
    own = task.get("ownerDecision") or {}
    stopped = task.get("stage") == "owner-decision"
    if ((not stopped and (task.get("stage") not in ("conformance", "qa") or task.get("active") or own))
            or own.get("scope") or key in state.get("landedTasks", {})
            or any(own.get(name) for name in ("productQuestion", "ownerChoice", "ownerGrant", "held", "waitsOn", "waitsOnTasks"))):
        return None
    trail = []
    for ident in reversed(state.get("stages", {}).get(f"{key}/development") or []):
        turn = state["actions"].get(ident) or {}
        if turn.get("disposition") != "referred-to-owner" or (trail and turn.get("inputHead") != trail[0].get("inputHead")):
            break
        trail.append(turn)
    if len(trail) < 2 or trail[0].get("plan") != task.get("approvedPlan") or trail[0].get("repairPr"):
        return None
    if not stopped and not any(turn.get("referralLoop") for turn in trail):
        # Idle at a review stage with no stop: only a Task whose loop was already found and set aside is taken up
        # here. Its stop was recorded and then ended without a decision (an earlier release refunded it back to the
        # review), and the turns it left uncounted would never add up to a stop again.
        return None
    said = (read or written)(cfg, trail[0]["id"]) if cfg else None
    found = classify(said, (task.get("resources") or {}).get("files") or []) if said is not None else None
    if (not found or found["class"] != "scope" or decided(task, found["files"])
            or set(found["files"]) <= set(task.get("scopeDeclined") or [])):
        return None
    return trail[0], found, list(reversed(trail))[1:]


def unloop(cfg, state, key, task, now, *, read=None):
    """Put such a Task's files to their decider once: the turns the loop spent after the first, and the reviews of
    the unchanged head they caused, are not counted, and the stop becomes the scope decision it always was.
    Returns the files, or None."""
    found = looped(cfg, state, key, task, read=read)
    if not found:
        return None
    last, asked, extra = found
    caused = {"recheck/" + turn["id"] for turn in extra}
    for row in state["actions"].values():
        if row.get("issue") == int(key) and (row["id"] in {turn["id"] for turn in extra} or row.get("cause") in caused):
            row["referralLoop"] = extra[0]["id"] if row["id"] != extra[0]["id"] else last["id"]
    head = str(last.get("inputHead"))[:12]
    scope_stop(state, int(key), task, last, asked, now,
               why=(f"{len(extra) + 1} development turns in a row referred the unchanged head {head} for files outside the "
                    f"approved plan ({', '.join(asked['files'])}) and each was given a new review of that head; nobody "
                    "decided those files, and an earlier scope decision did not name them"))
    return list(asked["files"])


def owner_grants(cfg, state, issue, task, now):
    """Carry out the owner's answer that granted the files of a developer's scope referral: recorded as the lead's
    own command would have recorded it, and the Task returns to its plan. An answer is applied without the plan
    store, so it is carried out here."""
    from .owner_stop import resume
    from .stop_rulings import GRANT, GRANT_SCOPE, STOP
    own = task["ownerDecision"]
    owed = own.pop("ownerGrant")
    row = dict(stage=STOP, case=owed["case"], at=now, owner=True, scopeCase=own.get("asked") or "task", scopeFiles=sorted(own["scope"]))
    task.update(stage=own.get("resume", "development"))
    try:
        grant_handoff(cfg, state, issue, own, owed["statement"], "Product owner answer " + owed["case"], now, owner=owed["case"])
    except (Refused, OSError, RuntimeError, ValueError, KeyError) as error:
        task.update(stage="owner-decision")
        task.setdefault("governorRulings", []).append(dict(row, reason=f"the scope could not be granted: {error}"))
        own.update(held=True, reason=f"the owner granted {', '.join(own['scope'])} and the grant could not be recorded: {error}")
        return False
    task.update(stage="owner-decision")
    task.setdefault("governorRulings", []).append(dict(row, choice=GRANT_SCOPE, statement=owed["statement"]))
    own["resume"] = "plan"
    resume(state, issue, task, grant=GRANT)
    task.pop("slotResumed", None)
    task.update(slotWait=now, governorBinding=dict(issue=issue, stage="plan", receipt=own["asked"], case=owed["case"],
                                                   criterion=(task.get("criteria") or ["the written criteria"])[0],
                                                   statement=owed["statement"], at=now, kind=STOP))
    return True


def grant_handoff(cfg, state, issue, own, statement, source, now, *, text=None, verify=None, **who):
    """Record the plan scope decision the Governor granted for a refused developer handoff, as the lead's own
    command would have: the approved plan's criteria unchanged, its files and the granted ones. The Task is at
    `plan` for its successor afterwards."""
    from pathlib import Path
    from .broker import record_successor
    from .plans import extract_scope, read_plan
    task = state["tasks"][str(issue)]
    kept = own["scopeHandoff"]
    from .referral import CASES
    # The lead's own bound is LIMIT. The Governor decides one case for each set of files, three at most for a Task;
    # the owner's grant is bounded by nothing.
    need_files(own.get("scope"))
    if "governor" in who and len([row for row in task.get("scopeAmendments", []) if row.get("governor") and not row.get("void")]) >= CASES:
        raise Refused(f"the Governor already widened the plan scope of Task #{issue} {CASES} times")
    if not task.get("approvedPlan") or task.get("approvedPlan") != kept.get("plan"):
        raise Refused("the refused handoff did not work to the Task's approved plan")
    text = text or (lambda digest: read_plan(Path(cfg["witness"]).with_suffix(".plans"), digest).decode())
    if verify is None and cfg.get("automaticSources"):
        from .config import project_binding
        from .scope_intake import check_registration_target
        verify = lambda number, observed, criteria: check_registration_target(project_binding(cfg["worktree"]), number,
                                                                              observed, criteria)
    files = sorted({*extract_scope(text(task["approvedPlan"]), task["criteria"]), *own["scope"], *carried(state, issue)})
    resources = task.get("resources") or {}
    request = dict(issue=issue, epoch=state["epoch"], approved=task["approvedPlan"], criteria=list(task["criteria"]),
                   resources=dict(files=files, sql=bool(resources.get("sql")), heavy=bool(resources.get("heavy"))),
                   source=source, reason=" ".join(str(statement).split())[:4000] or "the criteria need these files")
    result, _ = record_successor(state, request, machine=cfg["machine"], read_plan_text=text, check_registration=verify)
    task.setdefault("scopeAmendments", []).append(
        dict(decision=result["decision"], files=list(own["scope"]), handoff=kept["id"], head=kept.get("head"), at=now, **who))
    return result["decision"]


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
    need_files(added)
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
    if len([row for row in task.get("scopeAmendments", []) if not row.get("void")]) >= LIMIT:
        raise Refused(f"the plan scope of Task #{issue} was already widened {LIMIT} times: have the developer revert the "
                      "files, or report the Task to the Director as a blocker")
    if task.get("approvedPlan") != handoff.get("plan") or task.get("active") != handoff["id"]:
        raise Refused("the refused handoff is not the Task's current turn on its approved plan")
    files = sorted({*extract_scope(text(task["approvedPlan"]), task["criteria"]), *decision["add"], *carried(state, issue)})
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
        # What the refused turn had already committed goes to the successor's developer.
        work = keep_work(channel.cfg, live, handoff)
        end_handoff(live, handoff, now)
        kept = {name: live["tasks"][str(issue)][name] for name in ("started",) if name in live["tasks"][str(issue)]}
        result, _ = broker.decide_successor(live, request)
        task = live["tasks"][str(issue)]
        if work:
            task["carriedWork"] = work
        task.setdefault("scopeAmendments", []).append(
            dict(decision=result["decision"], files=list(decision["add"]), handoff=handoff["id"], head=handoff.get("head"),
                 lead=lead["id"], at=now, **({"kept": kept} if kept else {})))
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
        # What the turn has committed so far is kept before the lead's decision changes anything: a developer that
        # cannot be told, or whose turn ends here, leaves its commits to the one that follows it.
        work = keep_work(channel.cfg, live, handoff)
        if work:
            live["tasks"][str(issue)]["carriedWork"] = work
        handoff["scopeKept"] = dict(files=asked_files(channel.cfg, live, handoff) or files,
                                    reason=" ".join(str(decision.get("reason") or "").split())[:1000], at=int(clock()))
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


DRAFT_MARK = "successor resources differ from the recorded scope decision"
SUCCESSOR_LIMIT = 2
GRACE = 600


def successor_task(state, issue):
    """The Task while the successor plan of its recorded scope decision is still being drafted and reviewed."""
    task = state.get("tasks", {}).get(str(issue)) or {}
    if (task.get("stage") != "plan" or task.get("approvedPlan") or str(issue) in state.get("landedTasks", {})
            or task.get("scopeDecision") not in task.get("scopeDecisions", {})):
        return None
    return task


def command(issue, files):
    return (f"process-director amend-plan-scope {issue} " + " ".join("--add " + name for name in files)
            + ' --reason "<why the criteria need them>"')


def draft_refusal(issue, extra, missing=(), decided=None, given=None, resources=None):
    """The refusal of a successor draft whose Scope differs from the decision: each file the draft adds and each it leaves out,
    with the recorded list and the given list, and the command that admits an added file."""
    detail = ""
    if missing:
        detail += ": the draft leaves out " + ", ".join(missing)
    if decided is not None and given is not None:
        detail += ("; " if detail else ": ") + "recorded Scope " + ", ".join(decided) + "; given Scope " + (", ".join(given) or "none")
    if resources and resources[0] != resources[1]:
        keys = sorted(k for k in set(resources[0]) | set(resources[1]) if k != "files" and resources[0].get(k) != resources[1].get(k))
        detail += ("; " if detail else ": ") + "resources differ in " + ", ".join(
            f"{k} (recorded {resources[0].get(k)!r}, given {resources[1].get(k)!r})" for k in keys)
    if not extra:
        return DRAFT_MARK + (detail or ": the draft's Scope must list exactly the files of the decision") \
            + ". List exactly the recorded files (or fewer) under ## Scope"
    return (DRAFT_MARK + (detail + "; the draft adds " if detail else ": the draft adds ") + ", ".join(extra) + ". If the criteria need them, run "
            + command(issue, extra) + " and settle this draft again. That widens the recorded decision for this "
            "successor and keeps its review count; you decide it, not the Director. Otherwise keep the Scope to the "
            "recorded files")


def narrows(decided, paths, resources):
    """Whether a draft's Scope is a strict, non-empty subset of the recorded decision's files, with no more of the
    other resources. The decision is a ceiling on what the Task may write: a draft that writes fewer files is
    inside it and needs no grant."""
    from .admission import resource_scope
    if not paths or not set(paths) < set(decided["files"]):
        return False
    return resources is None or resources == resource_scope(dict(decided, files=list(paths)))


def narrow_successor(state, issue, paths, now):
    """Replace the recorded decision of this successor by one that lists only `paths`, which a draft of its plan
    wrote as its Scope. The plan, its turns and its review count stay; nothing is added, so no grant is spent and
    every later check (the start gate's recorded decision, write-file claims, hot files) reads the narrowed set.
    Returns the new decision's identity, or None when the draft does not narrow the recorded decision."""
    from .admission import resource_scope
    from .authority import canonical
    task = successor_task(state, issue)
    if not task or not narrows(task["scopeDecisions"][task["scopeDecision"]]["resources"], paths, None):
        return None
    old = task["scopeDecisions"][task["scopeDecision"]]
    removed = sorted(set(old["resources"]["files"]) - set(paths))
    decision = dict(old, resources=resource_scope(dict(old["resources"], files=list(paths))),
                    reason=old["reason"] + " | Narrowed while the successor was drafted: " + ", ".join(removed)
                    + " leave the write scope")
    identity = hashlib.sha256(canonical(decision)).hexdigest()
    task["scopeDecisions"][identity] = decision
    task.setdefault("scopeNarrowings", []).append(dict(decision=identity, removed=removed, replaces=task["scopeDecision"], at=now))
    task.update(scopeDecision=identity, resources=decision["resources"], recheckClaims=True)
    from .admission import trim_claims
    trim_claims(task)
    return identity


def draft_gap(cfg, state, action):
    """The files the refused draft of this refinement turn lists beyond the recorded decision, read from the
    settlement the process handed back; empty when no draft was refused for scope or it no longer differs."""
    from .plans import extract_scope
    from .worker_receipts import action_area
    task = successor_task(state, action.get("issue"))
    if not task or action.get("stage") != "refinement" or action.get("status") == "settled":
        return []
    try:
        area = action_area(cfg, action["id"])
        refused = json.loads((area / "grant/settle-refused.json").read_bytes())
        if DRAFT_MARK not in str(refused.get("reason")) or refused.get("receipt") != action["id"]:
            return []
        raw = (area / "outbox" / (str(refused["assessment"]) + ".assessment")).read_bytes()[:1 << 20]
        paths = extract_scope(json.loads(raw)["text"], task["criteria"])
    except (OSError, ValueError, KeyError, TypeError, Refused):
        return []
    decided = task["scopeDecisions"][task["scopeDecision"]]["resources"]["files"]
    return sorted(set(paths) - set(decided))


def refused_unadmitted(cfg, state, issue, action):
    """Whether this refinement turn's draft was refused for its Scope against the recorded decision and the rule as it
    reads now still refuses it. A held Task whose stop is this is not given another draft turn by a kit release that
    left the rule as it was: the draft is read again and tested against the decision, and nothing is spent."""
    from .plans import extract_scope
    from .worker_receipts import action_area
    task = state.get("tasks", {}).get(str(issue)) or {}
    decision = (task.get("scopeDecisions") or {}).get(task.get("scopeDecision"))
    if not decision or action.get("stage") != "refinement":
        return False
    try:
        area = action_area(cfg, action["id"])
        refused = json.loads((area / "grant/settle-refused.json").read_bytes())
        if DRAFT_MARK not in str(refused.get("reason")) or refused.get("receipt") != action["id"]:
            return False
        raw = (area / "outbox" / (str(refused["assessment"]) + ".assessment")).read_bytes()[:1 << 20]
        paths = extract_scope(json.loads(raw)["text"], task["criteria"])
    except (OSError, ValueError, KeyError, TypeError, Refused):
        return False
    return paths != decision["resources"]["files"] and not narrows(decision["resources"], paths, None)


def widen_successor(state, issue, added, reason, source, now, **who):
    """Replace the recorded decision of this successor by one that also admits `added`. The plan, its open turn and
    its review history stay as they are: the review count does not start again."""
    from .admission import resource_scope
    from .authority import canonical
    task = successor_task(state, issue)
    if not task:
        raise Refused("no successor plan of this Task waits on a plan scope decision")
    need_files(added)
    if len([row for row in task.get("scopeAmendments", []) if row.get("successor")]) >= SUCCESSOR_LIMIT:
        raise Refused(f"the scope decision of this successor was already widened {SUCCESSOR_LIMIT} times")
    old = task["scopeDecisions"][task["scopeDecision"]]
    files = sorted({*old["resources"]["files"], *added, *carried(state, issue)})
    if files == old["resources"]["files"]:
        raise Refused("these files are already in the recorded scope decision")
    decision = dict(old, resources=resource_scope(dict(old["resources"], files=files)), source=source,
                    reason=old["reason"] + " | Widened while the successor was drafted: " + " ".join(reason.split()))
    identity = hashlib.sha256(canonical(decision)).hexdigest()
    task["scopeDecisions"][identity] = decision
    task.setdefault("scopeAmendments", []).append(
        dict(decision=identity, files=list(added), successor=True, replaces=task["scopeDecision"], at=now, **who))
    task.update(scopeDecision=identity, resources=decision["resources"], recheckClaims=True)
    return identity


def amend_successor(channel, state, lead, decision, *, clock=time.time):
    """Record the lead's decision to widen the scope of a successor it is still drafting."""
    from .journal import Conflict
    issue = lead["issue"]
    for _ in range(8):
        tip, live = channel.store.read()
        if live.get("issueTeams", {}).get(str(issue)) != lead["id"]:
            raise Refused("only the current issue architect can decide the plan scope")
        identity = widen_successor(live, issue, decision["add"], decision["reason"], f"lead {lead['id'][:12]} of Task #{issue}, "
                                   "while drafting the successor", int(clock()), lead=lead["id"])
        try:
            channel.store.append(tip, live)
        except Conflict:
            continue
        files = live["tasks"][str(issue)]["scopeDecisions"][identity]["resources"]["files"]
        print(f"Task #{issue} successor scope widened by its lead: {', '.join(decision['add'])} (decision {identity[:12]} "
              "replaces the recorded one); the review count is unchanged", file=sys.stderr, flush=True)
        return dict(next="settle-successor-draft", issue=issue, decision=identity, files=files,
                    reason="The scope decision of this successor now lists these files. Settle your draft again with a "
                           "Scope section that lists exactly them, then dispatch its plan review.")
    raise Conflict("plan scope decision changed")


def unanswered_draft(cfg, state, lead, now, *, step=None):
    """The open refinement turn of this lead whose draft was refused for scope and that the lead, told the command
    once, left for a grace period: (turn, files), or None."""
    from .issue_team import owed_step_of
    issue = lead["issue"]
    turn = state["actions"].get((state.get("tasks", {}).get(str(issue)) or {}).get("active")) or {}
    files = draft_gap(cfg, state, turn) if turn.get("architectRequest", {}).get("selfStage") else []
    record = lead.get("idleReminders") or {}
    if not files or lead.get("status") != "acknowledged":
        return None
    key = hashlib.sha256((step or owed_step_of)(cfg, state, turn).encode()).hexdigest()[:16]
    if record.get("step") != key or record.get("count", 0) < 1 or now - record.get("at", 0) < GRACE:
        return None
    return turn, files


def park_draft(state, lead, turn, files, now):
    """Stop the Task for a Governor ruling that can grant the scope, and release the team."""
    from .stop_rulings import task_stop
    issue = lead["issue"]
    task = state["tasks"][str(issue)]
    reason = (f"the successor plan needs {', '.join(files)} beyond its recorded scope decision; its lead was told the "
              "command that admits them and did not decide")
    turn.update(status="settled", disposition="interrupted", settledAt=now,
                idleClosed=dict(terminal=turn.get("terminal"), reminders=0, at=now, toolOutage=False, refusedHandoff=True))
    own = dict(task_stop(state, issue, task, dict(stage="refinement", resume="plan", receipt=turn["id"], reason=reason), now),
               noticed=True, scope=list(files))
    if own.get("defect"):
        own.pop("noticed")
    task.update(stage="owner-decision", ownerDecision=own, active=None)
    state["actions"][lead["id"]].update(status="settled", disposition="owner-decision")


def sweep(cfg, store, snapshot, enabled, *, write=None, clock=time.time, observe=None, out=None):
    """Stop every Task whose lead leaves a scope refusal of its successor draft undecided, and every Task whose lead
    gave up its seat with a developer handoff's plan scope decision unmade."""
    from .herdr import launch_info, worker_launch_parent
    from .idle_worker import idle_since
    from .owner_stop import _write
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = keep_ended(cfg, store, snapshot, enabled, write=write, out=out)
    for key, task in snapshot.get("tasks", {}).items():
        if (task.get("ownerDecision") or {}).get("ownerGrant"):
            def granted(state, live, key=key):
                owner_grants(cfg, state, int(key), live, int(clock()))
            if (write or _write)(store, snapshot, enabled, key, task, granted):
                changed = True
                say(f"Task #{key}: the owner's scope grant is recorded and the Task returns to its plan")
            continue
        try:
            found = looped(cfg, snapshot, key, task)
        except (OSError, KeyError, TypeError, ValueError):
            found = None
        if found:
            named = []
            def decide_once(state, live, key=key, named=named):
                named[:] = unloop(cfg, state, key, live, int(clock())) or []
            if (write or _write)(store, snapshot, enabled, key, task, decide_once) and named:
                changed = True
                say(f"Task #{key} stopped for a Governor ruling on its plan scope: {len(found[2]) + 1} development turns in a "
                    f"row referred the unchanged head {str(found[0].get('inputHead'))[:12]} for {', '.join(named)} and each "
                    f"was reviewed again; the {len(found[2])} turn(s) after the first and their reviews are not counted, and "
                    "no further turn or review is given until the scope is decided")
    changed = release_repairs(cfg, store, snapshot if not changed else store.read()[1], enabled, write=write, clock=clock, out=out) or changed
    if changed:
        snapshot = store.read()[1]
    for key, task in snapshot.get("tasks", {}).items():
        handoff = refused_handoff(snapshot, int(key)) if task.get("stage") == "development" else None
        if handoff and task.get("active") == handoff["id"] and undecided(snapshot, handoff):
            now, named = int(clock()), []

            def decide(state, live, handoff=handoff, now=now, named=named):
                row = refused_handoff(state, handoff["issue"])
                if row and row["id"] == handoff["id"] and live.get("active") == row["id"] and undecided(state, row):
                    named[:] = park_handoff(cfg, state, row, now)

            if (write or _write)(store, snapshot, enabled, key, task, decide) and named:
                changed = True
                if store.read()[1]["tasks"][key].get("stage") != "owner-decision":
                    say(f"Task #{key}: the correction of its development worker {handoff['id'][:12]} needs {', '.join(named)} beyond "
                        "the approved plan scope and the plan was widened as often as the process allows: the plan stands, the turn "
                        "ends uncounted and the next developer is told those files stay outside it")
                    continue
                say(f"Task #{key} stopped for a Governor ruling: the correction of its development worker "
                    f"{handoff['id'][:12]} needs {', '.join(named)} beyond the approved plan scope and its lead gave up "
                    "its seat without deciding; the Governor can grant the scope; the stage is not given again meanwhile")
            continue
        lead = snapshot["actions"].get(snapshot.get("issueTeams", {}).get(key)) or {}
        now = int(clock())
        try:
            found = successor_task(snapshot, int(key)) and lead and unanswered_draft(cfg, snapshot, lead, now)
            if not found:
                continue
            info = (observe or launch_info)(lead["id"], worker_launch_parent(snapshot, lead["id"]), cfg["worktree"])
        except (OSError, KeyError, ValueError, TypeError, RuntimeError):
            continue
        if idle_since(lead, info) is None:
            continue
        turn, files = found

        def change(state, live, lead=lead, turn=turn, files=files, now=now):
            row = state["actions"][turn["id"]]
            if row.get("status") != "settled" and live.get("active") == turn["id"]:
                park_draft(state, state["actions"][lead["id"]], row, files, now)

        if (write or _write)(store, snapshot, enabled, key, task, change):
            changed = True
            say(
                f"Task #{key} stopped for a Governor ruling: its successor plan needs {', '.join(files)} beyond the "
                "recorded scope decision and its lead did not decide; the Governor can grant the scope; its seat is free")
    return changed


def decide(channel, area, state, lead, packet):
    """Serve the lead's amend-plan-scope request."""
    decision = read_decision(area, packet["id"])
    if not decision.get("revert") and not refused_handoff(state, lead["issue"]) and successor_task(state, lead["issue"]):
        return amend_successor(channel, state, lead, decision)
    if decision.get("revert"):
        return revert(channel, state, lead, decision)
    return amend(channel, state, lead, decision)
