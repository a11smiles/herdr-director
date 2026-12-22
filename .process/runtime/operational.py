"""Carry a Task whose approved plan changes no repository file.

Some criteria are met and checked outside the repository: a setting on the host, a live environment. No worker can
reach those, and no turn of development, review or publication has anything to work on. Such a plan says so on the one
line of its `## Scope`, and the plan reviewer decides whether that is true. Once approved, the Task is never started:
it gives its seat up and one Alert tells its owner exactly what to check by hand. "Verified: criteria met" records the
answer as the Task's verification evidence and closes it in the process with no pull request. Any other answer
returns it to planning with the owner's words. The process never sets Done."""
import hashlib
import json
import sys
import time
from pathlib import Path

from .authority import canonical
from .dispatch import Refused,check_epoch
from .journal import Conflict
from .seat_yield import fault

VERIFIED,NOT_MET="Verified: criteria met","Not met"
PREFIX="owner-verify/"
MARK="<!-- process-owner-verify receipt=%s -->"
REASON="verify by hand: its approved plan changes no repository file"
DELIVERED="verify by hand: its team delivered no change, so there is no pull request to open"
DRAFT_NOTE=(" When no criterion can be met or checked by a change to a repository file or by a worker without network "
            "access, write `No repository change: <reason>` as the only line of ## Scope instead of paths. Such a plan "
            "carries a process-probes block (worker.md) whose entry and actions are the exact commands the product owner "
            "runs by hand, with the place to run them in environments and the result to expect in postcondition: the "
            "owner verifies the Task from that, and nothing is developed or published. Such a plan names no development, "
            "conformance, QA or delivery step: where a criterion has QA or another worker record a result, the owner's "
            "answer, which the process records with the Task, is that record.")
REVIEW_NOTE=("\nThis plan declares `No repository change` in ## Scope: once approved, no worker develops, reviews or "
             "publishes anything, and the product owner is asked to verify the criteria by hand from the plan's probe. "
             "That declaration is yours to decide. Reject it with a criterion-gap finding when any written criterion "
             "can be met or checked by a change to a repository file or by a worker that has the repository and no "
             "network access. Reject it too when the probe does not give the owner the exact commands, where to run "
             "them and the result to expect for every criterion."
             "\nJudge this plan on that and on nothing a delivery is judged on: every written criterion maps to a probe "
             "the owner runs, with its exact commands and the result to expect. No development, conformance, QA or "
             "delivery step is expected of it, and none is a gap. Where a criterion names QA or another worker as the "
             "one who records or checks a result, the owner's answer to the Alert, which the process records with the "
             "Task, is that record on this route: do not ask for a QA worker, a QA-authored record or a later stage. A "
             "step the plan adds that no criterion needs is still an extra step.")
# The mark a plan review of a no-change plan carries when its brief stated what such a plan is judged on. A review
# made before that rule was judged by a delivery's rules, which no plan on this route can pass.
ROUTE_RULE=1


def stored_declaration(cfg):
    """Whether the stored plan of this digest declares no repository change: the journal keeps the declaration of
    the Task's newest draft only, and a rejected no-change plan is often followed by a draft that names a file."""
    from .plans import no_change,read_plan
    def declares(digest):
        try:
            return bool(no_change(read_plan(Path(cfg["witness"]).with_suffix(".plans"),digest).decode()))
        except (OSError,ValueError,KeyError,Refused):
            return False
    return declares


def unruled_reviews(state,issue,task,declares=None):
    """The rejections of a declared no-change plan of the Task made by a review that was not told the route's rule."""
    plan=(task.get("noRepositoryChange") or {}).get("plan")
    actions=state.get("actions",{})
    return [key for key in state.get("stages",{}).get(f"{issue}/plan",[])
            if (actions.get(key) or {}).get("plan") and actions[key].get("disposition")=="revision-required"
            and not actions[key].get("routeRule") and (actions[key]["plan"]==plan or (declares and declares(actions[key]["plan"])))]


