"""Prepare private, project-owned evidence for one scheduled performance review."""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re

from .authority import canonical
from .dispatch import Refused, check_epoch
from .journal import Conflict, turns
from .plans import read_plan, save_bytes


COUNTERS = {"entries","toolCalls","messages","queued","answers","denials","failedTools"}


def verify_events(raw, harness):
    """Only bounded metrics may leave an isolated worker under its signed receipt."""
    data = json.loads(raw)
    def count(value):
        return type(value) is int and 0 <= value < 2**53
    if (not isinstance(data, dict) or set(data) != {"harness","unread","sessions"}
            or harness not in {"claude","codex","copilot"} or data["harness"] != harness
            or not count(data["unread"]) or not isinstance(data["sessions"], list)):
        raise Refused("invalid coaching source inventory")
    seen = set()
    for session in data["sessions"]:
        if (not isinstance(session, dict) or set(session) != {"source","nested","unread","rows"}
                or not isinstance(session["source"],str) or not re.fullmatch("[0-9a-f]{64}",session["source"])
                or session["source"] in seen or type(session["nested"]) is not bool
                or not count(session["unread"]) or not isinstance(session["rows"],list)):
            raise Refused("invalid coaching session inventory")
        seen.add(session["source"])
        last = -1
        for row in session["rows"]:
            if (not isinstance(row,list) or len(row)!=2 or not count(row[0]) or row[0]<=last
                    or not isinstance(row[1],dict) or set(row[1])!=COUNTERS
                    or not all(count(value) for value in row[1].values()) or not row[1]["entries"]):
                raise Refused("invalid coaching session counters")
            last = row[0]
    return data


def window_events(data,start,end):
    sessions = []
    for session in data["sessions"]:
        totals = {key:0 for key in sorted(COUNTERS)}
        first, last = None, None
        for stamp,counts in session["rows"]:
            if start <= stamp < end:
                if first is None:
                    first = stamp
                last = stamp
                for key in totals:
                    totals[key] += counts[key]
        if totals["entries"] or session["unread"]:
            sessions.append(dict(source=session["source"],nested=session["nested"],unread=session["unread"],
                                 first=first,last=last,**totals))
    return dict(harness=data["harness"],unread=data["unread"],sourcesScanned=len(data["sessions"]),sessions=sessions)


def captured_window(archive,snapshots,start,end):
    stage = "settle" if "settle" in snapshots else "ack"
    latest = json.loads(read_plan(archive,snapshots[stage]))
    changed = False
    if stage=="settle" and "ack" in snapshots:
        earlier = json.loads(read_plan(archive,snapshots["ack"]))
        if earlier["harness"] != latest["harness"]:
            raise Refused("coaching snapshots name different harnesses for the same worker")
        sessions = {session["source"]:session for session in latest["sessions"]}
        for before in earlier["sessions"]:
            relevant = [(t,counts) for t,counts in before["rows"] if start <= t < end]
            if not relevant and not before["unread"]:
                continue
            after = sessions.get(before["source"])
            if after is None:
                sessions[before["source"]] = before
                changed = True
                continue
            rows = dict(after["rows"])
            for stamp,prior in relevant:
                current = rows.get(stamp)
                if current is None:
                    rows[stamp] = prior
                    changed = True
                elif any(prior[key]>current[key] for key in COUNTERS):
                    # A rewritten second has only a measured lower bound for each counter.
                    rows[stamp] = {key:max(prior[key],current[key]) for key in COUNTERS}
                    changed = True
            after["rows"] = sorted(rows.items())
        latest["sessions"] = [sessions[key] for key in sorted(sessions)]
    logs = dict(snapshot=stage,**window_events(latest,start,end))
    if changed:
        logs["countsAreLowerBounds"] = True
    return logs


