"""Read why a developer referred its turn and route it by that reason, not by another turn.

A developer settles referred-to-owner when a correction is right and cannot be made inside its file scope. Told
only "do not refer again", the next turn can do nothing else. The referral therefore carries a class: `scope` with
the files the correction needs, `product` with the question, or `other`. A scope referral becomes a decision in the
same pass: the Governor case of the stop offers granting those files first, says plainly that no turn can correct it
inside the current scope, and does not offer more turns. Nothing is widened on the developer's word alone.

A registered Task has a lead who owns its plan scope. Its developer's scope referral is therefore refused as the plan
scope refusal the lead already decides with amend-plan-scope, and reaches the Governor only when the lead kept the
plan. A product referral gives the Governor case the developer's question in its own words."""
import hashlib
import json
import re
import sys
import time

from .dispatch import Refused, check_epoch

FILE = "referral.json"
CLASSES = ("scope", "product", "other")
MAX_FILES = 12
SIZE = 65536
FILE_NAME = re.compile(r"(?<![\w./-])((?:[\w.@-]+/)+[\w.@-]+\.[A-Za-z][\w]{0,7})(?![\w/-])")
OUTSIDE = re.compile(r"outside (?:this task's|the approved|its|the|this) (?:file |write |plan |task )?scope", re.I)
BRIEF = (" Before you settle referred-to-owner, write /run/process-outbox/referral.json: {\"class\": \"scope\", "
         "\"files\": [each file outside your file scope that the correction needs], \"finding\": what is wrong, "
         "\"reason\": why it cannot be corrected inside the scope} when files are missing from your scope; "
         "{\"class\": \"product\", \"question\": the decision the written criteria do not make} when a product "
         "decision is needed; {\"class\": \"other\", \"reason\": ...} otherwise. The process decides the scope or files "
         "the question from that file; another turn told not to refer cannot.")


def covered(name, scope):
    return any(name == entry or name.startswith(entry.rstrip("/") + "/") for entry in scope)


RECORD = re.compile(r"\b(?:PR|pull request)\b[^/]*\b(?:body|description)\b", re.I)


def is_path(name):
    """Whether a name a developer listed can be a file of the repository. A pull request's description, an issue or
    a line of either ("PR #12 body (Head: line)") is none: no plan scope holds it and no scope decision grants it."""
    return (isinstance(name, str) and 0 < len(name) <= 300 and not name.startswith(("/", "-")) and ".." not in name.split("/")
            and "\n" not in name and "#" not in name and ":" not in name and not RECORD.search(name))


def clean(names, scope=()):
    """The relative file paths among `names` that the scope does not already cover, in order, bounded."""
    found = []
    for name in names if isinstance(names, list) else []:
        if is_path(name) and name not in found and not covered(name, scope):
            found.append(name)
    return found[:MAX_FILES]


def names_record(said):
    """The entries of a referral's file list that name the pull request's description instead of a file."""
    listed = said.get("files") or said.get("requestedScope") if isinstance(said, dict) else None
    return [" ".join(name.split())[:200] for name in listed if isinstance(name, str) and RECORD.search(name)][:MAX_FILES] \
        if isinstance(listed, list) else []


def note_body(cfg, store, state, action, request, *, read=None):
    """Record on a registered Task's development turn that its referral asks for a correction of the published pull
    request's description and for no file. The description is the handoff's and the process's own record: the turn
    ends, and the completion check measures the pull request again and returns a faulted line to its writer
    (workflow.finish_stage, gate_findings.description_returned). Nobody decides a plan scope for it."""
    from .journal import Conflict
    task = state.get("tasks", {}).get(str(action.get("issue")))
    if (not task or action.get("stage") != "development" or request.get("target") != "referred-to-owner"
            or action.get("status") != "acknowledged" or action.get("repairPr") or action.get("existingPr")
            or task.get("active") != action.get("id") or not (task.get("publication") or {}).get("pr")
            or action.get("bodyReferral")):
        return
    said = (read or written)(cfg, action["id"])
    named = names_record(said)
    if not named or classify(said, (task.get("resources") or {}).get("files") or [])["class"] == "scope":
        return
    row = dict(named=named, reason=" ".join(str(said.get("reason") or said.get("finding") or "").split())[:3000])
    for _ in range(8):
        tip, live = store.read()
        turn = live.get("actions", {}).get(action["id"]) or {}
        if turn.get("status") != "acknowledged":
            return
        turn["bodyReferral"] = row
        # What an earlier release recorded as a plan scope refusal of this handoff named no file.
        if not [name for name in (turn.get("scopeRefusal") or {}).get("files") or [] if is_path(name)]:
            turn.pop("scopeRefusal", None)
        try:
            store.append(tip, live)
            return
        except Conflict:
            continue


