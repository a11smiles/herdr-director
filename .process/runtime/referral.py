"""Read why a developer referred its turn and route it by that reason, not by another turn.

A developer settles referred-to-owner when a correction is right and cannot be made inside its file scope. Told
only "do not refer again", the next turn can do nothing else. The referral therefore carries a class: `scope` with
the files the correction needs, `product` with the question, or `other`. A scope referral becomes a decision in the
same pass: the Governor case of the stop offers granting those files first, says plainly that no turn can correct it
inside the current scope, and does not offer more turns. Nothing is widened on the developer's word alone.

A registered Task has a lead who owns its plan scope. Its developer's scope referral is therefore refused as the plan
scope refusal the lead already decides with amend-plan-scope, and reaches the Governor only when the lead kept the
plan. A product referral gives the Governor case the developer's question in its own words."""
import json
import re
import sys
import time

from .dispatch import Refused

FILE = "referral.json"
CLASSES = ("scope", "product", "other")
LIMIT = 2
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


def clean(names, scope=()):
    """The relative file paths among `names` that the scope does not already cover, in order, bounded."""
    found = []
    for name in names if isinstance(names, list) else []:
        if (isinstance(name, str) and 0 < len(name) <= 300 and not name.startswith(("/", "-")) and ".." not in name.split("/")
                and "\n" not in name and name not in found and not covered(name, scope)):
            found.append(name)
    return found[:MAX_FILES]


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
    if not last or len(entry.get("scopeGrants", [])) >= LIMIT:
        return None
    said = (read or written)(cfg, last["id"])
    if said is None:
        return None
    found = classify(said, [*repair_scope(last), *granted(entry)])
    return dict(found, turn=last["id"]) if found["class"] == "scope" else None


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
            or task.get("approvedPlan") != action.get("plan") or len(task.get("scopeAmendments", [])) >= widened):
        return
    said = (read or written)(cfg, action["id"])
    found = classify(said, (task.get("resources") or {}).get("files") or []) if said is not None else None
    if found and found["class"] == "scope":
        raise Refused(LEAD_DECIDES + MARK + ", ".join(found["files"][:10]))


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


def grant(entry, files, case, now):
    if len(entry.get("scopeGrants", [])) >= LIMIT:
        raise Refused(f"the repair scope of this pull request was already widened {LIMIT} times")
    entry.setdefault("scopeGrants", []).append(dict(files=list(files), case=case, at=now))


def debt_report(issue, pr, found, statement):
    """The backlog observation of work a scope referral named that a ruling left outside this pull request."""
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


def reopen(cfg, store, snapshot, enabled, *, write=None, clock=time.time, read=None, out=None):
    """Give a pull request held as a process defect its scope case when its last referral names files outside the
    scope and no case has yet offered to grant them: the Governor decides the scope, no new turn is spent."""
    from .owner_park import _write as _write_entry
    changed = False
    for key, entry in snapshot.get("migrationInventory", {}).items():
        own = entry.get("ownerDecision") or {}
        if (not own.get("defect") or own.get("governor") != "stop" or key in snapshot.get("tasks", {})
                or key in snapshot.get("landedTasks", {}) or (own.get("pr"), own.get("head")) != (entry.get("pr"), entry.get("head"))
                or any(row.get("scopeCase") == own.get("head") for row in entry.get("governorRulings", []))):
            continue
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
