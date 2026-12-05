"""Transfer native ownership into the siblings of a signed Requirement split."""
import json
from pathlib import Path
import re
import subprocess

from .authority import canonical
from .blockers import blocker_report
from .dispatch import Refused
from .iteration import iteration_membership
from .journal import Conflict
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .requirement_context import native,written_scope
from .requirement_size import requirement_size
from .requirement_split import file_siblings,pinned_writer,signed_siblings
from .task_links import owned_state,requirement_lock
from .tracker import query
from .train_source import git


def native_issue(binding,n):
    path=f"repos/{binding['slug']}/issues/"
    def verified(row):
        if (type(row.get("number"))!=int or row["number"]<1 or
                row.get("url","").casefold()!=("https://api.github.com/"+path+str(row["number"])).casefold()):
            raise Refused("split issue belongs to another repository")
        return row
    issue=verified(query(["api",path+str(n)]))
    parent=verified(query(["api",path+str(n)+"/parent"]))
    placement=iteration_membership(binding,n)
    if issue["number"]!=n or placement is None:
        raise Refused("split needs current native issue identity and placement")
    return dict(number=n,kind=(issue.get("type") or {}).get("name"),parent=parent["number"],
                title=issue["title"],body=issue["body"],state=issue["state"],iteration=placement["title"])


def sizing_gaps(state,binding,number,context,observe):
    def exceeds(row):
        size=row["size"]
        capacity=row.get("capacity")
        return (size["proposedCount"]>10 or bool(size["otherIteration"]) or bool(capacity and
                (not capacity["fits"] or (row.get("workload",{}).get("longestKnownMinutes") or 0)>capacity["durationDays"]*24*60)))
    if exceeds(context):
        return []  # This Requirement needs its own assessment to repair the oversized scope.
    related={number}
    groups=[{int(n),*row["numbers"]} for n,row in state.get("requirementSplits",{}).items() if row["status"]=="complete"]
    groups.extend(set(g) for g in state.get("requirementSplitGroups",{}).values())
    while True:
        expanded=related.union(*(g for g in groups if g & related))
        if expanded==related:
            break
        related=expanded
    gaps=[]
    for n in sorted(related-{number}):
        other=observe(binding,n)
        if exceeds(other):
            gaps.append(dict(issue=n,reason=f"sibling Requirement #{n} exceeds its measured single-iteration scope"))
    return gaps


def retained_text(raw,scope,groups,receipt):
    parser=native("criteria.py")
    lines=raw.splitlines(keepends=True)
    found=parser["criterion_lines"](lines)
    if len([line for line in lines if parser["HEADING"].match(line.rstrip("\r\n"))])!=1 or parser["malformed"](raw):
        raise Refused("split requires one well-formed source acceptance section")
    nl=parser["newline"](raw)
    active={old:i for i,old in enumerate(scope["originalCriteria"],1)}
    for index,n,text,tick in found:
        if (tick or str(n) in parser["ledger"](raw)) and active.get(n)!=n:
            raise Refused(f"source criterion {n} has QA evidence requiring reconciliation before its ownership changes")
        if n not in active:
            lines[index]=""
        elif active[n]!=n:
            lines[index]=f"- [ ] {active[n]}. {text}{nl}"
    body="".join(lines)
    sections=re.split(r"(?=^###\s)",body,flags=re.MULTILINE)
    positions=[i for i,s in enumerate(sections) if s.splitlines() and s.splitlines()[0].strip().casefold()=="### outcome"]
    if len(positions)>1:
        raise Refused("source Requirement has ambiguous Outcome sections")
    outcome=f"### Outcome{nl}{nl}{scope['title']}{nl}{nl}"
    if positions:
        sections[positions[0]]=outcome
    else:
        sections.insert(0,outcome)
    body="".join(sections)
    if parser["raw_ledger"](raw):
        body=parser["with_ledger"](body,parser["ledger"](raw),list(range(1,len(active)+1)))
    body+=f"{nl}### Requirement split{nl}{nl}<!-- process-split:{receipt} -->{nl}"
    for group in groups:
        owners=", ".join(str(n) for n in group["originalCriteria"])
        if owners:
            body+=f"- Original criteria {owners}: #{group['requirement']}.{nl}"
        else:
            citations=", ".join(f"Task #{r['task']} criterion {r['criterion']}" for r in group["supports"])
            body+=f"- Supporting criteria {citations}: #{group['requirement']}.{nl}"
    if [r["text"] for r in parser["parse"](body)]!=[r["text"] for r in parser["parse"](scope["body"])]:
        raise Refused("retained Requirement lost original written criteria")
    return body


