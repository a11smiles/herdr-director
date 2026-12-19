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


def grant_handoff(cfg, state, issue, own, statement, source, now, *, text=None, verify=None, **who):
    """Record the plan scope decision the Governor granted for a refused developer handoff, as the lead's own
    command would have: the approved plan's criteria unchanged, its files and the granted ones. The Task is at
    `plan` for its successor afterwards."""
    from pathlib import Path
    from .broker import record_successor
    from .plans import extract_scope, read_plan
    task = state["tasks"][str(issue)]
    kept = own["scopeHandoff"]
    if len(task.get("scopeAmendments", [])) >= LIMIT:
        raise Refused(f"the plan scope of Task #{issue} was already widened {LIMIT} times")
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
        result, _ = broker.decide_successor(live, request)
        task = live["tasks"][str(issue)]
        if work:
            task["carriedWork"] = work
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


def draft_refusal(issue, extra):
    """The refusal of a successor draft whose Scope differs from the decision, with the command that admits it."""
    if not extra:
        return DRAFT_MARK + ": the draft's Scope must list exactly the files of the decision"
    return (DRAFT_MARK + ": the draft adds " + ", ".join(extra) + ". If the criteria need them, run "
            + command(issue, extra) + " and settle this draft again. That widens the recorded decision for this "
            "successor and keeps its review count; you decide it, not the Director. Otherwise keep the Scope to the "
            "recorded files")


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


def widen_successor(state, issue, added, reason, source, now, **who):
    """Replace the recorded decision of this successor by one that also admits `added`. The plan, its open turn and
    its review history stay as they are: the review count does not start again."""
    from .admission import resource_scope
    from .authority import canonical
    task = successor_task(state, issue)
    if not task:
        raise Refused("no successor plan of this Task waits on a plan scope decision")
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