def note_unruled(state,issue,task,declares=None):
    """Record those rejections on the Task as turns lost to a fault of the process, once: the record stands when a
    later draft replaces the plan. Returns the newly recorded ones."""
    kept=list(task.get("processFaultTurns",[]))
    new=[key for key in unruled_reviews(state,issue,task,declares) if key not in kept]
    if new:
        task["processFaultTurns"]=kept+new
    return new


def declared(task,plan):
    """The reason the Task's plan `plan` gives for changing no repository file, or None."""
    row=task.get("noRepositoryChange") or {}
    return row.get("reason") if plan and row.get("plan")==plan else None


def record_draft(task,verified):
    """Keep, for the candidate plan a refinement turn delivered, whether it declares no repository change and
    whether it is the plan its owner checked, sent again unchanged."""
    if verified.get("noChange"):
        task["noRepositoryChange"]=dict(plan=verified["plan"],reason=verified["noChange"])
    else:
        task.pop("noRepositoryChange",None)
    if verified.get("resubmitted"):
        task["resubmittedPlan"]=dict(plan=verified["plan"],answer=verified["resubmitted"])
    else:
        task.pop("resubmittedPlan",None)
    task.pop("planReturn",None)


def resubmits(action,sha,text):
    """Whether this draft may repeat the candidate it follows. A plan that changes no repository file, returned by
    its owner's answer, can be right as it stands: what the answer reports (a live setting put right, say) is the
    change, and no word of the plan needs to differ for the owner to check again."""
    from .plans import no_change
    back=action.get("planReturn") or {}
    return back.get("kind")=="owner" and sha==action.get("previousPlan") and no_change(text) is not None


def resubmitted(task,plan):
    """The owner's answer (its archive digest) after which this candidate was sent again unchanged, or None. Such a
    plan is reviewed once more although it has a review receipt."""
    row=task.get("resubmittedPlan") or {}
    return row.get("answer") if plan and row.get("plan")==plan else None


def require_probe(reason,probes):
    """A plan that changes nothing must still say what its owner checks: without a probe the Alert has no command."""
    if reason and not probes:
        raise Refused("a plan with no repository change names the commands its owner runs by hand in a process-probes "
                      "block: entry and actions hold the commands, environments the place, postcondition the result")


def park(state,action,now):
    """Park the Task for its owner's verification when the plan that was just approved changes no repository file.
    It is never started: its lead is released, and it holds no seat and no file. True when parked."""
    task=state["tasks"][str(action["issue"])]
    operation=task.get("planOperation") or {}
    if (action.get("stage")=="plan" and action.get("disposition")=="approved" and action.get("plan") and operation.get("plan")
            and (task.get("started") or {}).get("plan")==operation["plan"]):
        # The plan returned for an operation is the plan of the same start: the Task stays started, the start is not run again.
        task["started"]=dict(task["started"],plan=action["plan"])
    why=declared(task,action.get("plan"))
    if action.get("stage")!="plan" or action.get("disposition")!="approved" or why is None:
        return False
    task.update(stage="owner-decision",active=None)
    task["ownerDecision"]=dict(stage="plan",resume="plan",receipt=action["id"],reason=REASON,ask=True,at=now,
                               verify=dict(issue=action["issue"],plan=action["plan"],why=why))
    state.get("reviewAssignments",{}).pop(action["id"],None)
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(action["issue"])))
    if lead and lead["epoch"]==state["epoch"] and lead["status"]!="settled":
        lead.update(status="settled",disposition="owner-decision",settledAt=now)
    return True


