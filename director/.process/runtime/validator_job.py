"""One assessed, reviewed pull request for the process's own hosted-validator update.

The pull request the process opens to bring a project's hosted validator copies to the kit's (validator_update) is
a pull request like any other: it carries an assessed pr-metadata block and the reviews its lane and risk owe. The
process owes them itself, because the update has no tracked issue. This module keeps one journal job of kind
`validator-update` for each open update pull request head, and drives it with the machinery the project's other
process-authored change (the coaching job) uses, made generic over the job kind:

  published   the job exists (`ensure`, from the place sweep): identity is the pull request number and its head. A new
              head completes the old job as superseded and gets a new one; an unchanged head is never done twice. A
              description with no metadata block is given the measured one first (pr-metadata --write).
  security    the independent security review (reviewer_launch.run_task_security with job_kind="validator-update"),
              posted on the pull request: it is also the intermediate review the risk rules ask for at this lane.
  assessing   the registered architect's assessment of risk and confidence for the pull request's real diff
              (coaching_metadata.launch_metadata with kind="validator-update", stage validator-metadata), written into
              the description by the process with its Lane and Head lines and prose kept.
  complete    result "assessed"; or "faulted" after TRIES failed passes of one step (a process fault line names the
              step; nothing retries it), "blocked" when the security review has blocking findings, "superseded" or
              "closed" when the head moved or the pull request is gone.

"Author" of the diff: no model wrote it; the process built it from the kit's files. The reviewer therefore has to
differ from the project's development model, the strictest rule a Task's own diff meets, and the architect's
assessment identity is recorded as any assessor's is. Every turn is seatless: it runs beside the teams.

A step that fails waits RETRY seconds before its next try and is tried at most TRIES times; a wait for a free seat
or an owner direction is no failure. An architect turn that settles with no readable assessment (interrupted, idle,
refused, exhausted) is no failure either: it did not deliver, and a fresh turn is assigned, TRIES turns to a round;
when a round is spent the job says why and starts the next round after BACKOFF seconds, doubling to BACKOFF_LIMIT."""
import hashlib
import sys
import time
from pathlib import Path

from .dispatch import Refused

KIND = "validator-update"
EVERY = 120
TRIES = 2
RETRY = 300
BACKOFF = 60
BACKOFF_LIMIT = 1800


def slot_of(project, pr, head):
    return f"{project}/{KIND}/{pr}/{head}"


def lane_of(body):
    """The lane the description's first line gives, High when it gives none."""
    first = (body or "").split("\n", 1)[0].strip()
    lane = first[len("Lane:"):].strip() if first.startswith("Lane:") else ""
    return lane if lane in ("High", "Standard") else "High"


def receipt(slot, result):
    return hashlib.sha256(f"{slot}\0{result}".encode()).hexdigest()


def phase(job):
    """(phase, step) the place audit words for the update pull request this job owns."""
    if not job:
        return "assessing", None
    if job["state"] == "checking-publication":
        return ("assessing" if (job.get("securityReview") or {}).get("verdict") == "pass" else "reviewing"), None
    result = job.get("result")
    if result == "assessed":
        return "untrained", None
    if result in ("faulted", "blocked"):
        return "faulted", job.get("faultStep")
    return "assessing", None


def ensure(cfg, store, binding, seen, *, read=None, clock=time.time):
    """Keep one job for the open update pull request's head. A project that does not let the process open the update
    pull request (hosted validator setting off or unset) has none. Returns the job's slot, or None."""
    from . import validator_update
    from .journal import Conflict, waited
    if not validator_update.enabled(binding, cfg):
        return None
    tip, state = store.read()
    if not state or (state.get("owner") or {}).get("machine") != cfg["machine"] or state.get("project") != binding["slug"]:
        return None
    if "jobPr" not in seen or clock() - seen.get("jobAt", 0) >= EVERY:
        seen["jobAt"] = clock()
        if read is None:
            from .tracker import query as read
        found = validator_update.open_updates(binding, read, read(["api", "user"]))
        seen["jobPr"] = (found[0]["number"], found[0]["head"]["sha"], lane_of(found[0].get("body"))) if found else None
    target = seen["jobPr"]
    wanted = slot_of(binding["slug"], target[0], target[1]) if target else None
    for _ in waited():
        tip, state = store.read()
        jobs = state.setdefault("jobs", {})
        changed = False
        for slot, job in jobs.items():
            if job.get("job") == KIND and job["state"] != "complete" and slot != wanted:
                result = "superseded" if target else "closed"
                job.update(state="complete", result=result, receipt=receipt(slot, result))
                changed = True
        if wanted and wanted in jobs and _reopen(cfg, state, jobs[wanted]):
            changed = True
        if wanted and wanted not in jobs:
            jobs[wanted] = dict(job=KIND, slot=wanted, state="checking-publication", epoch=state["epoch"],
                                published=dict(pr=target[0], head=target[1]), lane=target[2], tries={})
            changed = True
        if changed:
            try:
                store.append(tip, state)
            except Conflict:
                continue
        break
    words, step = phase(jobs.get(wanted)) if wanted else (None, None)
    if wanted:
        seen["jobPhase"] = dict(pr=target[0], head=target[1], phase=words, step=step)
    else:
        seen.pop("jobPhase", None)
    return wanted