def prepare_window(cfg, store, epoch, slot):
    prefix = cfg["project"] + "/coaching/"
    if not slot.startswith(prefix):
        raise Refused("coaching slot belongs to a different project")
    instant = datetime.fromisoformat(slot[len(prefix):])
    if instant.utcoffset() != timedelta(0):
        raise Refused("coaching slot requires its UTC schedule instant")
    end = int(instant.timestamp())
    for _ in turns(store, 8):
        tip, state = store.read()
        check_epoch(state, epoch)
        if state["project"] != cfg["project"] or (state.get("owner") or {}).get("machine") != cfg["machine"]:
            raise Refused("coaching requires the registered project owner")
        jobs = state.setdefault("jobs", {})
        if slot in jobs:
            return jobs[slot]
        prior = [job for job in jobs.values() if job["job"] == "coaching"]
        if any(job["state"] != "complete" for job in prior):
            raise Refused("previous coaching review still owns its window")
        last = max(prior, key=lambda job: job["end"], default=None)
        start = last["end"] if last else end - 86400
        if start >= end:
            raise Refused("coaching slot precedes the last reviewed window")
        actions = []
        for receipt, action in sorted(state["actions"].items()):
            reserved = action.get("reservedAt")
            settled = action.get("settledAt")
            if reserved is not None and reserved >= end or settled is not None and settled < start:
                continue
            fields = ("stage","issue","terminal","reservedAt","acknowledgedAt","settledAt","disposition")
            source = dict(receipt=receipt, **{k: action[k] for k in fields if k in action})
            if action.get("coachingRole"):
                source["role"] = action["coachingRole"]
            snapshots = action.get("coachingSnapshots",{})
            if snapshots:
                archive = Path(cfg["witness"]).with_suffix(".coaching-evidence")
                source["logs"] = captured_window(archive,snapshots,start,end)
            begin = max(start, reserved if reserved is not None else start)
            stop = min(end, settled if settled is not None else end)
            logs = source.get("logs",{})
            if not logs.get("sourcesScanned") or logs["unread"] or any(s["unread"] for s in logs["sessions"]):
                source["unverifiedSpan"] = dict(start=begin,end=stop,reason="missing-or-unread-log")
            elif logs.get("countsAreLowerBounds"):
                source["unverifiedSpan"] = dict(start=begin,end=stop,reason="log-changed-between-snapshots")
            elif logs["snapshot"] == "ack":
                after_ack = max(begin, action.get("acknowledgedAt",begin))
                if after_ack < stop:
                    source["unverifiedSpan"] = dict(start=after_ack,end=stop,reason="after-acknowledgment")
            actions.append(source)
        packet = dict(project=state["project"], slot=slot, start=start, end=end, actions=actions,
                      previousReport=last["receipt"] if last else None)
        coaching = cfg.get("instructionSources",{}).get("rules",{}).get("coaching",{}).get("value",{})
        if "maxInstructionEdits" in coaching:
            packet["delivery"] = coaching
        evidence = save_bytes(Path(cfg["witness"]).with_suffix(".coaching-evidence"), canonical(packet))
        record = dict(job="coaching", slot=slot, state="reserved", epoch=epoch,
                      start=start, end=end, evidence=evidence)
        if "delivery" in packet:
            record["deliveryRequired"] = True
        jobs[slot] = record
        try:
            store.append(tip,state)
            return record
        except Conflict:
            continue
    raise Conflict("coaching window changed during evidence collection")


def admit_coach(state, issue, stage, cause, epoch, *, slot, evidence, head, capacity):
    from .broker import require_capacity
    from .directions import require_released
    check_epoch(state,epoch)
    job = state.get("jobs",{}).get(slot,{})
    if (issue is not None or stage != "coaching" or cause != slot or job.get("job") != stage
            or job.get("state") not in {"reserved","correction-required"} or job.get("evidence") != evidence):
        raise Refused("coach requires the pending project window and its exact evidence")
    require_released(state,None,stage)
    correcting = job["state"]=="correction-required"
    if job.get("action") and not correcting:
        return state["actions"][job["action"]]
    attempts = state["stages"].setdefault(slot,[])
    if len(attempts)>=5:
        raise Refused("coaching writer has reached its five-turn limit")
    identity = [state["project"],slot,evidence]
    if correcting:
        prior = state["actions"][job["action"]]
        feedback = job.get("correctionEvidence") or job.get("qaAssessment")
        if prior["inputHead"]!=head or prior["status"]!="settled" or not feedback:
            raise Refused("coach correction requires the reviewed base and independent findings")
        identity.extend([prior["id"],feedback])
    require_capacity(state,capacity)
    receipt = hashlib.sha256(canonical(identity)).hexdigest()
    row = dict(id=receipt, epoch=epoch, issue=None, stage=stage, cause=cause, ordinal=len(attempts)+1,
               status="reserved", evidence=evidence, inputHead=head)
    if correcting:
        row.update(feedback=feedback,previousWriter=prior["id"])
        if job.get("securityRechecks"):
            row["previousFiles"] = job["publishedFiles"]
        if job.get("correctedTree"):
            row["expectedTree"] = job["correctedTree"]
        job["state"] = "reserved"
        job.pop("qaAction",None)
    state["actions"][receipt] = row
    attempts.append(receipt)
    job["action"] = receipt
    return row


