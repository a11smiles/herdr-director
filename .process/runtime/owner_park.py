"""Park an existing PR whose next stage has no turns left, so its team slot goes to other work."""
import hashlib
import json
import subprocess
import sys
import time

from .dispatch import Refused,check_epoch,exhausted_stages,refunded_turns,turns_used
from .journal import Conflict
from .seat_yield import fault


MARK="<!-- process-owner-decision pr=%d head=%s -->"
WORK=("development","conformance","qa","security")
LIMIT="stage limit reached"
RESUME,HOLD="resume-with-five-more-turns","keep-parked"
ALERT="owner-park/"
REFERRED="it referred the correction without delivering a change"


def parked(entry):
    """Whether this existing PR waits for its owner at the head it has now."""
    own=(entry or {}).get("ownerDecision") or {}
    return bool(own) and (own.get("pr"),own.get("head"))==(entry.get("pr"),entry.get("head"))


def needed_stage(state,issue,entry):
    """The stage this existing PR needs next, as the issue team reads it (issue_team.existing_stage), or None when
    nothing is owed."""
    from .issue_team import existing_stage
    stage,_=existing_stage(state,issue,entry)
    return stage if stage in WORK else None


def closed_stage(state,issue,entry):
    """The needed stage when its turns are used up and no worker of this issue is still out."""
    if any(row["issue"]==issue and row["stage"] in WORK and row["status"]!="settled" and row.get("epoch")==state["epoch"]
           for row in state["actions"].values()):
        return None
    from .review_repair import thread_turn_due
    if thread_turn_due(state,issue,entry):
        # Review comments nobody has been sent yet get their one development turn before anything parks the PR. Once
        # that turn is used for this head, comments still owed with no turn left stop it for the Governor.
        return None
    if referred(state,issue,entry,"development"):
        # A correction of this head that its developer referred (failed hosted checks it cannot correct in scope, a
        # merge that needs a product decision) has no further turn to take, whatever stage the head needs next.
        return "development"
    stage=needed_stage(state,issue,entry)
    if not stage:
        return None
    # One counting rule, the one dispatch admits a turn by (dispatch.turn_closes). A last turn recorded as exhausted
    # closes the stage only until turns are given: a ruling or a moved head that gave them must find the stage open.
    from .dispatch import turn_closes
    history=state.get("stages",{}).get(f"{issue}/{stage}",[])
    spent=bool(history) and turn_closes(state,entry.get("registration",{}),state["actions"][history[-1]])
    return stage if spent or referred(state,issue,entry,stage) or exhausted_stages(state,entry.get("registration",{}),issue,[stage]) else None


def unfounded(state,issue,entry):
    """Whether this PR is parked for a used-up stage that, counted as every reader counts it, is not used up. A park
    the owner chose to keep, one for a referred correction and one that waits on a Task all stand."""
    own=entry.get("ownerDecision") or {}
    if own.get("held") or own.get("waitsOnTasks"):
        return False
    from .review_repair import thread_turn_due
    if thread_turn_due(state,issue,entry):
        return True
    return (own.get("reason")==LIMIT or "turn budget is used up" in str(own.get("stopped"))) and closed_stage(state,issue,{key:value for key,value in entry.items() if key!="ownerDecision"}) is None


def referred(state,issue,entry,stage):
    """Whether the developer referred the correction of this PR head without a change, which no further turn resolves."""
    history=state.get("stages",{}).get(f"{issue}/{stage}",[])
    last=state["actions"][history[-1]] if history else {}
    measured=entry.get("ciFailure") or {}
    if last.get("ciRejection") and not (measured.get("head")==entry.get("head") and measured.get("outside") is False):
        # A hosted check the developer referred is the owner's only once the process measured the failure as the
        # pull request's own. A test failing outside the diff is run again or waits on its debt Task instead.
        return False
    if last.get("id") and last["id"]==entry.get("ruledReferral"):
        # A Governor ruling decided this referral: its correction is sent again within the turns the ruling gave.
        return False
    return (stage=="development" and last.get("status")=="settled" and last.get("disposition")=="referred-to-owner"
            and (last.get("repairPr"),last.get("inputHead"))==(entry.get("pr"),entry.get("head")))