def empty_delivery(state,issue,task):
    """The head a Task's team handed off for publication when it is the commit the Task's branch started from, or
    None. Such a delivery holds no commit: the work was already on the default branch, the team approved it as it
    stands, and the host opens no pull request for it."""
    began=(task.get("started") or {}).get("head")
    handed=(state.get("actions",{}).get(task.get("prReceipt")) or {})
    own=task.get("ownerDecision") or {}
    # A Task stopped or held at this step stands for the same delivery: its stop has the same cause.
    stopped=task.get("stage")=="owner-decision" and own.get("resume")=="publish-task-pr" and not own.get("verify")
    if ((task.get("stage")!="publish-task-pr" and not stopped) or task.get("active") or task.get("publication") or not began
            or handed.get("stage")!="completion" or handed.get("disposition")!="approved"):
        return None
    return began if handed.get("inputHead")==began else None


def park_delivered(state,issue,now):
    """Park a Task whose team delivered no change for its owner's verification, in the pass that finds it: nothing
    can be published, so the Task gives up its seat and its owner is asked once. True when parked."""
    task=state["tasks"][str(issue)]
    head=empty_delivery(state,issue,task)
    if not head:
        return False
    approvals=[key for key in state.get("stages",{}).get(f"{issue}/plan",[])
               if state["actions"][key].get("disposition")=="approved" and state["actions"][key].get("plan")==task.get("approvedPlan")]
    task.update(stage="owner-decision",active=None,publicationError=None)
    for name in ("slotWait","slotResumed"):
        task.pop(name,None)
    task["ownerDecision"]=dict(stage="publish-task-pr",resume="plan",receipt=(approvals or [task["prReceipt"]])[-1],
                               reason=DELIVERED,ask=True,at=now,
                               verify=dict(issue=issue,plan=task.get("approvedPlan"),delivered=head,
                                           why="its team delivered no change"))
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)))
    if lead and lead["epoch"]==state["epoch"] and lead["status"]!="settled":
        lead.update(status="settled",disposition="owner-decision",settledAt=now)
    return True


def park_stopped(cfg,store,snapshot,enabled,*,write=None,clock=time.time,out=None):
    """Park for owner verification every Task that an earlier pass stopped or held at publication for a delivery
    that holds no commit. The stop is no decision of anybody: it is replaced before it is examined again or ruled
    on, the seat stays free and the owner's Alert follows from the park. One journal write for each Task."""
    from .owner_stop import _write
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    changed=False
    for key,task in snapshot.get("tasks",{}).items():
        head=None if key in snapshot.get("landedTasks",{}) else empty_delivery(snapshot,int(key),task)
        if not head or task.get("stage")!="owner-decision":
            continue
        done,now=[],int(clock())
        def change(state,live,done=done,now=now,key=key):
            done[:]=[park_delivered(state,int(key),now)]
        if (write or _write)(store,snapshot,enabled,key,task,change) and done and done[0]:
            changed=True
            say(f"Task #{key} delivered no change: the head it handed off, {head[:12]}, is the commit its branch started "
                "from, so there is no pull request to open. Its stop at publish-task-pr is lifted, nothing is published "
                "and its owner is asked to verify it")
    return changed


def waits(task):
    """Whether this Task is parked for its owner to verify by hand."""
    own=(task or {}).get("ownerDecision") or {}
    return (task or {}).get("stage")=="owner-decision" and bool(own.get("verify"))


def consequence(issue):
    return (f'"{VERIFIED}" records your answer as the verification evidence of #{issue} and closes #{issue} in the '
            f'process with no PR; you set it Done on the board. "{NOT_MET}", or what you type instead, returns it to '
            "planning with your words.")


def notice_lines(own):
    """What the Task's issue is told when it is parked for verification."""
    issue=own["verify"]["issue"]
    if own["verify"].get("delivered"):
        return [f"Product owner: the team of this Task delivered no change. The head it handed off, "
                f"{own['verify']['delivered'][:12]}, is the commit its branch started from, and conformance and QA approved "
                "it as it stands, so there is no pull request to open. The Task holds no team and no file.",
                "Check its criteria and answer the Alert for this Task in Herdr. "+consequence(issue)]
    return [f"Product owner: the approved plan of this Task changes no repository file ({own['verify']['why'].rstrip('.')}), "
            "and no worker can run its checks. Nothing is developed or published, and the Task holds no team and no file.",
            "Check its criteria by hand and answer the Alert for this Task in Herdr. "+consequence(issue)]