def launch_window(director, slot, job, timers_enabled):
    from .config import project_binding
    from .effects import deliver
    from .harness import launch_argv
    from .plans import read_plan
    from .pull_review import review_checkout
    from .reviewer_launch import send_reviewer
    from .train_source import git
    cfg = director.cfg
    spec = cfg["targets"]["coaching"]
    binding = project_binding(cfg["worktree"])
    if binding["slug"] != cfg["project"]:
        raise Refused("coaching source belongs to another project")
    def enabled():
        return director.enabled() and timers_enabled()
    if not enabled():
        return
    archive = Path(cfg["witness"]).with_suffix(".coaching-evidence")
    data = read_plan(archive,job["evidence"])
    packet = json.loads(data)
    if (packet["project"],packet["slot"]) != (cfg["project"],slot):
        raise Refused("coaching evidence belongs to another project window")
    brief = """Read guidance/roles/performance-coach.md, guidance/skill-team-performance-review.md,
the project's team-performance-review skill and its previous coaching changelog. When packet.previousReport
is present, read previous-report.json from this grant for the prior verified findings. Acknowledge with
/run/process-grant/process-worker ack. The signed packet records the window and available action
receipts. Account for every one. Record missing logs explicitly. Submit a private JSON assessment
with slot, evidence (from assignment-evidence.json), sources (one per action in packet order, each
with receipt, coverage and observation), findings (each with source, role, observation and correction),
and summary. For actions with logs, use worker-log-counts coverage. Use receipt-only for other actions.
Log counts cover timestamped entries through acknowledgment or settlement as indicated by snapshot.
Identify unread sources and gaps after the snapshot. When countsAreLowerBounds is true, the logs
changed between receipts. Report those counts as lower bounds. Cite verified material only.
Submit with process-worker settle approved /tmp/report.json."""
    if "delivery" in packet:
        brief += """ The project requires a coaching change. Prepare the proposed edits in scratch space.
Include delivery in the signed report with patch (a unified Git diff relative to the assigned checkout)
and files (its sorted project-relative paths). Include the dated changelog entry for this window,
including skipped windows. Follow the project's paired instruction, archive and evidence rules.
The broker checks the patch against the assigned head before it can go to independent QA."""
    correcting = job["state"]=="correction-required"
    if correcting:
        brief += """ Read previous-proposal.json and qa-findings.json. Correct the cited findings
at the assigned base. Record each correction in the changelog. Submit the full replacement patch."""
    command = launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
    with review_checkout(binding) as source:
        head = git(source["root"],"rev-parse","HEAD")
        if correcting:
            _,current = director.store.read()
            head = current["actions"][job["action"]]["inputHead"]
        def admit(state,*args):
            if not enabled() or state["owner"]["machine"] != cfg["machine"]:
                raise Refused("coach delivery requires current ownership and enabled timers")
            if correcting and any(state["jobs"][slot].get(k)!=job.get(k) for k in ("qaAssessment","correctionEvidence")):
                raise Refused("the coaching feedback changed before dispatch")
            row = admit_coach(state,*args,slot=slot,evidence=job["evidence"],head=head,capacity=director.broker.capacity)
            row.setdefault("target",{key:spec[key] for key in ("role","harness","model") if key in spec})
            return row
        files = {"packet.json":data,"assignment-evidence.json":canonical({"evidence":job["evidence"]})}
        if correcting:
            files["previous-proposal.json"] = read_plan(archive,job["assessment"])
            files["qa-findings.json"] = read_plan(archive,job.get("correctionEvidence") or job["qaAssessment"])
        if packet["previousReport"]:
            files["previous-report.json"] = read_plan(archive,packet["previousReport"])
        def send(action):
            return send_reviewer(cfg,director.store,enabled,source,head,spec,command,files,action,writable=False)
        _,state = director.store.read()
        return deliver(director.store,None,"coaching",slot,state["epoch"],send,admit=admit)


