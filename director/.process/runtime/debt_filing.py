"""Prepare a separate architect assignment for a reported backlog improvement."""
import json
import hashlib
from pathlib import Path
import re
import runpy
import secrets
import os
import subprocess
import tempfile
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from .authority import canonical
from .config import board_action_enabled, registered_program
from .dispatch import Refused,reserve
from .plans import read_plan,save_bytes
from .tracker import query
from .task_create import creation_inputs,create_remote
from .task_links import owned_state,requirement_lock
from .journal import Conflict
from .product_questions import advance_question_filing
from .herdr import launch_info, worker_launch_parent
from .seat_yield import fault
from .launch_argv import argv_for


def reporting_task(state,issue):
    """The Task a report from a worker on a Question belongs to: the Task whose stop raised that Question."""
    return next((int(row["issue"]) for row in (state or {}).get("productQuestions",{}).values()
                 if row.get("number")==issue and row.get("issue")),None)


def filing_context(binding,source,read=query,reporter=None):
    """What the filing session reads. A report whose own issue is not a Task (a sweep of a Question) is filed under the
    Task that raised that Question; when none is known it is filed uncited, and says so."""
    base="repos/"+binding["slug"]
    issue=read(["api",f"{base}/issues/{source}"])
    found=dict(issue) if issue.get("number")==source else {}
    if (found.get("type") or {}).get("name")!="Task":
        task=read(["api",f"{base}/issues/{reporter}"]) if reporter else {}
        if reporter and task.get("number")==reporter and (task.get("type") or {}).get("name")=="Task":
            source,issue=reporter,dict(task,reportedOn=source)
        else:
            issue=dict(title="unknown",labels=[],unknown=True)
    pages=read(["api","--paginate","--slurp",base+"/issues?state=open&per_page=100"])
    features=[dict(number=row["number"],title=row["title"]) for page in pages for row in page
              if (row.get("type") or {}).get("name")=="Feature"]
    # Every open debt item, so the architect can see that a finding is already filed under other words.
    debt=[dict(number=row["number"],title=row["title"]) for page in pages for row in page
          if (row.get("type") or {}).get("name") in ("Requirement","Task")
          and "debt" in [label["name"] for label in row.get("labels",[])]]
    def names(endpoint,field):
        pages=read(["api","--paginate","--slurp",base+endpoint])
        return sorted({row[field] for page in pages for row in page})
    extra={key:issue[key] for key in ("reportedOn","unknown") if key in issue}
    return dict(source=dict(number=source,title=issue["title"],labels=[row["name"] for row in issue["labels"]],
                            milestone=(issue.get("milestone") or {}).get("title"),**extra),
                features=features,openDebt=debt,labels=names("/labels?per_page=100","name"),
                milestones=names("/milestones?state=open&per_page=100","title"))


def verify_filing(packet,action,spec,outcome):
    if outcome=="approved" and isinstance(spec,dict) and set(spec)=={"finding","notFiled"}:
        # Nothing to file is a complete answer: the finding is already resolved, a duplicate or not reproducible.
        reason=spec["notFiled"]
        if (action["cause"]!=spec["finding"] or spec["finding"]!=packet["finding"] or not isinstance(reason,str)
                or not reason.strip() or "\n" in reason.strip() or len(reason)>400):
            raise Refused("a finding closed without a filing needs its identity and a one-line reason in notFiled")
        return
    if packet.get("answerScope") and not (packet["answerScope"]["requirement"].get("full") and isinstance(spec,dict)
                                          and "requirement" in spec):
        from .question_hold import verify_scope
        return verify_scope(packet,action,spec,outcome)
    if outcome!="approved" or not isinstance(spec,dict) or set(spec)!={"finding","feature","milestone","labels","requirement","tasks"}:
        raise Refused("architect must provide a scoped debt Requirement with child Tasks")
    context=packet["context"]
    source=context["source"]
    if (action["cause"]!=spec["finding"] or spec["finding"]!=packet["finding"]
            or action["issue"]!=source.get("reportedOn",source["number"])
            or type(spec["feature"])!=int or spec["feature"] not in {row["number"] for row in context["features"]}
            or spec["milestone"] not in context["milestones"] or not isinstance(spec["labels"],list)
            or "debt" not in spec["labels"] or not set(spec["labels"])<=set(context["labels"])):
        raise Refused("debt filing must identify its source, an open Feature, milestone and registered debt labels")
    parser=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
    refusal=parser["debt_items_refusal"](spec,None if source.get("unknown") else source["number"])
    if refusal:
        raise Refused(refusal)