def project_edit(source,verb,n,value):
    root=Path(source["root"]).resolve(strict=True)
    relative=Path(source["project"]["scripts"]["editIssue"])
    script=(root/relative).resolve(strict=True)
    if relative.is_absolute() or not script.is_relative_to(root):
        raise Refused("hierarchy changes require the registered native writer")
    args=[script,verb,str(n)]
    if verb=="scope":
        args.append("-")
    else:
        args.append(str(value) if value is not None else "none")
    result=subprocess.run(args,input=canonical(value) if verb=="scope" else b"",capture_output=True,cwd=root,timeout=900)
    if result.returncode:
        raise Refused(f"native {verb} operation on #{n} requires readback (exit {result.returncode})")


def transfer(cfg,store,binding,parent,receipt,enabled,*,file=file_siblings,decision=signed_siblings,
             inspect=native_issue,size=requirement_size,checkout=review_checkout,write=project_edit,dependencies=blocker_report):
    archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
    epoch=owned_state(cfg,store,binding,enabled)[1]["epoch"]
    def current():
        tip,state=owned_state(cfg,store,binding,enabled)
        row=state.get("requirementSplits",{}).get(str(parent),{})
        action=state["actions"].get(receipt,{})
        if row.get("status")=="complete" and row["receipt"]!=receipt:
            row={}
        if (state["epoch"]!=epoch or state.get("retirement") or state["stages"].get(f"{parent}/requirement-review",[])[-1:]!=[receipt] or
                action.get("status")!="settled" or action.get("disposition")!="approved" or
                row and row["receipt"]!=receipt):
            raise Refused("Requirement transfer lost its signed scope")
        return tip,state,row
    def save(status,packet_id):
        for _ in range(8):
            tip,state,row=current()
            row.update(status=status,transfer=packet_id)
            if status=="complete":
                state.setdefault("requirementSplitGroups",{})[receipt]=[parent,*row["numbers"]]
            try:
                store.append(tip,state)
                return
            except Conflict:
                continue
        raise Conflict("Requirement transfer needs journal reconciliation")
    with requirement_lock(cfg,f"transfer-{parent}"):
        _,state,row=current()
        if not row.get("transfer"):
            groups=file(cfg,store,binding,parent,receipt,enabled)
            context,scopes,_=decision(cfg,store,binding,receipt,enabled)
            original=inspect(binding,parent)
            if (original["kind"]!="Requirement" or original["parent"]!=context["feature"]["number"] or
                    any(written_scope(original)[k]!=context["requirement"].get(k) for k in ("title","criteria","outcomes"))):
                raise Refused("original Requirement changed before transfer")
            source=dict(title=original["title"],body=original["body"])
            target=dict(title=scopes[0]["title"],body=retained_text(original["body"],scopes[0],groups,receipt))
            tasks={}
            requirements={}
            if len(groups)!=len(scopes):
                raise Refused("native sibling inventory differs from its signed assignments")
            for group,scope in zip(groups,scopes):
                if (group["tasks"]!=scope["tasks"] or group["originalCriteria"]!=scope["originalCriteria"]):
                    raise Refused("sibling inventory changed its signed Task or criterion owners")
                n=group["requirement"]
                remote=inspect(binding,n)
                if remote["kind"]!="Requirement" or remote["parent"]!=original["parent"]:
                    raise Refused("split sibling has lost its Feature parent")
                if n!=parent and (remote["title"]!=scope["title"] or written_scope(remote)["criteria"]!=
                        written_scope(dict(remote,body=scope["body"]))["criteria"]):
                    raise Refused("sibling has changed its outcome or acceptance criteria")
                requirements[str(n)]=dict(iteration=remote["iteration"],criteria=written_scope(remote)["criteria"],title=remote["title"])
                for child in group["tasks"]:
                    task=inspect(binding,child)
                    expected=next(t for t in context["tasks"] if t["number"]==child)
                    if (task["kind"]!="Task" or task["parent"]!=parent or
                            written_scope(task)["criteria"]!=expected["criteria"]):
                        raise Refused("existing Task identity or written criteria changed before transfer")
                    tasks[str(child)]=dict(target=n,iteration=task["iteration"],criteria=expected["criteria"],
                                           dependencies=expected.get("dependencies",[]))
            packet=dict(parent=parent,feature=original["parent"],before=source,after=target,groups=groups,
                        requirements=requirements,tasks=tasks,head=state["actions"][receipt]["inputHead"])
            packet_id=save_bytes(archive,canonical(packet))
            save("transferring",packet_id)
        else:
            packet_id=row["transfer"]
            packet=json.loads(read_plan(archive,packet_id))
            if row["status"]=="complete":
                return packet["groups"]
        with checkout(binding) as source:
            source=pinned_writer(source,packet["head"],git)
            apply_transfer(packet,binding,source,inspect,size,write,current,dependencies)
        save("complete",packet_id)
        return packet["groups"]