def last_rejection(state,issue):
    rows=[row for row in state["actions"].values() if row["issue"]==issue and row["stage"] in WORK
          and row.get("status")=="settled" and row.get("disposition") in {"revision-required","exhausted"}]
    return max(rows,key=lambda row:row.get("settledAt",0)) if rows else None


def resume_turns(state,issue,entry,*,grant=5):
    """Give every used-up stage of a resumed existing PR `grant` more turns and drop its park."""
    entry.pop("ownerDecision",None)
    turns=dict(entry.get("ownerTurns",{}))
    for stage in WORK:
        if exhausted_stages(state,entry.get("registration",{}),issue,[stage]):
            used=(turns_used(state,f"{issue}/{stage}")+state.get("nativeReviewCharges",{}).get(f"{issue}/{stage}",0)
                  -refunded_turns(state,issue,stage))
            frozen=entry.get("registration",{}).get("historyBaseline")
            base=frozen["remaining"].get(stage,0) if frozen else 5
            turns[stage]=max(turns.get(stage,0),used+grant-base)
    if turns:
        entry["ownerTurns"]=turns


def notice(entry,own,rejection):
    head=own["head"]
    if own.get("governor"):
        from .stop_rulings import notice_lines
        return "\n".join([MARK%(own["pr"],head),"",*notice_lines(own)])
    lines=[MARK%(own["pr"],head),"",
           f"Product owner: work on PR #{own['pr']} stopped at `{head[:12]}`. "+
           (f"The {own['stage']} turn budget for this Task is used up ({own['reason']})." if own["reason"]==LIMIT
            else f"The {own['stage']} worker stopped: {own['reason']}.")]
    if rejection:
        review=(entry.get("securityReview") or {})
        detail=f", review {review['review']}" if review.get("action")==rejection["id"] and review.get("review") else ""
        lines.append(f"The last rejection came from {rejection['stage']} (receipt `{rejection['id'][:12]}`{detail}).")
    lines.append("The team has been released and its slot went to other work. Pushing a new commit to the PR resumes this "
                 "Task with five more turns in each used-up stage.")
    return "\n".join(lines)


def alert_action(own):
    """One Alert for each time the PR is parked."""
    return f"{ALERT}{own.get('pr')}/{own.get('head')}/{own.get('at')}"


def alert_packet(state,issue,own):
    """The Alert that asks the owner of a parked existing PR whether to resume it."""
    evidence=(f"PR #{own['pr']} for Task #{issue} stopped at {own['stage']} on head {own['head'][:12]}. {RESUME} gives every "
              f"used-up stage five more turns and assigns a new team. {HOLD} leaves it parked with no team. Pushing a new "
              "commit to the PR also resumes it.")
    return dict(project=state["project"],issue=issue,action=alert_action(own),category="implementation",
                criteria=[],risk="unknown",options=[RESUME,HOLD],evidence=evidence,
                measurement=hashlib.sha256(evidence.encode()).hexdigest())


def ask_owner(cfg,store,state,issue,own):
    from .alerts import queue_question
    reason=(f"the {own['stage']} turn budget is used up" if own["reason"]==LIMIT else f"the {own['stage']} worker stopped: {own['reason']}")
    return queue_question(cfg,store,state["epoch"],alert_packet(state,issue,own),
                          dict(route="owner",reason=f"PR #{own['pr']} for Task #{issue} is parked: {reason}"))


def stale(state,rec,details):
    """An owner-park Alert is current only while the existing PR is parked at the head it names."""
    if not details["action"].startswith(ALERT):
        return False
    entry=state.get("migrationInventory",{}).get(str(rec["issue"])) or {}
    own=entry.get("ownerDecision") or {}
    return (not parked(entry) or str(rec["issue"]) in state.get("tasks",{})
            or details["action"]!=alert_action(own))