def idle_past_bound(cfg, observed, info, outbox, now):
    """A filing worker that sits at its prompt with nothing submitted, past the deadline every assignment has."""
    limit = cfg.get("acknowledgmentDeadlineSeconds") or 1800
    since = observed.get("sendClaimedAt") or observed.get("reservedAt")
    if (not info or info.get("state") != "live" or info.get("address") != observed.get("terminal") or since is None
            or (outbox / "settle.json").exists()):
        return False
    waiting = (info.get("status") or {}).get("state") == "done"
    return now >= since + (limit if waiting else 3 * limit)


def observe_filing_exit(cfg, store, observed, enabled, *, read=launch_info, clock=time.time, run=subprocess.run):
    from .worker_receipts import action_area, release_worker_grant
    tip, state = store.read()
    receipt = observed["id"]
    owner = state.get("owner") or {}
    if (not enabled() or state["project"] != cfg["project"] or owner.get("machine") != cfg["machine"]
            or state["epoch"] != observed["epoch"] or state["actions"].get(receipt) != observed
            or observed["stage"] != "backlog-filing" or observed["status"] not in {"launched","acknowledged"}):
        return
    outbox = action_area(cfg, receipt) / "outbox"
    if not outbox.is_dir():
        return
    action = state["actions"][receipt]
    if not action.get("filingExitConfirmed"):
        info = read(receipt, worker_launch_parent(state, receipt), cfg["worktree"])
        since = observed.get("sendClaimedAt") or observed.get("reservedAt")
        if (info is None and since is not None and int(clock()) >= since + GONE_AFTER
                and not (outbox / "settle.json").exists() and enabled()):
            # No terminal carries this session any more and it submitted nothing: it can never settle by itself. Its
            # turn ends so that it stops holding a filing slot, and the next turn starts.
            release_worker_grant(outbox.parent, cfg["project"], receipt)
            action.update(status="settled", disposition="exhausted" if observed["ordinal"] >= 5 else "interrupted",
                          terminalGone=True)
            store.append(tip, state)
            return
        if idle_past_bound(cfg, observed, info, outbox, int(clock())) and enabled():
            # An idle session is never left open: the turn ends, its terminal closes and the next turn starts.
            for verb in ("kill", "rm"):
                run(["hc", verb, info["address"]], text=True, capture_output=True, timeout=15)
            release_worker_grant(outbox.parent, cfg["project"], receipt)
            action.update(status="settled", disposition="exhausted" if observed["ordinal"] >= 5 else "interrupted",
                          idleClosed=True)
            store.append(tip, state)
            return
    if observed["status"] != "launched" or (outbox / "ack.json").exists():
        return
    if not action.get("filingExitConfirmed"):
        if (not info or info["address"] != observed["terminal"] or info["state"] != "finished"
                or (outbox / "ack.json").exists() or not enabled()):
            return
        action["filingExitConfirmed"] = True
        tip = store.append(tip, state)
    if not enabled():
        return
    release_worker_grant(outbox.parent, cfg["project"], receipt)
    action.update(status="settled", disposition="exhausted" if observed["ordinal"] >= 5 else "interrupted")
    store.append(tip, state)


def close_unfiled(store,identity,item,reason):
    for _ in range(8):
        tip,state=store.read()
        current=state.get("incidentalFindings",{}).get(identity)
        if current!=item:
            return
        current.update(status="filed",notFiled=reason)
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue


FILING_SESSIONS=2
GONE_AFTER=300


def filing_sessions(state):
    """The backlog-filing sessions of this project that have not settled."""
    return sum(1 for row in state.get("actions",{}).values()
               if row.get("stage")=="backlog-filing" and row.get("status")!="settled")


def answer_filing_waits(state):
    """Whether work an owner's answer needs still waits for its filing session: debt filings start after it."""
    busy={row.get("cause") for row in state.get("actions",{}).values()
          if row.get("stage")=="backlog-filing" and row.get("status")!="settled"}
    return any(item.get("answerScope") and item["status"]=="awaiting-architect" and identity not in busy
               for identity,item in state.get("incidentalFindings",{}).items())