def _reopen(cfg, state, job):
    """Reopen a job an earlier version ended as faulted at its metadata step when the turn it gave up on never delivered:
    such a job was not at fault, so its turns continue (in rounds, with a growing wait)."""
    from .coaching_metadata import delivered_assessment
    if job.get("job") != KIND or job.get("state") != "complete" or job.get("result") != "faulted" \
            or job.get("faultStep") != "metadata":
        return False
    action = state["actions"].get(job.get("metadataAction"))
    if not action or action.get("status") != "settled" or not cfg.get("witness") \
            or delivered_assessment(Path(cfg["witness"]).with_suffix(".coaching-evidence"), action) is not None:
        return False
    for key in ("result", "faultStep", "receipt"):
        job.pop(key, None)
    job.update(state="checking-publication", tries=dict(job.get("tries") or {}, metadata=0))
    return True


def fail(store, slot, step, error, clock, say):
    """Count one failed pass of `step`: wait RETRY seconds, and at TRIES end the job with a process fault line."""
    from .journal import Conflict, waited
    from .seat_yield import fault
    words = f"{fault(error)} {' '.join(str(error).split())[:200]}"
    for _ in waited():
        tip, state = store.read()
        job = (state or {}).get("jobs", {}).get(slot)
        if not job or job["state"] != "checking-publication":
            return
        tries = dict(job.get("tries") or {})
        tries[step] = tries.get(step, 0) + 1
        if tries[step] >= TRIES:
            job.update(state="complete", result="faulted", faultStep=step, tries=tries, receipt=receipt(slot, "faulted"))
            say(f"Process fault: validator update PR #{job['published']['pr']}: its {step} step failed {tries[step]} times, "
                f"so it is not tried again for this head: {words}")
        else:
            job.update(tries=tries, retryAt=int(clock()) + RETRY)
        try:
            store.append(tip, state)
        except Conflict:
            continue
        return


def advance(director, slot, enabled, *, clock=time.time, say=None):
    """One bounded turn of the job in `slot`."""
    from .admission import LaunchHeld
    from .broker import CapacityFull
    from .journal import Conflict
    say = say or (lambda text: print(text, file=sys.stderr, flush=True))
    cfg, store = director.cfg, director.store
    tip, state = store.read()
    job = ((state or {}).get("jobs") or {}).get(slot)
    if (not job or job.get("job") != KIND or job["state"] != "checking-publication" or not enabled()
            or (state.get("owner") or {}).get("machine") != cfg["machine"] or state.get("project") != cfg["project"]
            or job.get("retryAt", 0) > clock()):
        return
    step = ["published"]
    try:
        turn(director, slot, tip, state, job, enabled, step, say, clock)
    except (LaunchHeld, CapacityFull, Conflict):
        return
    except Exception as error:
        fail(store, slot, step[0], error, clock, say)