def apply(state,rec,details,answer):
    """Route the owner's answer to a parked existing PR: resume it with fresh turns, or record that it stays parked."""
    if not details["action"].startswith(ALERT) or stale(state,rec,details) or answer not in details["options"]:
        return
    entry=state["migrationInventory"][str(rec["issue"])]
    if answer==RESUME:
        head=entry["head"]
        spent=entry["ownerDecision"].get("governorSpent")
        resume_turns(state,rec["issue"],entry)
        if spent:
            # The Governor's turns were spent too: the owner's answer gives it five more with the stages'.
            entry["ownerTurns"]=dict(entry.get("ownerTurns",{}),governor=entry.get("ownerTurns",{}).get("governor",0)+5)
        # Its team was released: it takes the next free slot after the Tasks a held Task waits on.
        entry.update(slotWait=int(time.time()),slotResumed=True)
        # Selection measures the PR again because its recorded row moved, as it does after a push.
        entry["row"]=dict(entry.get("row") or {},resumedHead=head,resumedBy=details["action"])
    else:
        entry["ownerDecision"]["held"]=True
    rec["applied"]=True


def post_notice(binding,issue,body,*,run=subprocess.run):
    """Post the notice unless a comment for this PR head is already on the Task."""
    mark=body.splitlines()[0]
    seen=run(["gh","issue","view",str(issue),"--repo",binding["slug"],"--json","comments"],cwd=binding["root"],
             capture_output=True,text=True,timeout=180,stdin=subprocess.DEVNULL)
    if seen.returncode:
        raise Refused("the Task's comments could not be read")
    if any(mark in (row.get("body") or "") for row in json.loads(seen.stdout).get("comments",[])):
        return
    sent=run(["gh","issue","comment",str(issue),"--repo",binding["slug"],"--body-file","-"],cwd=binding["root"],input=body,
             capture_output=True,text=True,timeout=180)
    if sent.returncode:
        raise Refused("the owner-decision notice could not be posted")


def live_head(binding,pr,*,run=subprocess.run):
    seen=run(["gh","pr","view",str(pr),"--repo",binding["slug"],"--json","headRefOid,state"],cwd=binding["root"],
             capture_output=True,text=True,timeout=180,stdin=subprocess.DEVNULL)
    if seen.returncode:
        raise Refused("the parked PR could not be read")
    row=json.loads(seen.stdout)
    return row["headRefOid"] if row.get("state")=="OPEN" else None


def _write(store,snapshot,enabled,key,entry,change):
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,snapshot["epoch"])
        if not enabled() or state["owner"]!=snapshot["owner"] or state.get("migrationInventory",{}).get(key)!=entry:
            return False
        change(state,state["migrationInventory"][key])
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    return False