def assign_filing(cfg,store,binding,identity,enabled,capacity,*,context=filing_context):
    from .effects import deliver
    from .harness import launch_argv
    from .pull_review import review_checkout
    from .reviewer_launch import send_reviewer
    from .train_source import git
    _,state=store.read()
    item=state["incidentalFindings"][identity]
    if item["status"]!="awaiting-architect" or not enabled() or state["owner"]["machine"]!=cfg["machine"]:
        return
    stage="backlog-filing"
    history=state["stages"].get(f'{item["issue"]}/{stage}',[])
    for key in reversed(history):
        prior = state["actions"][key]
        if key in item.get("resession",[]):
            # That session's decision was withdrawn: the finding gets a new one.
            continue
        if prior["status"] != "settled":
            observe_filing_exit(cfg, store, prior, enabled)
            return
        if prior["cause"] == identity and prior.get("disposition") == "exhausted":
            # Five filing turns produced nothing to file. The finding is closed with that record, not left waiting.
            close_unfiled(store, identity, item, "five filing turns ended without a filing")
            return
        if prior["cause"] == identity and prior.get("disposition") != "interrupted":
            return
    # Filing sits beside the issue teams and never waits for a delivery slot; its own bound keeps a burst of
    # findings from opening a session each. A finding past the bound starts when an earlier filing settles.
    if filing_sessions(state)>=FILING_SESSIONS or (not item.get("answerScope") and answer_filing_waits(state)):
        return
    storage=Path(cfg["witness"]).with_suffix(".incidental-evidence")
    packet=dict(finding=identity,observation=json.loads(read_plan(storage,item["digest"])),
                context=context(binding,item["issue"],reporter=reporting_task(state,item["issue"])))
    if item.get("answerScope"):
        from .question_hold import scope_packet
        packet["answerScope"]=scope_packet(cfg,state,binding,item)
    evidence=save_bytes(storage,canonical(packet))
    spec=cfg["targets"].get(stage) or cfg["targets"]["completion"]
    brief=("Read /run/process-grant/packet.json and the project's issue templates. File one independently "
           "verifiable debt outcome under the relevant open Feature. Submit settle approved <filing.json> "
           "with finding, feature, milestone, labels including debt, requirement {title,body}, "
           "and tasks [{title,body}]. Cite the originating Task (the packet's source number; when the source says unknown, "
           "cite none and write a Source line saying the source is unknown). Each item needs one observable criterion. "
           "Use the normal body templates. Write @requirement for the new parent number in child bodies. "
           "The packet's openDebt lists every open debt item: when one already covers this outcome, in any "
           "words, file nothing and settle notFiled naming its number. "
           "When a Task cannot start until earlier Tasks of your list are done, give it after: [their positions, "
           "counted from 1]; the broker links them as its blockers. "
           "The broker computes placement. Supply no iteration and no issue numbers as blockers. "
           "When there is nothing to file because the observation is already resolved in this checkout, is a "
           "duplicate of an open issue, or cannot be reproduced, submit settle approved <filing.json> holding only "
           "finding and notFiled, a one-line reason. Always settle: never stop to ask and never wait for a decision.")
    if item.get("answerScope"):
        from .question_hold import SCOPE_BRIEF as brief
    command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
    def admit(live,*args):
        if not enabled() or live["owner"]!=state["owner"] or live["incidentalFindings"].get(identity)!=item:
            raise Refused("backlog assignment lost its receipt or owner")
        if filing_sessions(live)>=FILING_SESSIONS or (not item.get("answerScope") and answer_filing_waits(live)):
            raise Refused("two backlog filings are already open, or an owner's answer waits for its filing")
        action=reserve(live,*args)
        action["evidence"]=evidence
        return action
    with review_checkout(binding) as checkout:
        head=git(checkout["root"],"rev-parse","HEAD")
        return deliver(store,item["issue"],stage,identity,state["epoch"],
                       lambda action:send_reviewer(cfg,store,enabled,checkout,head,spec,command,
                           {"packet.json":canonical(packet)},action,writable=False),admit=admit)


def criterion_of(body):
    parser=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
    rows=parser["parse"](body)
    return " ".join(rows[0]["text"].split()) if len(rows)==1 else None