def classify(said, scope=()):
    """One referral in its class, from what the developer wrote: {"class", "files", "finding", "reason"}. A report
    written before the class was asked for is read by what it says."""
    if not isinstance(said, dict):
        said = dict(reason=str(said or ""))
    text = " ".join(str(said.get(key) or "") for key in ("finding", "observed", "reason", "outcome", "title", "question"))
    files = clean(said.get("files") or said.get("requestedScope"), scope)
    kind = said.get("class") if said.get("class") in CLASSES else None
    if kind is None:
        if not files and OUTSIDE.search(text):
            files = clean(FILE_NAME.findall(text), scope)
        kind = "scope" if files else "product" if said.get("question") else "other"
    if kind == "scope" and not files:
        kind = "other"
    return {"class": kind, "files": files if kind == "scope" else [],
            "finding": " ".join(str(said.get("finding") or said.get("observed") or said.get("question") or "").split())[:3000],
            "reason": " ".join(str(said.get("reason") or said.get("outcome") or "").split())[:3000]}


def written(cfg, action_id, *, area=None):
    """What the developer of this turn wrote about its referral: referral.json, a referral file under another name,
    or the report it filed beside the settlement. None when it wrote nothing."""
    from .worker_receipts import action_area
    try:
        outbox = (area or action_area)(cfg, action_id) / "outbox"
        names = sorted(path.name for path in outbox.iterdir() if path.is_file())
    except (OSError, Refused):
        return None
    ordered = ([FILE] if FILE in names else []) + [name for name in names if name.startswith("referral") and name != FILE]
    # The report a developer filed beside its settlement is named by its digest: incidental-<digest>.json signs it.
    ordered += [name[len("incidental-"):-len(".json")] + ".assessment" for name in names
                if name.startswith("incidental-") and name.endswith(".json")]
    for name in ordered:
        try:
            said = json.loads((outbox / name).read_bytes()[:SIZE])
        except (OSError, ValueError):
            continue
        if isinstance(said, dict) and not {"request", "signature"} <= set(said):
            return said
    return None


def repair_scope(action):
    return list(action.get("approvedRepairFiles") or action.get("repairFiles") or [])


def referred_turn(state, issue, entry):
    """The development turn that referred the correction of this pull request head, or None."""
    history = state.get("stages", {}).get(f"{issue}/development", [])
    last = state["actions"].get(history[-1]) if history else None
    if (not last or last.get("disposition") != "referred-to-owner"
            or (last.get("repairPr"), last.get("inputHead")) != (entry.get("pr"), entry.get("head"))):
        return None
    return last


def scope_referral(cfg, state, issue, entry, *, read=None):
    """The files the last referral of this pull request head asks for beyond the repair's scope, with the developer's
    finding and reason; None when the referral is no scope referral or the bound on grants is reached."""
    last = referred_turn(state, issue, entry)
    if not last:
        return None
    said = (read or written)(cfg, last["id"])
    if said is None:
        return None
    # Judged with every grant the rulings made, also one the record lost; and a turn that was issued without a
    # granted scope asked blind: its correction is sent again with that scope before anything more is decided.
    entry = dict(entry, scopeGrants=list(entry.get("scopeGrants", [])))
    restore_grants(cfg, state, issue, entry, read=read)
    if any(turn["id"] == last["id"] for turn, _ in withheld(cfg, state, issue, entry, read=read)):
        return None
    found = classify(said, [*repair_scope(last), *granted(entry)])
    if found["class"] != "scope" or decided(entry, found["files"]):
        # No scope referral, or the same files again: that set had its decision and gets no second case.
        return None
    return dict(found, turn=last["id"])


CASES = 3


def scope_rows(entry):
    """The scope decisions made for this pull request, by the Governor or the owner: one for each set of files."""
    return [row for row in (entry or {}).get("governorRulings", []) if row.get("scopeCase") and (row.get("choice") or row.get("owner"))]