def park_exhausted(cfg,store,binding,snapshot,enabled,*,post=post_notice,head=live_head,clock=time.time,ask=ask_owner,
                   state_of=None):
    """Park each existing PR that has no turns left for a Governor ruling, and resume one whose head moved."""
    from .stop_rulings import asks_owner,entry_stop
    changed=False
    for key,entry in snapshot.get("migrationInventory",{}).items():
        if (entry.get("next")!="resume-existing-pr" or not entry.get("pr") or key in snapshot.get("tasks",{})
                or key in snapshot.get("landedTasks",{})):
            continue
        issue=int(key)
        try:
            from .referral import correct_withheld,restore_grants,withheld
            if restore_grants(cfg,snapshot,issue,dict(entry,scopeGrants=list(entry.get("scopeGrants",[])))) or withheld(cfg,snapshot,issue,entry):
                done=[]
                def correct(state,live):
                    done[:]=correct_withheld(cfg,state,issue,live,int(clock()))
                if _write(store,snapshot,enabled,key,entry,correct) and any(done):
                    changed=True
                    from .referral import granted
                    print(f"Existing Task #{key}: PR #{entry['pr']} has "+", ".join(granted(store.read()[1]["migrationInventory"][key]))
                          +" in its repair scope by a Governor ruling"+(", put back after its record was written without them" if done[0] else "")
                          +(f"; {len(done[1])} development turn(s) were issued without them and referred them again: that is a "
                            "fault of the process, they are not counted, and the correction is sent again with the granted "
                            "scope. No Governor turn is spent" if done[1] else ""),file=sys.stderr,flush=True)
                    continue
            if entry.get("ownerDecision") and not parked(entry):
                # The head moved under the park (a correction was published): the park ends with fresh turns, as
                # it does when intake measures a new head, and the PR queues for a seat when its team was released.
                def moved(state,live):
                    resume_turns(state,issue,live)
                    lead=state["actions"].get(state.get("issueTeams",{}).get(key)) or {}
                    if lead.get("epoch")!=state["epoch"] or lead.get("status")=="settled":
                        live.update(slotWait=int(clock()))
                        live.pop("slotResumed",None)
                    live["row"]=dict(live.get("row") or {},resumedHead=live["head"],resumedBy="head-moved")
                if _write(store,snapshot,enabled,key,entry,moved):
                    changed=True
                    print(f"Existing Task #{key} is no longer parked: PR #{entry['pr']} moved to {str(entry['head'])[:12]} "
                          "under the park. It waits for a team slot in the normal order",file=sys.stderr,flush=True)
                continue
            if parked(entry):
                own=entry["ownerDecision"]
                if own.get("waitsOnTasks"):
                    # Held on the debt Task that owns a failing test: nobody is asked, and it resumes by itself.
                    if clock()-own.get("checkedAt",own["at"])>=300:
                        from .tracker import query
                        left=[number for number in own["waitsOnTasks"]
                              if (state_of or (lambda number:query(["api",f"repos/{binding['slug']}/issues/{number}"]).get("state")))(number)=="open"]
                        def release(state,live):
                            if left:
                                live["ownerDecision"].update(waitsOnTasks=left,checkedAt=int(clock()))
                            else:
                                resume_turns(state,issue,live)
                                live["ciFailure"]=dict(head=entry["head"],outside=True,landed=True)
                        changed|=_write(store,snapshot,enabled,key,entry,release)
                    continue
                if unfounded(snapshot,issue,entry):
                    # The stage it was parked for has turns left after all: the park ends without asking anyone, and
                    # its open Alert is withdrawn as stale. It takes the next free team slot.
                    from .review_repair import thread_turn_due
                    comments=thread_turn_due(snapshot,issue,entry)
                    def unpark(state,live):
                        live.pop("ownerDecision")
                        if comments:
                            # The comments' turn waits in the normal order, and is one turn more than the budget.
                            live.update(slotWait=int(clock()))
                            live.pop("slotResumed",None)
                            turns=dict(live.get("ownerTurns",{}))
                            for stage in exhausted_stages(state,live.get("registration",{}),issue,["development","qa","security"]):
                                turns[stage]=turns.get(stage,0)+1
                            if turns:
                                live["ownerTurns"]=turns
                        else:
                            live.update(slotWait=int(clock()),slotResumed=True)
                        live["row"]=dict(live.get("row") or {},resumedHead=entry["head"],
                                         resumedBy="review-comments" if comments else "turns-recounted")
                    if _write(store,snapshot,enabled,key,entry,unpark):
                        changed=True
                        if comments:
                            from .review_threads import recorded
                            print(f"Existing Task #{key} is no longer parked: PR #{entry['pr']} has "
                                  f"{len(recorded(snapshot,entry['pr'],entry['head'])) or 'unresolved'} review comments no "
                                  "developer has been sent. It waits for a team slot in the normal order",
                                  file=sys.stderr,flush=True)
                        else:
                            print(f"Existing Task #{key} is no longer parked: {own['stage']} has turns left "
                                  f"({turns_used(snapshot,key+'/'+own['stage'])} used); a launch that never started is not a turn",
                                  file=sys.stderr,flush=True)
                    continue
                from .stop_kinds import process_fault
                if (asks_owner(own) and not own.get("governorSpent")) or (own.get("governorSpent") and process_fault(own)):
                    # Parked by a release that asked the owner to resume it: the question is withdrawn and the
                    # Governor decides how it goes on.
                    def withdraw(state,live):
                        asked={name:value for name,value in live["ownerDecision"].items() if name not in ("noticed","alert")}
                        if asked.get("reason")==LIMIT:
                            asked["reason"]=f"the {asked['stage']} turn budget is used up"
                        live["ownerDecision"]=dict(entry_stop(state,issue,live,asked,int(clock())),quiet=True)
                    changed|=_write(store,snapshot,enabled,key,entry,withdraw)
                    continue
                if own.get("defect") and not own.get("noticed"):
                    print(f"Existing Task #{key} has no admissible next step at {own['stage']}: {own['reason']}. "
                          "This is a defect in the process",file=sys.stderr,flush=True)
                if not own.get("noticed") and (own.get("defect") or not own.get("quiet")):
                    post(binding,issue,notice(entry,own,snapshot["actions"].get(own.get("rejection"))))
                    changed|=_write(store,snapshot,enabled,key,entry,lambda state,live:live["ownerDecision"].update(noticed=True))
                else:
                    if not own.get("alert") and not own.get("governor") and not process_fault(own):
                        # A park is never only a comment on the issue: its owner is asked once in Herdr as well.
                        question=ask(cfg,store,snapshot,issue,own)
                        if question:
                            changed|=_write(store,snapshot,enabled,key,entry,
                                            lambda state,live:live["ownerDecision"].update(alert=question))
                            continue
                    if clock()-own.get("checkedAt",own["at"])>=300:
                        current=head(binding,entry["pr"])
                        def move(state,live):
                            if current and current!=entry["head"]:
                                # The owner pushed: the park ends and intake measures the new head on its next pass.
                                resume_turns(state,issue,live)
                                live["row"]=dict(live.get("row") or {},resumedHead=current)
                            else:
                                live["ownerDecision"]["checkedAt"]=int(clock())
                        changed|=_write(store,snapshot,enabled,key,entry,move)
                continue
            stage=closed_stage(snapshot,issue,entry)
            if not stage:
                from .review_repair import thread_turn_due
                lead=snapshot["actions"].get(snapshot.get("issueTeams",{}).get(key)) or {}
                seated=lead.get("epoch")==snapshot["epoch"] and lead.get("status")!="settled"
                due=thread_turn_due(snapshot,issue,entry)
                spent=due and exhausted_stages(snapshot,entry.get("registration",{}),issue,["development"])
                queue=not seated and not entry.get("slotWait") and due
                if spent:
                    # The comments' turn is one turn more than the budget, whether the PR was parked or its team sat
                    # through the last turn: a seated lead is never left with a dispatch the budget refuses.
                    def grant(state,live):
                        live["ownerTurns"]=dict(live.get("ownerTurns",{}),development=live.get("ownerTurns",{}).get("development",0)+1)
                        if queue:
                            live.update(slotWait=int(clock()))
                        current=state["actions"].get(state.get("issueTeams",{}).get(key))
                        if current and current["epoch"]==state["epoch"] and current["status"]!="settled":
                            # Its lead was told twice already and refused each time: it is told again.
                            current.pop("idleReminders",None)
                    if _write(store,snapshot,enabled,key,entry,grant):
                        changed=True
                        print(f"Existing Task #{key}: PR #{entry['pr']} has review comments no developer has been sent and "
                              "its development turns are used up; the comments get one turn more",file=sys.stderr,flush=True)
                elif queue:
                    # Nobody is seated for a PR whose comments are owed: it joins the queue for a team slot.
                    changed|=_write(store,snapshot,enabled,key,entry,lambda state,live:live.update(slotWait=int(clock())))
                continue
            rejection=last_rejection(snapshot,issue)
            from .review_repair import owed_threads
            from .review_threads import recorded
            comments=recorded(snapshot,entry["pr"],entry["head"]) if owed_threads(snapshot,issue,entry) else []
            def park(state,live):
                asked=dict(pr=entry["pr"],head=entry["head"],stage=stage,
                           reason=(REFERRED if referred(state,issue,entry,stage) else
                                   f"the {stage} turn budget is used up"+(
                                       f" and {len(comments)} review comments on this head are still open after the "
                                       "turn they were owed" if comments else "")),
                           at=int(clock()),**({"rejection":rejection["id"]} if rejection else {}))
                # No park asks its owner to resume it: the Governor decides how it goes on.
                live["ownerDecision"]=dict(entry_stop(state,issue,live,asked,int(clock())),quiet=True)
                lead=state["actions"].get(state.get("issueTeams",{}).get(key))
                if lead and lead["epoch"]==state["epoch"] and lead["status"]!="settled":
                    lead.update(status="settled",disposition="owner-decision")
            changed|=_write(store,snapshot,enabled,key,entry,park)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Existing Task #{key} owner decision pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return changed