def sibling_criteria(body):
    from .requirement_context import native
    rows=native("criteria.py")["parse"](body)
    texts=[" ".join(r["text"].split()) for r in rows]
    return texts[0] if len(texts)==1 else texts


def requirement_children(binding,feature,read=query):
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/issues/{feature}/sub_issues?per_page=100'])
    return [row for page in pages for row in page if (row.get("type") or {}).get("name")=="Requirement"]


def debt_children(binding,feature,read=query):
    return [row for row in requirement_children(binding,feature,read) if "debt" in [label["name"] for label in row["labels"]]]


def open_debt_requirement(cfg,store,binding,identity,proposal,enabled,*,children=debt_children,
                          prepare=creation_inputs,send=create_remote):
    """Recover the native writer's typed creation step without repeating a GitHub mutation."""
    storage=Path(cfg["witness"]).with_suffix(".incidental-evidence")
    _,state=owned_state(cfg,store,binding,enabled)
    item=state.get("incidentalFindings",{}).get(identity,{})
    if item.get("status") not in {"ready-to-file","filed"}:
        raise Refused("debt filing requires a signed architect assessment")
    spec=json.loads(read_plan(storage,item["assessment"]))
    return reserve_requirement(cfg,store,binding,identity,proposal,enabled,spec,children,prepare,send)


def check_proposal(spec,proposal,identify):
    """The native specification must equal the architect handoff; return its single written criterion."""
    req=spec["requirement"]
    if (proposal.get("feature")!=spec["feature"] or proposal.get("title")!=req["title"] or proposal.get("body")!=req["body"]
            or sorted(proposal.get("labels",[]))!=sorted(spec["labels"]) or proposal.get("milestone")!=spec["milestone"]
            or type(proposal.get("tasks"))!=int or proposal["tasks"]!=len(spec["tasks"])
            or not (proposal.get("iteration") is None or isinstance(proposal["iteration"],str))):
        raise Refused("native debt specification differs from the architect handoff")
    criterion=identify(req["body"])
    if not criterion:
        raise Refused("debt outcome requires one written criterion")
    return criterion


def match_requirement(entry,observed,criterion,identify,identity,prefix,*,now=None):
    """Classify the hosted Requirements against the ledger entry: ('reuse'|'adopt'|'create', record).

    A reserved creation that never showed under the Feature was never made, as when GitHub was unreachable for
    its send. Once it is overdue it is matched as if nothing had been reserved, and is created again."""
    if entry and entry.get("number"):
        row=next((r for r in observed if r["number"]==entry["number"]),None)
        if not row or identify(row["body"])!=criterion:
            raise Refused("original debt Requirement or its placement under the Feature changed")
        return "reuse",dict(entry,reuse=entry["finding"]!=identity or entry.get("adopted",False))
    matches=[r for r in observed if identify(r["body"])==criterion]
    if entry:
        marker=prefix+entry["token"]+" -->\n\n"
        marked=[r for r in matches if r["body"].startswith(marker) and r["user"]["id"]==entry["author"]]
        from .task_create import overdue
        if not marked and not overdue(entry,time.time() if now is None else now):
            raise Refused("pending debt Requirement creation awaits hosted readback")
        matches=marked or matches
        entry=entry if marked else None
    if len(matches)>1:
        raise Refused("multiple existing Requirements claim the same debt outcome")
    if matches:
        return "adopt",dict(entry or dict(finding=identity,adopted=True),number=matches[0]["number"])
    return "create",None


def confirm_reservation(live,state,ledger,key,entry):
    """The reservation made before creation must still be the journal's current one."""
    if live["epoch"]!=state["epoch"] or live.get(ledger,{}).get(key)!=entry:
        raise Refused("debt filing reservation changed before creation")