def decided(entry, files):
    """The earlier decision on exactly these files, or None. A decision recorded before decisions named their files
    is known by the files it granted."""
    grants = {row.get("case"): row["files"] for row in (entry or {}).get("scopeGrants", [])}
    for row in scope_rows(entry):
        if set(row.get("scopeFiles") or row.get("files") or grants.get(row.get("case")) or ()) == set(files):
            return row
    return None


def bound_reached(entry):
    """Whether this pull request has had its three scope decisions: the next one is the owner's, in an Alert."""
    return len(scope_rows(entry)) >= CASES


def already_decided(cfg, state, action, request, *, read=None):
    """Refuse the referral of an existing pull request's developer that asks again for exactly the files a scope
    decision left outside the repair: the decision stands and the developer is told it, instead of a new case."""
    entry = state.get("migrationInventory", {}).get(str(action.get("issue"))) or {}
    if (action.get("stage") != "development" or request.get("target") != "referred-to-owner" or not action.get("repairPr")
            or str(action.get("issue")) in state.get("tasks", {}) or not scope_rows(entry)):
        return
    said = (read or written)(cfg, action["id"])
    found = classify(said, [*repair_scope(action), *granted(entry)]) if said is not None else None
    row = decided(entry, found["files"]) if found and found["class"] == "scope" else None
    if row:
        raise Refused("these files were already decided for this pull request and stay outside its repair scope: "
                      + ", ".join(found["files"][:10]) + ". The decision: "
                      + " ".join(str(row.get("statement") or row.get("reason") or "they are left out").split())[:600]
                      + " Deliver what your scope can deliver and settle with a head; do not refer these files again.")


TASK_NOTE = (" When the correction is right and needs a file outside your plan scope, write "
             "/run/process-outbox/referral.json: {\"class\": \"scope\", \"files\": [each such file], \"reason\": why} "
             "and settle referred-to-owner: the Task's lead decides the plan scope. For a product decision the written "
             "criteria do not make, write {\"class\": \"product\", \"question\": the decision} there instead.")
LEAD_DECIDES = ("a correction that needs files outside the plan is a plan scope decision, and the Task's lead is told to "
                "decide it now: wait, nothing more is owed by you; ")


def lead_decides(cfg, state, action, request, *, read=None):
    """Refuse the referral of a registered Task's developer that names files outside its plan scope. The refusal is
    the plan scope refusal the lead decides with amend-plan-scope: adding the files ends the turn uncounted and
    returns the Task to plan, keeping the plan lets the referral through to the stop it would have been."""
    from .scope_amendment import LIMIT as widened, MARK
    task = state.get("tasks", {}).get(str(action.get("issue")))
    if (not task or action.get("stage") != "development" or request.get("target") != "referred-to-owner"
            or action.get("status") != "acknowledged" or action.get("repairPr") or action.get("existingPr")
            or action.get("scopeReverts") or task.get("active") != action.get("id")
            or task.get("approvedPlan") != action.get("plan") or len([row for row in task.get("scopeAmendments", []) if not row.get("void")]) >= widened):
        return
    said = (read or written)(cfg, action["id"])
    found = classify(said, (task.get("resources") or {}).get("files") or []) if said is not None else None
    if found and found["class"] == "scope" and not set(found["files"]) <= set(task.get("scopeDeclined") or []):
        raise Refused(LEAD_DECIDES + MARK + ", ".join(found["files"][:10]))


def note_scope(cfg, store, state, action, request, *, read=None):
    """Record what a registered Task's developer asks for beyond its plan when its referral is let through (its
    lead has no decision left: its bound is reached, or it kept the plan and the developer refers again). The
    referral then stops the Task for the scope decision and is never carried forward to a review of the unchanged
    head. The same files a decision already left out are refused: that decision stands."""
    from .journal import Conflict
    task = state.get("tasks", {}).get(str(action.get("issue")))
    if (not task or action.get("stage") != "development" or request.get("target") != "referred-to-owner"
            or action.get("status") != "acknowledged" or action.get("repairPr") or action.get("existingPr")
            or task.get("active") != action.get("id") or action.get("scopeAsked")):
        return
    said = (read or written)(cfg, action["id"])
    found = classify(said, (task.get("resources") or {}).get("files") or []) if said is not None else None
    if not found or found["class"] != "scope":
        return
    row = decided(task, found["files"])
    if row or set(found["files"]) <= set(task.get("scopeDeclined") or []):
        raise Refused("these files were already decided for this Task and stay outside its plan scope: "
                      + ", ".join(found["files"][:10]) + ". The decision: "
                      + " ".join(str((row or task.get("governorBinding") or {}).get("statement") or "they are left out").split())[:600]
                      + " Deliver what your plan scope can deliver and settle with a head; do not refer these files again.")
    for _ in range(8):
        tip, live = store.read()
        turn = live.get("actions", {}).get(action["id"]) or {}
        if turn.get("status") != "acknowledged":
            return
        turn["scopeAsked"] = dict(files=list(found["files"]), finding=found["finding"], reason=found["reason"])
        try:
            store.append(tip, live)
            return
        except Conflict:
            continue