def checks(task):
    """(the commands the owner runs, where, the result to expect) from the probes of the approved plan."""
    commands,places,expected=[],[],[]
    for probe in task.get("probeContracts",[]):
        for command in (probe.get("entry"),*(probe.get("actions") or [])):
            if command and command not in commands:
                commands.append(command)
        for place in (*(probe.get("environments") or []),probe.get("target")):
            if place and place not in places:
                places.append(place)
        if probe.get("postcondition") and probe["postcondition"] not in expected:
            expected.append(probe["postcondition"])
    return commands,places,expected


def packet(state,issue,task,own,title):
    """The one Alert of a Task parked for verification. It stands alone: what the Task is, each criterion, the exact
    commands and where to run them, the result to expect, and what each answer does."""
    commands,places,expected=checks(task)
    criteria="; ".join(f"({number}) {' '.join(text.split()).rstrip('.')}" for number,text in enumerate(task["criteria"],1))
    if own["verify"].get("delivered"):
        files=", ".join((task.get("launchAdmission") or {}).get("writeFiles") or []) or "none named"
        evidence=(f"Task #{issue} \"{title}\" was developed and its team delivered no change: the head it handed off, "
                  f"{own['verify']['delivered'][:12]}, is the commit its branch started from. Conformance and QA approved "
                  f"that head as it stands, which means the default branch already met the criteria. A pull request with "
                  f"no commit cannot be opened, so nothing is published. Criteria: {criteria}. Files its plan named: "
                  f"{files}. "+consequence(issue))
        return dict(project=state["project"],issue=issue,action=PREFIX+own["receipt"],category="implementation",
                    criteria=list(task["criteria"]),risk="unknown",options=[VERIFIED,NOT_MET],evidence=" ".join(evidence.split()),
                    measurement=hashlib.sha256(evidence.encode()).hexdigest())
    evidence=(f"Task #{issue} \"{title}\" has an approved plan that changes no repository file: "
              f"{own['verify']['why'].rstrip('.')}. No worker can run its checks, so you verify it by hand. "
              f"Criteria: {criteria}. Run: "+"; then ".join(f"`{command}`" for command in commands)
              +". Where: "+"; ".join(places)+". Expect: "+"; ".join(expected)+". "+consequence(issue))
    return dict(project=state["project"],issue=issue,action=PREFIX+own["receipt"],category="implementation",
                criteria=list(task["criteria"]),risk="unknown",options=[VERIFIED,NOT_MET],evidence=" ".join(evidence.split()),
                measurement=hashlib.sha256(evidence.encode()).hexdigest())


def issue_title(state,issue):
    from .tracker import query
    return query(["api",f"repos/{state['project']}/issues/{issue}"])["title"]


def question(cfg,store,state,issue,task,own,*,title=issue_title):
    """Queue the Alert through the path every owner Alert takes."""
    from .alerts import queue_question
    named=" ".join(str(title(state,issue)).split())
    return queue_question(cfg,store,state["epoch"],packet(state,issue,task,own,named),
                          dict(route="owner",reason=f"Verify Task #{issue} by hand: {named}"),
                          eligible=lambda live:(live.get("tasks",{}).get(str(issue)) or {}).get("ownerDecision")==own)


def alert_text(details):
    """(title, text) of the Alert: the text is complete as queued and is never replaced by a file path."""
    return details["reason"],details["evidence"]


def stale(state,rec,details):
    """A verification Alert is current only while the Task waits on the approval it names."""
    if not str(details.get("action")).startswith(PREFIX):
        return False
    task=state.get("tasks",{}).get(str(rec["issue"])) or {}
    return not waits(task) or details["action"]!=PREFIX+str(task["ownerDecision"].get("receipt"))