def reserve_requirement(cfg,store,binding,identity,proposal,enabled,spec,children,prepare,send,*,planning=False,guard=None,
                        identify=criterion_of):
    feature=spec["feature"]
    req=spec["requirement"]
    criterion=check_proposal(spec,proposal,identify)
    key=hashlib.sha256(canonical([binding["slug"],feature,criterion])).hexdigest()
    ledger="plannedRequirements" if planning else "debtRequirements"
    prefix="<!-- process-planning:" if planning else "<!-- process-debt:"
    # The hosted reads (the Feature's children, the creation inputs) take longer than the journal stands still, and
    # neither reads the journal. Each is made outside a journal read, and each journal write re-reads the journal and
    # appends at once: a busy journal then costs a retry of the write, never another hosted read, and never the filing.
    prepared=None
    def write(entry,record):
        """Put `record` where the ledger holds `entry`; false when the ledger moved and the hosted state is read again."""
        for _ in range(16):
            tip,state=owned_state(cfg,store,binding,enabled)
            if guard:
                guard(state)
            if state.setdefault(ledger,{}).get(key)!=entry:
                return None
            state[ledger][key]=record
            try:
                store.append(tip,state)
                return state
            except Conflict:
                continue
        raise Conflict("debt Requirement needs journal reconciliation")
    with requirement_lock(cfg,feature):
        for _ in range(12):
            observed=children(binding,feature)
            _,state=owned_state(cfg,store,binding,enabled)
            if guard:
                guard(state)
            entry=state.get(ledger,{}).get(key)
            if planning and "debt" in spec["labels"] and any(identify(row["body"])==criterion and
                    "debt" not in {label["name"] for label in row.get("labels",[])} for row in observed):
                raise Refused("matching Requirement lacks the debt classification required for placement")
            action,record=match_requirement(entry,observed,criterion,identify,identity,prefix)
            if action=="reuse":
                return record
            if action=="adopt":
                # The Requirement this filing created (its token) or one that already claims the outcome is read
                # back from the tracker and recorded: this is the reconciliation of a create whose record was lost.
                if write(entry,record):
                    return dict(record,reuse=record["finding"]!=identity or record.get("adopted",False))
                continue
            if prepared is None:
                prepared=prepare(binding,feature,proposal,kind="Requirement",parent_kind="Feature")
            author,fields=prepared
            reserved=dict(finding=identity,author=author,token=secrets.token_hex(24),iteration=proposal["iteration"],
                          sentAt=int(time.time()))
            state=write(entry,reserved)
            if not state:
                continue
            entry=reserved
            _,live=owned_state(cfg,store,binding,enabled)
            if guard:
                guard(live)
            confirm_reservation(live,state,ledger,key,entry)
            send(binding,feature,fields,prefix+entry["token"]+" -->\n\n"+req["body"],kind="Requirement")
    raise Conflict("debt Requirement needs journal reconciliation")


def filing_child(binding,parent,body,read=query):
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/issues/{parent}/sub_issues?per_page=100'])
    wanted=criterion_of(body)
    matches=[row["number"] for page in pages for row in page if (row.get("type") or {}).get("name")=="Task"
             and wanted and criterion_of(row["body"])==wanted]
    if len(matches)>1:
        raise Refused("multiple existing Tasks claim the same debt outcome")
    return matches[0] if matches else None


def with_ticking(body):
    """The Task body with its acceptance criteria closed by the Task template's ticking paragraph, which the architect's
    body may lack or word differently. The paragraph is read from the writer's own template, never copied here."""
    from .requirement_context import native
    new=native("new_issue.py")
    lines=body.split("\n")
    start=next((n for n,line in enumerate(lines) if line.strip()=="### Acceptance criteria"),None)
    if start is None:
        return body
    end=next((n for n in range(start+1,len(lines)) if lines[n].startswith("### ")),len(lines))
    blocks=new["paragraphs"]("\n".join(lines[start+1:end]))
    if blocks and not blocks[-1][0].startswith("- "):
        blocks.pop()
    closed=["\n".join(block) for block in blocks]+[new["ticking_paragraph"]()]
    return "\n".join([*lines[:start+1],"","\n\n".join(closed),"",*lines[end:]])


from .lane_default import with_lane  # one Lane default for every filing path


def writer_reason(stderr):
    """What the writer refused, from its error text: its own `new-issue: <reason>` lines. The usage it prints beside a refusal and the
    command line a failed step echoes are not the reason; with no such line the text that is neither is kept."""
    lines=[" ".join(line.split()) for line in stderr.splitlines() if line.strip()]
    own=[line for line in lines if line.startswith("new-issue:")]
    if own:
        return " ".join(own)
    return " ".join(line for line in lines if not line.startswith("usage:") and "--milestone <title>" not in line
                    and not re.match(r"(gh|git|python3?|/\S+) \S+.* --\S+",line))