def product_referral(cfg, state, issue, *, read=None):
    """The product question the last development turn of this issue referred, in the developer's words, or None."""
    history = state.get("stages", {}).get(f"{issue}/development", [])
    last = state["actions"].get(history[-1]) if history else None
    if not last or last.get("disposition") != "referred-to-owner":
        return None
    said = (read or written)(cfg, last["id"])
    found = classify(said) if said is not None else None
    if not found or found["class"] != "product" or not found["finding"]:
        return None
    return dict(question=found["finding"], reason=found["reason"], turn=last["id"])


def granted(entry):
    """The files a ruling added to this pull request's repair scope."""
    return sorted({name for row in (entry or {}).get("scopeGrants", []) for name in row["files"]})


def restore_grants(cfg, state, issue, entry, *, read=None):
    """Put back the files of a scope ruling whose grant this pull request's record no longer holds (the record was
    written afresh when the pull request was measured again, without them). The ruling says what it granted; one
    made before rulings said so granted what the referral it decided asked for. Returns the files put back."""
    held = {row.get("case") for row in entry.get("scopeGrants", [])}
    back = []
    for row in entry.get("governorRulings", []):
        if row.get("choice") != "grant-plan-scope" or row.get("case") in held:
            continue
        files = list(row.get("files") or [])
        turn = state.get("actions", {}).get(entry.get("ruledReferral")) or {}
        if not files and turn.get("repairPr") == entry.get("pr") and turn.get("inputHead") == row.get("scopeCase"):
            said = (read or written)(cfg, turn["id"]) if cfg else None
            found = classify(said, repair_scope(turn)) if said is not None else None
            files = found["files"] if found and found["class"] == "scope" else []
        if files:
            entry.setdefault("scopeGrants", []).append(dict(files=files, case=row.get("case"), at=row.get("at"), restored=True))
            back.extend(files)
    return back


def withheld(cfg, state, issue, entry, *, read=None):
    """The development turns of this pull request head that were issued after a ruling had added files to the repair
    scope, without those files, and referred their correction for them, each with the granted files it asked for.
    Such a turn never worked with the scope the ruling gave: that is the process's fault, not a decision anyone
    owes, whatever else the turn asked for besides."""
    grants = entry.get("scopeGrants", [])
    found = []
    for key in state.get("stages", {}).get(f"{issue}/development", []) if grants else []:
        turn = state["actions"].get(key) or {}
        have = {name for row in grants if (row.get("at") or 0) <= (turn.get("reservedAt") or 0) for name in row["files"]}
        if (turn.get("disposition") != "referred-to-owner" or turn.get("scopeWithheld") or not have
                or (turn.get("repairPr"), turn.get("inputHead")) != (entry.get("pr"), entry.get("head"))
                or have <= set(repair_scope(turn))):
            continue
        said = (read or written)(cfg, turn["id"]) if cfg else None
        asked = classify(said, repair_scope(turn)) if said is not None else None
        again = [name for name in asked["files"] if name in have] if asked and asked["class"] == "scope" else []
        if again:
            found.append((turn, again))
    return found


def correct_withheld(cfg, state, issue, entry, now, *, read=None):
    """Correct, in this pass, a pull request whose developers were held to a scope a ruling had widened: the grant
    is put back, each such turn is left uncounted, the referral no longer closes the head and a stop raised for it
    ends, so the correction is sent again with the granted files. No Governor turn is spent on what it already
    decided. Returns (files put back, turns left uncounted)."""
    back = restore_grants(cfg, state, issue, entry, read=read)
    turns = withheld(cfg, state, issue, entry, read=read)
    for turn, _ in turns:
        turn["scopeWithheld"] = True
    if turns:
        entry["ruledReferral"] = turns[-1][0]["id"]
        own = entry.get("ownerDecision") or {}
        if own.get("governor") and own.get("stage") == "development" and not own.get("productQuestion"):
            entry.pop("ownerDecision")
            entry.update(slotWait=now)
            entry.pop("slotResumed", None)
    return back, [turn["id"] for turn, _ in turns]