def verify_report(packet, action, report, outcome, *, repository=None):
    keys = {"slot","evidence","sources","findings","summary"}
    if "delivery" in packet:
        keys.add("delivery")
    if (outcome != "approved" or not isinstance(report,dict) or
            set(report) != keys or
            report["slot"] != packet["slot"] or report["slot"] != action["cause"] or
            report["evidence"] != action["evidence"]):
        raise Refused("coaching assessment requires its exact project window")
    def written(value):
        return isinstance(value,str) and 0 < len(value.strip()) <= 4000
    sources = report["sources"]
    expected = [row["receipt"] for row in packet["actions"]]
    if (not written(report["summary"]) or not isinstance(sources,list) or len(sources) != len(expected)
            or not isinstance(report["findings"],list)):
        raise Refused("coaching report requires a summary and complete source inventory")
    for row, source in zip(sources,packet["actions"]):
        coverage = "worker-log-counts" if "logs" in source else "receipt-only"
        if (not isinstance(row,dict) or set(row) != {"receipt","coverage","observation"}
                or row["receipt"] != source["receipt"] or row["coverage"] != coverage or not written(row["observation"])):
            raise Refused("coach must identify available evidence for each receipt")
    for row in report["findings"]:
        if (not isinstance(row,dict) or set(row) != {"source","role","observation","correction"}
                or row["source"] not in expected or not all(written(row[k]) for k in ("role","observation","correction"))):
            raise Refused("coaching finding needs a source, responsible role and observable correction")
    if "delivery" in packet:
        from .coaching_changes import inspect_changes
        proposal = report["delivery"]
        if repository is None or not isinstance(proposal,dict) or set(proposal)!={"patch","files"}:
            raise Refused("signed coaching delivery requires the proposed patch and changed paths")
        measured = inspect_changes(repository,action["inputHead"],proposal["patch"],policy=packet["delivery"])
        if proposal["files"]!=measured["files"]:
            raise Refused("coaching file list differs from the proposed changes")
        if action.get("previousFiles") and measured["files"]!=action["previousFiles"]:
            raise Refused("a published coaching correction must address the originally reviewed files")
        if action.get("expectedTree") and measured["tree"]!=action["expectedTree"]:
            raise Refused("coaching correction differs from the tree approved by QA")
        return measured


def launch_coaching_qa(director,slot,job,timers_enabled):
    from .broker import require_capacity
    from .config import project_binding
    from .directions import require_released
    from .effects import deliver
    from .harness import launch_argv
    from .pull_review import review_checkout
    from .reviewer_launch import send_reviewer
    cfg = director.cfg
    archive = Path(cfg["witness"]).with_suffix(".coaching-evidence")
    def enabled():
        return director.enabled() and timers_enabled()
    if not enabled():
        return
    _,state = director.store.read()
    writer = state["actions"][job["action"]]
    report = json.loads(read_plan(archive,job["assessment"]))
    proposal = report["delivery"]
    packet = dict(slot=slot,writer=writer["id"],assessment=job["assessment"],base=writer["inputHead"],
                  files=proposal["files"],coachingOnly=job["coachingOnly"],lane=job.get("lane","High"),summary=report["summary"])
    if job.get("reviewedTree"):
        packet["tree"] = job["reviewedTree"]
    evidence = save_bytes(archive,canonical(packet))
    def admit(current,issue,stage,cause,epoch):
        check_epoch(current,epoch)
        if (not enabled() or current["owner"]["machine"]!=cfg["machine"] or current["project"]!=cfg["project"]
                or issue is not None or stage!="coaching-qa" or cause!=slot):
            raise Refused("coaching QA requires its owning Director and scheduled window")
        current_job = current["jobs"][slot]
        if current_job.get("assessment")!=job["assessment"] or current_job["state"]!="awaiting-qa":
            raise Refused("coaching QA requires its current signed writer assessment")
        require_released(current,None,stage)
        if current_job.get("qaAction"):
            return current["actions"][current_job["qaAction"]]
        require_capacity(current,director.broker.capacity)
        key = slot+"/qa"
        attempts = current["stages"].setdefault(key,[])
        if len(attempts)>=5:
            raise Refused("coaching QA budget exhausted")
        receipt = hashlib.sha256(canonical([current["project"],key,evidence])).hexdigest()
        row = dict(id=receipt,epoch=epoch,issue=None,stage=stage,cause=slot,ordinal=len(attempts)+1,
                   status="reserved",evidence=evidence,inputHead=packet["base"])
        attempts.append(receipt)
        current["actions"][receipt] = row
        current_job["qaAction"] = receipt
        return row
    spec = cfg["targets"]["qa"]
    brief = """Acknowledge the independent coaching QA assignment. Read packet.json and changes.patch.
Review exactly this patch at its assigned base against the project's team-performance-review skill and
coaching QA lane. Apply the patch in scratch space for checks. Record the assessment as JSON with slot,
assessment (the writer's digest), checks (observations), and findings (each with path, kind, and correction).
Kinds are wording, counts, times, revert, or substantive. A Standard-lane coaching-only change with exclusively clerical
fixes gets one pass. For this disposition include correctedPatch, the full corrected unified diff from the
assigned base, including the changelog entry for each fix. Independent review of agent or skill edits
must pass at their final head. Submit process-worker settle approved or revision-required with the JSON file."""
    command = launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
    files = {"packet.json":canonical(packet),"changes.patch":proposal["patch"].encode()}
    binding = project_binding(cfg["worktree"])
    if binding["slug"]!=cfg["project"]:
        raise Refused("coaching QA source belongs to a different project")
    with review_checkout(binding) as source:
        return deliver(director.store,None,"coaching-qa",slot,state["epoch"],
                       lambda action:send_reviewer(cfg,director.store,enabled,source,packet["base"],spec,command,files,action,
                                                   writable=False),admit=admit)