def file_native(binding,identity,spec,kind,parent,row,*,check_only=False,planning=False,recover=False,gap=None):
    root=Path(binding["root"]).resolve(strict=True)
    writer=registered_program(binding, "newIssue")
    with tempfile.TemporaryDirectory() as tmp:
        body=Path(tmp)/"body.md"
        body.write_text(with_ticking(with_lane(row["body"])) if kind=="Task" and not planning else
                        with_lane(row["body"]) if kind=="Task" else row["body"])
        launcher=argv_for(writer)
        args=[*launcher,row["title"],body,"Asked" if kind=="Question" else "Todo","--kind",kind,
              "--milestone",spec["milestone"],"--parent",str(parent)]
        if check_only:
            args.insert(len(launcher),"--check-only")
        if kind=="Question":
            args[len(launcher):len(launcher)]=["--product-question",identity]
        for label in spec["labels"]:
            args.extend(["--label",label])
        if kind=="Requirement":
            args.extend(["--tasks",str(len(spec["tasks"]))])
        for blocker in row.get("blockers",[]):
            args.extend(["--blocked-by",str(blocker)])
        env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root))
        env.pop("PROCESS_DEBT_FINDING",None)
        env.pop("PROCESS_RESUME_PLANNED_TASK",None)
        env.pop("PROCESS_ACCEPTANCE_GAP",None)
        if gap and kind=="Task":
            env["PROCESS_ACCEPTANCE_GAP"]=f"{gap['identity']}:{gap['criterion']}"
        env.pop("PROCESS_PLANNED_REQUIREMENT",None)
        if planning and kind=="Requirement":
            env["PROCESS_PLANNED_REQUIREMENT"]=identity
        if planning and recover and kind=="Task":
            env["PROCESS_RESUME_PLANNED_TASK"]="1"
        if kind!="Question" and not planning:
            env["PROCESS_DEBT_FINDING"]=identity
        result=subprocess.run(args,cwd=root,env=env,
                              text=True,capture_output=True,timeout=900,stdin=subprocess.DEVNULL)
        if result.returncode:
            # The writer prints its reason first and its usage after it: the reason is what is kept.
            said=writer_reason(result.stderr)[:300] if isinstance(getattr(result,"stderr",None),str) else ""
            error=Refused(f"registered {'product' if kind=='Question' else 'debt'} {kind} writer needs readback "
                          f"(exit {result.returncode})"+(": "+said if said else ""))
            # Exit 2 is the writer's refusal of what it was given: the same arguments are refused again.
            error.arguments=result.returncode==2
            raise error
        if check_only:
            return
        found=re.findall(r"^(?:Created #(\d+):|Reused (?:debt|planned) Requirement #(\d+) \()",result.stdout,re.MULTILINE)
        if len(found)!=1:
            raise Refused("registered issue writer did not identify one filed item")
        return int(found[0][0] or found[0][1])