def apply_transfer(packet,binding,source,inspect,size,write,current,dependencies):
    parent=packet["parent"]
    owners={int(n):r for n,r in packet["requirements"].items()}
    tasks={int(n):r for n,r in packet["tasks"].items()}
    def owner(n):
        row=inspect(binding,n)
        if row["kind"]!="Requirement" or row["parent"]!=packet["feature"] or row["iteration"]!=owners[n]["iteration"]:
            raise Refused(f"Requirement #{n} changed its native parent or placement")
        if n==parent:
            if dict(title=row["title"],body=row["body"]) not in (packet["before"],packet["after"]):
                raise Refused("original Requirement was edited outside the split")
        elif row["title"]!=owners[n]["title"] or written_scope(row)["criteria"]!=owners[n]["criteria"]:
            raise Refused(f"sibling Requirement #{n} changed its delivery scope")
        return row
    def task(n,finished=False):
        wanted=tasks[n]
        dest=wanted["target"]
        row=inspect(binding,n)
        if (row["kind"]!="Task" or row["parent"] not in {parent,dest} or
                row["iteration"] not in {wanted["iteration"],owners[dest]["iteration"]} or
                written_scope(row)["criteria"]!=wanted["criteria"]):
            raise Refused(f"Task #{n} changed outside its signed transfer")
        def edges(rows):
            return sorted((r["repository"].casefold(),r["number"],r["type"],r["rule"] if finished else "") for r in rows)
        if edges(wanted["dependencies"])!=edges(dependencies(binding,n)["relationships"]):
            raise Refused(f"Task #{n} changed its native prerequisites")
        if finished and (row["parent"]!=dest or row["iteration"]!=owners[dest]["iteration"]):
            raise Refused(f"Task #{n} still needs its signed native placement")
        return row
    def inventory(finished=False):
        listed=[]
        for n in owners:
            owner(n)
            members=size(binding,n)
            if finished and (members["overLimit"] or members["otherIteration"] or
                    set(members["tasks"])!={t for t,r in tasks.items() if r["target"]==n}):
                raise Refused(f"sibling #{n} does not own exactly its signed Tasks in one placement")
            listed.extend(members["tasks"])
        if sorted(listed)!=sorted(tasks):
            raise Refused("the native sibling hierarchy gained or lost a direct Task")
        for n in tasks:
            task(n,finished)
    inventory()
    for n,wanted in tasks.items():
        dest=wanted["target"]
        placement=owners[dest]["iteration"]
        row=task(n)
        if row["iteration"]!=placement:
            current()
            owner(dest)
            write(source,"iteration",n,placement)
            if task(n)["iteration"]!=placement:
                raise Refused(f"Task #{n} iteration needs native readback")
        if row["parent"]!=dest:
            current()
            owner(dest)
            write(source,"sub-issue",dest,n)
            if task(n)["parent"]!=dest:
                raise Refused(f"Task #{n} parent needs native readback")
    inventory(True)
    original=owner(parent)
    if dict(title=original["title"],body=original["body"])!=packet["after"]:
        current()
        write(source,"scope",parent,dict(before=packet["before"],after=packet["after"]))
        original=owner(parent)
        if dict(title=original["title"],body=original["body"])!=packet["after"]:
            raise Refused("retained Requirement scope needs native readback")
