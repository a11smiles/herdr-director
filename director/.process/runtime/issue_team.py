"""Keep an issue architect and its bounded command mailbox alive across specialist turns."""
import hashlib
import subprocess
import sys

from .authority import canonical
from .broker import require_capacity
from .dispatch import Refused,check_epoch
from .effects import deliver,send_herdr,team_request
from .harness import launch_argv
from .herdr import helper
from .hosted_worker import governed_command
from .inference import provision
from .worker import worker_argv
from .worker_receipts import action_area,issue_grant


def admit_team(channel,state,issue,epoch):
    check_epoch(state,epoch)
    if not channel.enabled() or (state.get("owner") or {}).get("machine")!=channel.cfg["machine"]:
        raise Refused("team assignment lost its project Director")
    task=state.get("tasks",{}).get(str(issue),{})
    prior=state.get("migrationInventory",{}).get(str(issue),{})
    if not task.get("scope_evidence") and prior.get("next")!="resume-existing-pr":
        raise Refused("team assignment requires a selected issue")
    if str(issue) in state.get("landedTasks",{}) or task.get("stage") in {"done","complete"}:
        raise Refused("issue delivery already finished")
    key=hashlib.sha256(canonical([state["project"],epoch,issue,"issue-team"])).hexdigest()
    if key not in state["actions"]:
        require_capacity(state,channel.broker.capacity,issue)
        state["actions"][key]=dict(id=key,epoch=epoch,issue=issue,stage="issue-team",
                                   cause="issue-assignment",ordinal=1,status="reserved")
        state.setdefault("issueTeams",{})[str(issue)]=key
    return state["actions"][key]


def assign(channel,issue,state):
    cfg=channel.cfg
    def send(action):
        _,live=channel.store.read()
        if not channel.enabled() or live["owner"]!=state["owner"] or live["epoch"]!=action["epoch"]:
            raise Refused("architect launch lost its project owner")
        from .config import project_binding
        from .task_source import prepare_source,materialize_source
        from .workspace import checkout,mount_checkout
        from .pull_review import task_evidence
        binding=project_binding(cfg["worktree"])
        prior=live.get("migrationInventory",{}).get(str(issue),{})
        if prior.get("pr"):
            pin=dict(revision=prior["head"],ref=f"refs/pull/{prior['pr']}/head")
            criteria=[row["text"] for row in task_evidence(binding,issue,prior["pr"],pin["revision"])["criteria"]]
        else:
            pin=prepare_source(cfg,live,issue,binding)
            criteria=live["tasks"][str(issue)]["criteria"]
        source=materialize_source(cfg,pin)
        target=checkout(cfg["checkoutRoot"],source["repository"],cfg["project"],action["id"],pin["revision"],writable=False)
        area=target.parent
        spec=cfg["targets"]["refinement"]
        brief=(f"You own the delivery team for issue #{issue} until the PR is ready. "
               "Use the workspace tool. Acknowledge with /run/process-grant/process-worker ack. "
               "Run /run/process-kit/bin/process-director resume to read your issue status and available role. "
               "Coordinate each handoff with /run/process-kit/bin/process-director dispatch-role "
               f"{issue} <role>. Read returned evidence, route fixes to development and the corrected head "
               "back to independent QA. When waiting for a worker, finish this response and stay available "
               "for the broker's resume message. Never declare a result for a specialist.")
        args=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        image=cfg["workerImage"]
        worker=(provision(area,cfg["project"],action["id"],image,args,spec) if "localInference" in spec
                else worker_argv(image,args,terminal=True))
        worker=mount_checkout(worker,image,target,writable=False)
        worker=issue_grant(cfg,action,worker,criteria=criteria)
        replies=area/"grant"/"team-replies"
        replies.mkdir(mode=0o755,exist_ok=True)
        pos=worker.index(image)
        worker[pos:pos]=["--env=PROCESS_DIRECTOR_REQUESTS=/run/process-outbox",
                         "--env=PROCESS_DIRECTOR_REPLIES=/run/process-grant/team-replies"]
        worker=governed_command(spec,worker,image,area/"grant")
        return send_herdr(helper(live["owner"]["terminal"],"architect-"+action["id"][:20],
                         cfg["worktree"],action["id"],worker,project=cfg["project"],issue=issue,role=spec["role"]))
    return deliver(channel.store,issue,"issue-team","issue-assignment",state["epoch"],send,
                   admit=lambda current,n,stage,cause,epoch:admit_team(channel,current,n,epoch))