def advance_filing(cfg,store,binding,identity,enabled,*,write=file_native,child=filing_child,measure=None,validate=file_native):
    storage=Path(cfg["witness"]).with_suffix(".incidental-evidence")
    tip,state=owned_state(cfg,store,binding,enabled)
    initial=state["incidentalFindings"][identity]
    if initial["status"]!="ready-to-file":
        return
    spec=json.loads(read_plan(storage,initial["assessment"]))
    if isinstance(spec.get("tasks"),list):
        # A Task written without a valid Lane line gets the default lane: no filing is refused for it.
        spec["tasks"]=[dict(row,body=with_lane(row["body"])) if isinstance(row,dict) and "body" in row else row for row in spec["tasks"]]
    def current():
        tip,state=owned_state(cfg,store,binding,enabled)
        item=state["incidentalFindings"][identity]
        if item["assessment"]!=initial["assessment"] or item["status"]!="ready-to-file":
            raise Refused("backlog filing authorization changed")
        return tip,state,item
    def checkpoint(name,value):
        for _ in range(8):
            tip,state,item=current()
            if item.get(name)==value:
                return
            item[name]=value
            try:
                store.append(tip,state)
                return
            except Conflict:
                continue
        raise Conflict("filing checkpoint needs journal reconciliation")
    if spec.get("notFiled"):
        checkpoint("notFiled",spec["notFiled"])
        checkpoint("status","filed")
        return
    parent=initial.get("requirement")
    if not parent:
        validate(binding,identity,spec,"Requirement",spec["feature"],spec["requirement"],check_only=True)
        for row in spec["tasks"]:
            validate(binding,identity,spec,"Task",1,dict(row,body=row["body"].replace("@requirement","#1")),check_only=True)
        current()
        parent=write(binding,identity,spec,"Requirement",spec["feature"],spec["requirement"])
        checkpoint("requirement",parent)
    for index,row in enumerate(spec["tasks"]):
        _,_,item=current()
        numbers=item.get("tasks",[])
        body=row["body"].replace("@requirement","#"+str(parent))
        existing=child(binding,parent,body)
        if index<len(numbers):
            if existing!=numbers[index]:
                raise Refused("an already filed child changed before the backlog handoff")
            continue
        pending=item.get("childIntent") or {}
        if pending.get("index")!=index:
            pending=dict(index=index,existing=existing)
            checkpoint("childIntent",pending)
        if pending["existing"]:
            if existing!=pending["existing"]:
                raise Refused("existing matching child changed during backlog filing")
            number=existing
        else:
            # Native create-task reuses an interrupted creation and completes its project fields.
            # A Task's `after` names earlier Tasks of the filing: they are filed, so they become its blockers.
            blocked=dict(blockers=[numbers[n-1] for n in row["after"]]) if row.get("after") else {}
            number=write(binding,identity,spec,"Task",parent,dict(row,body=body,**blocked))
        if child(binding,parent,body)!=number:
            raise Refused("native child Task creation needs independent readback")
        checkpoint("tasks",[*numbers,number])
    if measure is None:
        from .requirement_size import requirement_size
        measure=requirement_size
    actual=measure(binding,parent)
    _,_,item=current()
    if actual["overLimit"] or actual["otherIteration"] or not set(item["tasks"])<=set(actual["tasks"]):
        raise Refused("filed debt Tasks must fit their parent Requirement and share its placement")
    checkpoint("status","filed")


# How long a Question the writer refused for its arguments waits before the same filing is tried again.
QUESTION_RETRY=1800