def verify_coaching_qa(packet,action,report,outcome,*,repository=None):
    fields = {"slot","assessment","checks","findings"}
    if (not isinstance(report,dict) or set(report) not in (fields,fields|{"correctedPatch"})
            or report["slot"]!=packet["slot"] or packet["slot"]!=action["cause"]
            or report["assessment"]!=packet["assessment"] or action["inputHead"]!=packet["base"]
            or not isinstance(report["checks"],list) or not report["checks"]
            or not all(isinstance(check,str) and check.strip() for check in report["checks"])
            or not isinstance(report["findings"],list)):
        raise Refused("coaching QA needs observations for the assigned patch")
    for row in report["findings"]:
        if (not isinstance(row,dict) or set(row)!={"path","kind","correction"} or row["path"] not in packet["files"]
                or row["kind"] not in {"wording","counts","times","revert","substantive"}
                or not isinstance(row["correction"],str) or not row["correction"].strip()):
            raise Refused("coaching QA finding needs its changed path and a specific correction")
    needs_review = bool(report["findings"]) and (packet.get("lane")!="Standard" or not packet["coachingOnly"] or
                     any(row["kind"]=="substantive" for row in report["findings"]))
    if outcome!=("revision-required" if needs_review else "approved"):
        raise Refused("coaching QA disposition differs from its findings")
    if report["findings"] and not needs_review:
        from .coaching_changes import inspect_changes
        if repository is None or not report.get("correctedPatch"):
            raise Refused("one-pass QA must approve the exact corrected patch")
        corrected = inspect_changes(repository,action["inputHead"],report["correctedPatch"])
        if corrected["files"]!=packet["files"] or not corrected["coachingOnly"] or corrected["tree"]==packet.get("tree"):
            raise Refused("one-pass QA corrections must amend the assigned coaching changes")
        return dict(hasFindings=True,correctedTree=corrected["tree"])
    if "correctedPatch" in report:
        raise Refused("only clerical findings use a one-pass correction patch")
    return dict(hasFindings=bool(report["findings"]))


def director_report(cfg,store,owner,receipt,*,acknowledge=False):
    """Keep a report pending through lost reads until its Director acknowledges delivery."""
    from .plans import read_plan
    for _ in range(8):
        tip,state = store.read()
        check_epoch(state,state["epoch"])
        if state["owner"] != owner or owner["machine"] != cfg["machine"] or state["project"] != cfg["project"]:
            raise Refused("coaching report requires the owning Director")
        action = state["actions"].get(receipt,{})
        if action.get("stage") != "coaching" or action.get("disposition") != "approved":
            raise Refused("coaching report requires a verified assessment")
        job = state["jobs"][action["cause"]]
        if (job.get("action") != receipt or job.get("assessment") != action["assessment"]
                or job["state"] not in {"assessed","complete"}):
            raise Refused("coaching report differs from its assigned window")
        report = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".coaching-evidence"),job["assessment"]))
        if not acknowledge:
            if "published" in job:
                report["published"] = job["published"]
            return report
        if job["state"] == "complete":
            return dict(receipt=job["receipt"],state="complete")
        job.update(state="complete",receipt=job["assessment"],deliveredTo=owner,deliveredEpoch=state["epoch"])
        try:
            store.append(tip,state)
            return dict(receipt=job["receipt"],state="complete")
        except Conflict:
            continue
    raise Conflict("coaching handoff ownership changed")