def member_request(channel,area,state,lead,packet):
    issue=lead["issue"]
    if (lead["epoch"]!=state["epoch"] or lead["status"]!="acknowledged" or not channel.enabled()
            or state.get("issueTeams",{}).get(str(issue))!=lead["id"]
            or (state.get("owner") or {}).get("machine")!=channel.cfg["machine"]):
        raise Refused("only the current issue architect can coordinate delivery")
    if packet["operation"]=="resume":
        return team_status(channel,state,issue)
    if packet["operation"]!="dispatch-role" or packet.get("issue")!=issue:
        raise Refused("architect mailbox is limited to its own issue")
    token=team_request.set(dict(lead=lead["id"],nonce=packet["nonce"]))
    try:
        return channel.dispatch_member(area,packet,state)
    finally:
        team_request.reset(token)


def team_status(channel,state,issue):
    from .director_channel import correction_for_head
    from .workflow import draft_cause
    from .review_repair import rejection_for_assignment
    task=state.get("tasks",{}).get(str(issue),{})
    prior=state.get("migrationInventory",{}).get(str(issue),{})
    rows=[a for a in state["actions"].values() if a["issue"]==issue and a["stage"]!="issue-team"]
    stage=task.get("stage")
    if task and draft_cause(state,issue):
        stage="refinement"
    elif task and (stage=="recover-development" or (not task.get("active") and correction_for_head(state,issue,task))):
        stage="development"
    elif not task and prior.get("pr"):
        stage="development" if rejection_for_assignment(state,dict(prior,issue=issue)) else "qa"
    return dict(issue=issue,stage=stage,role=channel.cfg["targets"].get(stage,{}).get("role"),
                pr=prior.get("pr"),head=prior.get("head"),criteria=task.get("criteria",[]),
                actions=[{k:a[k] for k in ("id","stage","status","disposition","terminal","inputHead","head","finding")
                          if k in a} for a in rows])


def record_team_verdict(state,issue,receipt,*,approved):
    team=state.get("issueTeams",{}).get(str(issue))
    lead=state["actions"].get(team)
    if not lead or lead["epoch"]!=state["epoch"] or lead["status"]=="settled":
        return
    lead["reviewVerdict"]=receipt
    if approved:
        lead.update(status="settled",disposition="approved",readyReceipt=receipt["action"])


def wake_architect(channel,area,state,lead):
    from .herdr import find_launch
    from .worker_receipts import publish_grant_reply
    receipts=sorted(row["id"] for row in state["actions"].values()
                    if row.get("architectRequest",{}).get("lead")==lead["id"] and row["status"]=="settled")
    if not receipts:
        return
    path=area/("wake-"+hashlib.sha256(canonical(receipts)).hexdigest())
    if path.exists() or not channel.enabled():
        return
    _,live=channel.store.read()
    if (live["epoch"]!=state["epoch"] or live["owner"]!=state["owner"] or
            live.get("issueTeams",{}).get(str(lead["issue"]))!=lead["id"] or
            live["actions"][lead["id"]]["status"]!="acknowledged"):
        return
    terminal=find_launch(lead["id"],state["owner"]["terminal"],channel.cfg["worktree"])
    if terminal==lead["terminal"]:
        subprocess.run(["hc","send",terminal,"resume"],check=True,capture_output=True,timeout=15)
        publish_grant_reply(path,receipts)


def service(channel):
    _,state=channel.store.read()
    for key in (state or {}).get("issueTeams",{}).values():
        lead=state["actions"][key]
        if lead["epoch"]==state["epoch"] and lead["status"]=="acknowledged":
            try:
                area=action_area(channel.cfg,key)
                wake_architect(channel,area,state,lead)
                service_request(channel,area,state,lead)
            except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
                print("Issue architect mailbox",lead["issue"],type(error).__name__,file=sys.stderr,flush=True)


def service_request(channel,area,state,lead):
    from .director_channel import request_at
    from .worker_receipts import publish_grant_reply
    try:
        packet=request_at(area/"outbox"/"request")
    except FileNotFoundError:
        return
    path=area/"grant/team-replies"/packet["nonce"]
    if path.exists():
        return
    try:
        result=member_request(channel,area,state,lead,packet)
        reply=dict(nonce=packet["nonce"],accepted=True,result=result)
    except Refused as error:
        reply=dict(nonce=packet["nonce"],accepted=False,stop=dict(reason=str(error)))
    publish_grant_reply(path,reply)