def apply(state,rec,key,details,task,answer,*,clock=time.time):
    """Carry the owner's answer out. Verified closes the Task in the process with the answer as its evidence. Any
    other answer is the owner's word on what is not met: the approval is withdrawn and planning takes it up."""
    if not str(details.get("action")).startswith(PREFIX) or stale(state,rec,details):
        return
    from .owner_stop import resume
    issue,now=rec["issue"],int(clock())
    own=task["ownerDecision"]
    if answer==VERIFIED:
        task.pop("ownerDecision")
        task.update(stage="done",active=None,
                    verification=dict(plan=own["verify"]["plan"],question=key,answer=rec["answer"],at=now))
        state.setdefault("landedTasks",{})[str(issue)]=dict(
            record=dict(verifiedByOwner=key,plan=own["verify"]["plan"],answer=rec["answer"]),status="verified-by-owner")
    else:
        approval=own["receipt"]
        resume(state,issue,task)
        # The approval the owner's check overturned no longer closes plan review, and the next draft answers the owner.
        task["ownerReopened"]=[*task.get("ownerReopened",[]),approval]
        task["planReturn"]=dict(kind="owner",receipt=key,answer=rec["answer"])
        for name in ("approvedPlan","noRepositoryChange"):
            task.pop(name,None)
    rec["applied"]=True


def verified_notice(issue,row):
    at=time.strftime("%Y-%m-%d %H:%M UTC",time.gmtime(row["at"]))
    return "\n".join([MARK%row["question"],"",
                      f"Product owner: you answered \"{VERIFIED}\" to this Task's Alert on {at}. That answer is recorded as "
                      f"the Task's verification evidence (receipt {row['question'][:12]}): no worker ran its checks and "
                      "nothing was changed in the repository.",
                      f"#{issue} is closed in the process with no PR; you set it Done on the board."])