class DebtService:
    def __init__(self,cfg,store,enabled,capacity,session_enabled=None):
        self.cfg,self.store,self.enabled,self.capacity=cfg,store,enabled,capacity
        self.session_enabled=session_enabled
        self.pool=ThreadPoolExecutor(max_workers=1)
        self.future=None
        self.next_at=0

    def advance(self):
        from .config import project_binding
        from .pull_review import review_checkout
        if not self.enabled():
            return
        _,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
            return
        if self.session_enabled and self.session_enabled():
            from .question_sweep import advance_sweep
            waits=self.__dict__.setdefault("sweepWaits",{})
            retries=self.__dict__.setdefault("sweepRetries",{})
            for slot,job in state.get("jobs",{}).items():
                if job["job"]=="question-sweep" and job["state"]!="complete":
                    # A slot the tracker could not answer is tried again after a growing wait, up to ten minutes.
                    if time.time()<retries.get(slot,(0,0))[1]:
                        continue
                    try:
                        advance_sweep(self.cfg,self.store,project_binding(self.cfg["worktree"]),slot,
                                      self.session_enabled,self.capacity)
                        waits.pop(slot,None)
                        retries.pop(slot,None)
                    except Exception as error:  # one malformed item never stops the others served in this pass
                        from .question_sweep import waits_on
                        failed=retries.get(slot,(0,0))[0]+1
                        retries[slot]=(failed,time.time()+min(600,15*2**min(failed,6)))
                        # Said when it starts and when its reason changes, not once a pass while it lasts.
                        reason=waits_on(error)
                        if waits.get(slot)!=reason:
                            waits[slot]=reason
                            print(f"Question sweep pending {slot}: {reason}",file=sys.stderr,flush=True)
        if time.time()>=self.__dict__.get("duplicatesAt",0):
            self.duplicatesAt=time.time()+60
            try:
                from .rulings import close_duplicates
                close_duplicates(self.cfg,self.store,project_binding(self.cfg["worktree"]),self.enabled)
                from .rulings import close_resolved,ruling_faults
                close_resolved(self.cfg,self.store,project_binding(self.cfg["worktree"]),self.enabled,
                               self.__dict__.setdefault("resolvedSeen",set()))
                ruling_faults(self.cfg,self.store.read()[1],self.__dict__.setdefault("rulingFaults",{}),time.time())
            except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
                print("Duplicate Question check pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)
        try:
            from .requirement_acceptance import advance as accept_requirements
            accept_requirements(self.cfg,self.store,project_binding(self.cfg["worktree"]),self.enabled,self.capacity,
                                memory=self.__dict__.setdefault("acceptanceAt",{}))
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
            print("Requirement acceptance pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)
        try:
            from .requirement_drive import drive
            drive(self.cfg,self.store,project_binding(self.cfg["worktree"]),self.enabled,self.capacity,
                  memory=self.__dict__.setdefault("driveAt",{}))
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
            print("Requirement correction drive pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)
        refused=self.__dict__.setdefault("refusedQuestions",{})
        for identity,item in state.get("productQuestions",{}).items():
            if item["status"] in ("filed","dropped"):
                refused.pop(identity,None)
                continue
            if time.time()<refused.get(identity,("",0))[1]:
                # The writer refused these arguments: they are not sent again unchanged each pass.
                continue
            try:
                binding=project_binding(self.cfg["worktree"])
                if binding["slug"]!=state["project"]:
                    raise Refused("Question filing belongs to another project")
                with review_checkout(binding) as source:
                    advance_question_filing(self.cfg,self.store,source,identity,self.enabled,file_native)
                refused.pop(identity,None)
            except Exception as error:  # one malformed item never stops the others served in this pass
                if getattr(error,"arguments",False):
                    # Said once for each reason, and tried again later: a kit or tracker change can lift it.
                    if refused.get(identity,("",0))[0]!=str(error):
                        print(f"Product Question for Task #{item.get('issue')} ({identity[:12]}) cannot be filed: {error}. "
                              f"Its Task waits on it and no owner is asked until it is filed; it is tried again every "
                              f"{QUESTION_RETRY//60} minutes. This is a defect in the process",file=sys.stderr,flush=True)
                    refused[identity]=(str(error),time.time()+QUESTION_RETRY)
                    continue
                print("Product Question filing pending",identity,fault(error),*([str(error)] if isinstance(error,Refused) else []),
                      file=sys.stderr,flush=True)
        try:
            from .question_hold import release_asked
            release_asked(self.cfg,self.store,state,self.enabled)
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
            print("Filing held for the owner's Question not checked",fault(error),file=sys.stderr,flush=True)
        # Work an owner's answer needs is filed ahead of debt: a held Task waits on it.
        for identity,item in sorted(state.get("incidentalFindings",{}).items(),key=lambda row:not row[1].get("answerScope")):
            if item["status"]=="filed":
                continue
            binding=project_binding(self.cfg["worktree"])
            if binding["slug"]!=state["project"]:
                raise Refused("backlog filing belongs to another project")
            if not board_action_enabled(binding["project"], "newIssue"):
                return
            try:
                if item["status"]=="ready-to-file" and item.get("answerScope"):
                    from .question_hold import file_scope
                    file_scope(self.cfg,self.store,binding,identity,self.enabled)
                elif item["status"]=="ready-to-file":
                    with review_checkout(binding) as source:
                        advance_filing(self.cfg,self.store,source,identity,self.enabled)
                elif item["status"]=="awaiting-architect":
                    assign_filing(self.cfg,self.store,binding,identity,self.enabled,self.capacity)
            except Exception as error:  # one malformed item never stops the others served in this pass
                from .task_create import say_changed
                say_changed(("filing",identity)," ".join(["Backlog filing pending",identity,fault(error),
                                                          *([str(error)] if isinstance(error,Refused) else [])]))

    def poll(self):
        if time.monotonic()<self.next_at or (self.future and not self.future.done()):
            return
        if self.future:
            try:
                self.future.result()
            except Exception as error:
                print("Backlog service pending",fault(error),file=sys.stderr,flush=True)
        self.next_at=time.monotonic()+15
        self.future=self.pool.submit(self.advance)

    def close(self):
        self.pool.shutdown(wait=True)