def turn(director, slot, tip, state, job, enabled, step, say, clock=time.time):
    from .coaching_metadata import delivered_assessment, has_assessment, launch_metadata, verify_metadata
    from .config import project_binding
    from .journal import Conflict
    from .metadata_correction import merge_correction, split_block
    from .plans import read_plan, save_bytes
    from .pull_review import _read_metadata, inspect_pull, refresh_attribution, review_checkout, review_patch, stale_domains
    from .review_coverage import from_evidence
    from .reviewer_launch import run_task_security
    from .task_publication import update_description
    from .train_source import git
    import json
    cfg, store = director.cfg, director.store
    pr, head = job["published"]["pr"], job["published"]["head"]

    def fence():
        _, live = store.read()
        if (not enabled() or live["epoch"] != state["epoch"] or live["owner"] != state["owner"]
                or live["jobs"][slot] != job):
            raise Refused("the validator update job lost its assignment")

    def record(**changes):
        fence()
        job.update(changes)
        try:
            store.append(tip, state)
        except Conflict:
            return False
        return True

    binding = project_binding(cfg["worktree"])
    if binding["slug"] != cfg["project"]:
        raise Refused("the validator update job requires the registered repository")
    archive = Path(cfg["witness"]).with_suffix(".coaching-evidence")
    storage = Path(cfg["witness"]).with_suffix(".pr-evidence")

    def read_pull():
        pull = inspect_pull(binding, pr, head, include_body=True)
        if pull["state"] != "OPEN" or pull["base"] != binding["branch"]:
            raise Refused("the validator update pull request changed destination or closed")
        return pull

    with review_checkout(binding) as source:
        pull = read_pull()
        measure = lambda: _read_metadata(source, pr, head)
        if "<!-- pr-metadata:" not in (pull["body"] or ""):
            # A pull request opened with prose only is given the measured block, as any process pull request has.
            fence()
            refresh_attribution(source, pr, head, derived_domains=True)
            pull = read_pull()
        observed = measure()
        if observed.get("malformed"):
            raise Refused("the validator update pull request's metadata block is malformed")
        if not observed["current"] or stale_domains(observed):
            fence()
            refresh_attribution(source, pr, head, derived_domains=stale_domains(observed))
            observed = measure()
            if not observed["current"]:
                raise Refused("the validator update pull request lacks current attribution")
            pull = read_pull()
        step[0] = "security"
        security = job.get("securityReview")
        stands = bool(security) and security.get("verdict") == "pass" and from_evidence(observed["evidence"])
        if (not security or security.get("head") != head
                or (not stands and (not security.get("base") or security["base"] != pull.get("baseOid")))):
            result = run_task_security(cfg, store, director.broker.capacity, enabled, binding, state, None, storage, fence,
                                       coaching_slot=slot, job_kind=KIND, turn_limit=TRIES)
            if not result:
                return
            review = result["securityReview"]
            if review["verdict"] != "pass":
                record(state="complete", result="blocked", faultStep="security", securityReview=review,
                       receipt=receipt(slot, "blocked"))
                say(f"Process fault: validator update PR #{pr}: its security review found blocking issues in the kit's own "
                    "files: the finding needs a kit fix, and the pull request is not assessed")
                return
            record(securityReview=review)
            return
        if security["verdict"] != "pass" or observed["evidence"]["risk"]["intermediate"]["verdict"] != "passed":
            raise Refused("the validator update pull request requires its security review to stand at its head")
        step[0] = "metadata"
        if observed["evidence"]["risk"].get("securityReview") == "completed":
            def security_record(body):
                return json.loads(split_block(body)[1])["assessments"]["risk"].get("securityReview")
            if security_record(pull["body"]) != "completed":
                fence()
                refresh_attribution(source, pr, head, derived_security=True)
                observed = measure()
                pull = read_pull()
                if security_record(pull["body"]) != "completed" or not observed["current"]:
                    raise Refused("the validator update metadata did not record the verified security review")
        action_id = job.get("metadataAction")
        rounds = job.get("metadataRounds", 0)
        if not action_id:
            spent = state["stages"].get(slot + "/metadata", [])
            if len(spent) >= TRIES * (rounds + 1):
                # Every turn of this round ended without an assessment: say why, and try a new round after a wait.
                wait = min(BACKOFF_LIMIT, BACKOFF * 2 ** rounds)
                why = ", ".join(job.get("undelivered") or ["unknown"])
                record(metadataRounds=rounds + 1, undelivered=[], retryAt=int(clock()) + wait)
                say(f"Process fault: validator update PR #{pr}: {len(spent) - TRIES * rounds} assessment turns ended without "
                    f"an assessment: {why}; a new round of turns follows in {wait} s")
                return
            base = git(source["root"], "rev-parse", "HEAD")
            patch = review_patch(source["root"], pr, head, base, None, lambda raw: save_bytes(archive, raw))
            text = read_plan(archive, patch["sha256"]).decode(errors="replace")
            launch_metadata(director, binding, slot, state, pull, observed, archive, text, fence, enabled,
                            kind=KIND, limit=TRIES * (rounds + 1))
            return
        action = state["actions"][action_id]
        if action["status"] != "settled":
            return
        delivered = delivered_assessment(archive, action)
        if delivered is None:
            # An interrupted, idle, refused or exhausted turn settles with no assessment: it did not deliver. The next
            # pass assigns a fresh turn, as many as the round allows.
            changes = dict(metadataAction=None, undelivered=list(job.get("undelivered") or []) + [str(action.get("disposition"))])
            if (job.get("tries") or {}).get("metadata"):
                changes["tries"] = dict(job["tries"], metadata=0)
            record(**changes)
            return
        packet, report = delivered
        proposed = verify_metadata(packet, action, report, action["disposition"])
        if not job.get("appliedMetadata"):
            step[0] = "apply"
            revised = merge_correction(pull["body"], packet["body"], proposed)
            if revised != pull["body"]:
                fence()
                update_description(binding, pr, revised)
            if read_pull()["body"] != revised:
                raise Refused("the validator update metadata differs after it was written")
            record(appliedMetadata=action["assessment"])
            return
        step[0] = "apply"
        if not has_assessment(pull["body"], packet, report) or not observed["valid"] or not observed["current"]:
            raise Refused("the assessed metadata is not valid yet: " + " ".join(str(observed["validationReport"]).split())[:160])
        record(state="complete", result="assessed", metadataHead=head, receipt=receipt(slot, "assessed"))