def tell_verified(store,binding,snapshot,enabled,*,post=None):
    """Post, once, the notice that records the owner's verification on the Task's issue."""
    from .owner_park import post_notice
    told=False
    for key,task in snapshot.get("tasks",{}).items():
        row=task.get("verification") or {}
        if not row or row.get("noticed") or not enabled():
            continue
        try:
            (post or post_notice)(binding,int(key),verified_notice(int(key),row))
        except (OSError,KeyError,TypeError,ValueError,RuntimeError) as error:
            print(f"Task #{key} verification notice pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
            continue
        for _ in range(8):
            tip,state=store.read()
            check_epoch(state,snapshot["epoch"])
            live=(state.get("tasks",{}).get(key) or {}).get("verification")
            if not live or live.get("question")!=row["question"]:
                break
            live["noticed"]=True
            try:
                store.append(tip,state)
                told=True
                break
            except Conflict:
                continue
    return told


def review_brief(cfg,task,action,*,read=None):
    """What the plan reviewer is told about a plan that declares no repository change."""
    from .plans import read_plan
    if declared(task,action.get("plan")) is None:
        return ""
    text=REVIEW_NOTE
    answer=resubmitted(task,action.get("plan"))
    if answer:
        words=(read or read_plan)(Path(cfg["witness"]).with_suffix(".alerts"),answer).decode("utf-8","replace")
        text+=("\nThis plan was approved before. Its owner then checked it by hand and answered: "+json.dumps(" ".join(words.split())[:600])
               +". The drafter sent the plan again unchanged, because that answer is the change. Judge whether the plan "
               "still stands given the answer: approve it for the owner to verify again, or reject it with what the "
               "answer shows the plan lacks.")
    return text


def kit_release():
    from .kit_refresh import manifest
    release=manifest(Path(__file__).resolve().parents[1])
    return release[0] if release else None


def returnable(state,key,task,kit,cfg=None):
    """Whether this Task is held as a process defect on a refinement turn that referred its draft, was judged on
    another kit release, and has not yet been given a draft turn on this one. A release can change what a plan may
    say, and only a new draft can use that; each release gives the Task one."""
    from .owner_stop import stopping_action
    own=task.get("ownerDecision") or {}
    last=stopping_action(state,int(key),task) or {}
    if cfg is not None and last:
        from .scope_amendment import refused_unadmitted
        if refused_unadmitted(cfg,state,key,last):
            # The draft was refused for its Scope and the rule still refuses it: another turn would end the same way.
            return False
    return bool(kit and task.get("stage")=="owner-decision" and own.get("governor")=="stop" and own.get("defect")
                and own.get("resume")=="plan" and not task.get("approvedPlan") and not task.get("active")
                and key not in state.get("landedTasks",{})
                and last.get("stage")=="refinement" and last.get("disposition")=="referred-to-owner"
                and not own.get("ownerChoice")
                and (own.get("examined") or {}).get("kit")!=kit and task.get("releaseReturn")!=kit)


def return_hold(state,key,task,kit,now):
    """Return the held Task to planning for one draft turn under this kit release."""
    from .owner_stop import resume
    resume(state,int(key),task)
    task.pop("slotResumed",None)
    task.update(slotWait=now,releaseReturn=kit,planReturn=dict(
        kind="release",kit=kit,receipt=hashlib.sha256(canonical([state["project"],int(key),"release-return",kit])).hexdigest()))


def return_holds(cfg,store,*,clock=time.time,release=kit_release):
    """Give every such hold its one draft turn of this release, before the Governor is asked about it again."""
    _,snapshot=store.read()
    kit=release()
    if not snapshot or not kit or (snapshot.get("owner") or {}).get("machine")!=cfg["machine"]:
        return []
    returned=[]
    for key in [key for key,task in snapshot.get("tasks",{}).items() if returnable(snapshot,key,task,kit,cfg)]:
        for _ in range(8):
            tip,state=store.read()
            check_epoch(state,snapshot["epoch"])
            task=state.get("tasks",{}).get(key)
            if not task or not returnable(state,key,task,kit,cfg):
                break
            return_hold(state,key,task,kit,int(clock()))
            try:
                store.append(tip,state)
            except Conflict:
                continue
            returned.append(int(key))
            print(f"Task #{key} was held as a process defect on a referred draft and returns to planning for one draft "
                  f"turn under kit release {kit[:12]}",file=sys.stderr,flush=True)
            break
    return returned


def draft_brief(cfg,action,*,read=None):
    """(what a returned draft turn is told, its correction.json or None)."""
    from .plans import read_plan
    back=action.get("planReturn") or {}
    if back.get("kind")=="release":
        return ("\nThe process held this Task on a draft that was referred, and returned it for this turn after a kit "
                "release. Read the drafting rules above again before you refer it: a plan may now say what an earlier "
                "release refused, such as a ## Scope that declares no repository change.",None)
    if back.get("kind")=="operation":
        found=json.loads((read or read_plan)(Path(cfg["witness"]).with_suffix(".pr-evidence"),back["answer"]))
        return ("\nThe delivery review of this Task's published head found every written criterion passed and faulted an operation "
                "the approved plan prescribed: that operation as the plan wrote it cannot pass on the head, and nothing in the "
                "Task's scope changes that. The Governor returned the plan to you. Correct the operation in the plan so that it can "
                "pass on the head as delivered, keeping the criteria and every file of its Scope exactly as they are. The review's "
                "finding, verbatim, is in /run/process-grant/correction.json.",
                dict(kind="plan-operation",**{key:found[key] for key in ("head","findings","statement")}))
    if back.get("kind")=="owner":
        words=(read or read_plan)(Path(cfg["witness"]).with_suffix(".alerts"),back["answer"]).decode("utf-8","replace")
        return ("\nThe product owner checked this Task by hand against the plan at /run/process-grant/plan.md and answered "
                "that its criteria are not met. The owner's words are in /run/process-grant/correction.json. Draft a "
                "plan that answers them. When the words say only that something outside the repository was put right "
                "and the plan still holds, submit the same plan text again with previous set as assigned: it is "
                "reviewed and its owner is asked to verify once more.",dict(kind="owner-verification",answer=words))
    return "",None