def grant(entry, files, case, now, *, limit=CASES):
    """Add files to this pull request's repair scope. The Governor's grants are bounded; the owner's are not."""
    if limit is not None and len(entry.get("scopeGrants", [])) >= limit:
        raise Refused(f"the repair scope of this pull request was already widened {limit} times")
    entry.setdefault("scopeGrants", []).append(dict(files=list(files), case=case, at=now))


def debt_report(issue, pr, found, statement):
    """The backlog observation of work a scope referral named that a ruling left outside this pull request."""
    if pr is None:
        return dict(title=f"Work outside the plan scope of Task #{issue}: {', '.join(found['files'])}"[:200],
                    observed=(f"The plan of Task #{issue} needed {', '.join(found['files'])}, which its recorded scope decision "
                              f"does not cover. {found.get('finding') or found.get('reason') or ''} The ruling: {statement}"),
                    outcome=found.get("reason") or "The named files carry work the Task's plan asked for.")
    return dict(title=f"Work outside the file scope of PR #{pr} (Task #{issue}): {', '.join(found['files'])}"[:200],
                observed=(f"The developer of PR #{pr} of Task #{issue} found: {found['finding'] or found['reason']} It needs "
                          f"{', '.join(found['files'])}, which the pull request's scope does not cover. The Governor ruled: "
                          f"{statement}"),
                outcome=found["reason"] or "The named files carry the correction the developer described.")


def question(found):
    """The plain words a Governor case of a scope referral adds to its question."""
    return (" The last development turn referred this as right and outside its file scope, and named the files in "
            "scopeRequest. No development turn can correct it inside the current scope, so an instruction not to "
            "refer cannot be obeyed and more turns are not offered. grant-plan-scope: the written criteria cannot be "
            "met without those files; they are added to this pull request's repair scope and development resumes; "
            "closure states why the criteria need them. dismiss-as-debt: the criteria can be met on what the current "
            "scope can deliver; the named work is filed as backlog debt and closure states what this pull request "
            "must still deliver inside its scope.")


ASK = "scope-choice/"
GRANT_FILES, AS_DEBT, KEEP = "grant-the-files", "file-as-backlog-debt", "keep-it-held"


def owner_action(own, issue=None):
    """One Alert for each stop: named by the pull request and its head, or for a registered Task by its stop."""
    if own.get("pr") is None:
        return f"{ASK}task/{issue}/{own.get('asked')}/{own.get('at')}"
    return f"{ASK}{own.get('pr')}/{own.get('head')}/{own.get('at')}"


def held_record(state, issue):
    """(the registered Task or else the existing pull request of this issue, whether it is a Task)."""
    task = state.get("tasks", {}).get(str(issue))
    return (task, True) if task else (state.get("migrationInventory", {}).get(str(issue)) or {}, False)


def owner_packet(state, issue, own, scope, why):
    """The Alert that puts a scope decision to the owner when the Governor could not make it."""
    files = ", ".join(scope["files"])
    if own.get("pr") is None:
        what = (f"Task #{issue} is stopped at {own.get('stage')}: its plan needs files beyond its recorded scope decision: "
                f"{files}. The Governor did not decide it ({why}). {GRANT_FILES} adds those files to the plan's scope decision "
                f"and the Task resumes at its plan. {AS_DEBT} keeps the scope, files the work in those files as backlog debt "
                f"and the Task resumes to deliver the criteria without them. {KEEP} leaves it parked with no team.")
    else:
        what = (f"PR #{own['pr']} of Task #{issue} is stopped on head {str(own['head'])[:12]}: its developer says the correction "
                f"is right and needs files outside the repair's scope: {files}. Finding: {scope.get('finding') or 'not written'}. "
                f"Reason: {scope.get('reason') or 'not written'}. The Governor did not decide it ({why}). {GRANT_FILES} adds "
                f"those files to this pull request's repair scope and development resumes. {AS_DEBT} keeps the scope, files "
                f"the named work as backlog debt and development resumes on what the scope can deliver. {KEEP} leaves it "
                "parked with no team.")
    return dict(project=state["project"], issue=issue, action=owner_action(own, issue), category="implementation", criteria=[],
                risk="unknown", options=[GRANT_FILES, AS_DEBT, KEEP], evidence=what,
                measurement=hashlib.sha256(what.encode()).hexdigest())


def ask_owner(cfg, store, state, issue, packet, result, *, queue=None):
    """Put a scope case the Governor did not decide to the owner as an Alert, and mark the stop as waiting on it.
    True when the owner is asked: the stop is then no defect hold. The same for a registered Task and for an
    existing pull request."""
    from .journal import Conflict
    scope = json.loads(packet["evidence"]).get("scopeRequest")
    # A hold for process repair is a refusal of the scope (the Task goes on without the files), not an undecided case.
    undecided = result.get("route") == "owner"
    if not scope or not scope.get("files") or not undecided:
        return False
    record, registered = held_record(state, issue)
    own = record.get("ownerDecision") or {}
    name = f"Task #{issue}" if registered else f"PR #{own.get('pr')} of Task #{issue}"
    why = " ".join(str(result.get("reason") or result.get("closure") or "it held the stop for process repair").split())[:300]
    if queue is None:
        from .alerts import queue_question as queue
    if queue(cfg, store, state["epoch"], owner_packet(state, issue, own, scope, why),
             dict(route="owner", reason=f"{name} needs a scope decision the Governor did not make")) is None:
        return False
    for _ in range(8):
        tip, live = store.read()
        check_epoch(live, state["epoch"])
        now, _ = held_record(live, issue)
        if now.get("ownerDecision") != own:
            return False
        now["ownerDecision"] = dict(own, ownerChoice=owner_action(own, issue), scopeAsked=dict(files=list(scope["files"]),
                                    finding=scope.get("finding"), reason=scope.get("reason")), noticed=True,
                                    reason=f"waits for the owner's scope decision: {', '.join(scope['files'])}")
        try:
            store.append(tip, live)
        except Conflict:
            continue
        print(f"{name}: the Governor did not decide its scope ({why}); the owner is asked in an Alert whether to grant "
              f"{', '.join(scope['files'])}", file=sys.stderr, flush=True)
        return True
    return False


def stale(state, rec, details):
    """A scope Alert is current only while the stop it names still waits on it."""
    if not details["action"].startswith(ASK):
        return False
    record, _ = held_record(state, rec["issue"])
    return (record.get("ownerDecision") or {}).get("ownerChoice") != details["action"]


def apply(state, rec, details, answer, *, clock=time.time):
    """Carry out the owner's answer to a scope Alert: grant the files, file the work as debt, or keep it held."""
    from .stop_rulings import DISMISS, GRANT_SCOPE, STOP, release_entry
    if not details["action"].startswith(ASK) or stale(state, rec, details) or answer not in details["options"]:
        return
    issue, now = rec["issue"], int(clock())
    record, registered = held_record(state, issue)
    own = record["ownerDecision"]
    asked = own["scopeAsked"]
    files = ", ".join(asked["files"])
    where = "the plan's scope decision" if registered else "this pull request's repair scope"
    row = dict(stage=STOP, case=details["action"], at=now, owner=True,
               **({} if registered else {"scopeCase": own["head"], "scopeFiles": sorted(asked["files"])}))
    if answer == GRANT_FILES and registered and own.get("scopeHandoff"):
        # A developer's referral on an approved plan: the grant returns the Task to its plan, which needs the plan
        # store. It is carried out in the next pass (scope_amendment.owner_grants).
        own["ownerGrant"] = dict(case=details["action"], statement=f"The product owner granted these files to {where}: {files}.")
        own.pop("ownerChoice", None)
        own["reason"] = f"the owner granted {files}; the grant is being recorded"
        rec["applied"] = True
        return
    if answer == GRANT_FILES:
        statement = f"The product owner granted these files to {where}: {files}."
        try:
            if registered:
                from .scope_amendment import widen_successor
                record.update(stage=own.get("resume", "plan"))
                try:
                    widen_successor(state, issue, asked["files"], statement, "Product owner answer " + details["action"], now,
                                    owner=details["action"])
                finally:
                    record.update(stage="owner-decision")
            else:
                grant(record, asked["files"], details["action"], now, limit=None)
            row.update(choice=GRANT_SCOPE, statement=statement)
        except Refused as error:
            row.update(reason=f"the scope could not be granted: {error}")
    elif answer == AS_DEBT:
        statement = (f"The product owner decided that the work in {files} is backlog debt. Deliver what the current file scope "
                     "can deliver and do not ask for these files again.")
        row.update(choice=DISMISS, statement=statement)
        record["ownerDebt"] = dict(case=details["action"], report=debt_report(issue, own.get("pr"), asked, statement))
    record.setdefault("governorRulings", []).append(row)
    if row.get("choice") and registered:
        from .owner_stop import resume
        from .stop_rulings import GRANT
        stage = own.get("resume", own["stage"])
        resume(state, issue, record, grant=GRANT)
        record.pop("slotResumed", None)
        record.update(slotWait=now, governorBinding=dict(issue=issue, stage=stage, receipt=own["asked"], case=row["case"],
                                                         criterion=(record.get("criteria") or ["the written criteria"])[0],
                                                         statement=row["statement"], at=now, kind=STOP))
    elif row.get("choice"):
        release_entry(state, issue, record, row, now)
    else:
        own.update(held=True, reason=f"the owner keeps it held: it needs {files} outside its file scope")
        own.pop("ownerChoice", None)
    rec["applied"] = True


def file_owner_debt(cfg, state, entry, issue):
    """File the debt an owner's answer named: the answer is applied without the evidence store, so it is saved here."""
    from pathlib import Path
    from .authority import canonical
    from .plans import save_bytes
    from .stop_rulings import SOURCE
    owed = entry.pop("ownerDebt")
    digest = save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"), canonical(owed["report"]))
    key = hashlib.sha256(canonical([issue, digest])).hexdigest()
    state.setdefault("incidentalFindings", {}).setdefault(
        key, dict(issue=issue, source=SOURCE + owed["case"], status="awaiting-architect", digest=digest))
    return key


def reopen(cfg, store, snapshot, enabled, *, write=None, clock=time.time, read=None, out=None, task_write=None):
    """Give a pull request held as a process defect its scope case when its last referral names files outside the
    scope and no case has yet offered to grant them: the Governor decides the scope, no new turn is spent."""
    from .owner_park import _write as _write_entry
    changed = False
    for key, task in snapshot.get("tasks", {}).items():
        if task.get("ownerDebt"):
            from .owner_stop import _write as _write_task
            def filed_task(state, live, key=key):
                file_owner_debt(cfg, state, live, int(key))
            changed = bool((task_write or _write_task)(store, snapshot, enabled, key, task, filed_task)) or changed
    for key, entry in snapshot.get("migrationInventory", {}).items():
        if entry.get("ownerDebt"):
            def filed(state, live, key=key):
                file_owner_debt(cfg, state, live, int(key))
            changed = bool((write or _write_entry)(store, snapshot, enabled, key, entry, filed)) or changed
            continue
        own = entry.get("ownerDecision") or {}
        if (not own.get("defect") or own.get("governor") != "stop" or key in snapshot.get("tasks", {})
                or key in snapshot.get("landedTasks", {}) or (own.get("pr"), own.get("head")) != (entry.get("pr"), entry.get("head"))):
            continue
        # One scope case for each set of files (scope_referral leaves out a set that had its decision), not one for
        # each head: a referral that asks for other files than those decided is a new decision.
        try:
            found = scope_referral(cfg, snapshot, int(key), entry, read=read)
        except (OSError, KeyError, TypeError, ValueError):
            found = None
        if not found:
            continue
        stopped = (f"its developer referred the correction as right and outside the file scope: it needs "
                   f"{', '.join(found['files'])}")
        fresh = dict({name: own[name] for name in ("pr", "head", "stage", "rejection") if name in own}, governor="stop",
                     stopped=stopped, reason=stopped + ", and the Governor decides the scope", at=int(clock()), noticed=True)

        def change(state, live, fresh=fresh):
            live["ownerDecision"] = fresh

        if (write or _write_entry)(store, snapshot, enabled, key, entry, change):
            changed = True
            (out or (lambda text: print(text, file=sys.stderr, flush=True)))(
                f"Existing PR #{own['pr']} (Task #{key}) hold reopened as a scope decision: the referral names "
                f"{', '.join(found['files'])} outside the repair scope")
    return changed
