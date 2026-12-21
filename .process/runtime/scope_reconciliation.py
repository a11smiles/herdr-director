"""Apply a verified Business Analyst scope amendment through the registered issue writer."""
from .journal import turns
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote

from .authority import canonical
from .config import registered_program
from .dispatch import Refused
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .requirement_context import native
from .task_links import owned_state,requirement_lock
from .tracker import query
from .train_source import git
from .launch_argv import argv_for


def pending_scope(state,issue):
    return next((key for key,r in state.get("scopeReconciliations",{}).items()
                 if r["task"]==issue and r["status"]=="pending"),None)


def contribution_owners(binding,pr,revision,read,*,merged=False):
    from .manual_merge import MERGE
    from .requirement_size import collection
    owner,repo=binding["slug"].split("/")
    args=["api","graphql","-f","query="+MERGE,"-f","owner="+owner,"-f","repo="+repo,"-F","pr="+str(pr)]
    def fetch(cursor=None):
        response=read(args+(["-f","cursor="+cursor] if cursor else []))
        repository=(response.get("data") or {}).get("repository") or {}
        target=repository.get("pullRequest") or {}
        oid=(target.get("mergeCommit") or {}).get("oid") if merged else target.get("headRefOid")
        if (response.get("errors") or repository.get("nameWithOwner","").casefold()!=binding["slug"].casefold()
                or target.get("number")!=pr or oid!=revision or target.get("state")!=("MERGED" if merged else "OPEN")):
            raise Refused("contribution ownership changed before reconciliation")
        return target["closingIssuesReferences"]
    rows=collection(fetch(),fetch)
    return sorted(row["number"] for row in rows if row["repository"]["nameWithOwner"].casefold()==binding["slug"].casefold()
                  and (row.get("issueType") or {}).get("name")=="Task")


def narrow_body(body,packet,report,receipt):
    parser=native("criteria.py")
    lines=body.splitlines(keepends=True)
    headings=[i for i,line in enumerate(lines) if parser["HEADING"].match(line.rstrip("\r\n"))]
    found=parser["criterion_lines"](lines)
    written=[dict(number=n,text=text) for _,n,text,_ in found]
    if len(headings)!=1 or written!=packet["criteria"] or parser["malformed"](body):
        raise Refused("written Task criteria changed before reconciliation")
    if parser["ledger"](body) or any(tick for _,_,_,tick in found):
        raise Refused("scope reconciliation requires the existing QA evidence to be reconciled first")
    rows={c["criterion"]:c for c in report["criteria"]}
    if set(rows)!=set(range(1,len(found)+1)) or len(rows)!=len(report["criteria"]):
        raise Refused("prior-work assessment does not cover the Task criteria")
    states={c["status"] for c in rows.values()}
    if ("unresolved" in states or states=={"delivered"} or not states.intersection({"partial","delivered"})
            or any(c["inFlight"] for c in rows.values())):
        raise Refused("scope needs its recorded ownership, evidence or closure decision before narrowing")
    remaining=[]
    changes=[]
    delimiter=parser["newline"](body)
    for _,n,original,_ in found:
        row=rows[n]
        if row["text"]!=original:
            raise Refused("prior-work assessment differs from the current Task criterion")
        status=row["status"]
        text=row["remaining"] if status=="partial" else original
        if status!="delivered":
            if not isinstance(text,str) or not text.strip() or len(text.splitlines())!=1:
                raise Refused("remaining scope needs one observable written criterion")
            remaining.append(text)
        if status in {"partial","delivered"}:
            refs=row["implementation"]+row["verification"]
            if not refs:
                raise Refused("cannot narrow a criterion without verified source evidence")
            paths=sorted({r["path"] for r in refs})
            links=" ".join(f"https://github.com/{packet['repository']}/blob/{packet['revision']}/{quote(p)}" for p in paths)
            changes.append(f"- Original criterion {n} ({status}): {original}{delimiter}  {row['reason']} {links}")
    marker=f"<!-- process-prior-work:{receipt} -->"
    if marker in body:
        raise Refused("Task already contains this reconciliation receipt")
    active=delimiter.join(f"- [ ] {i}. {text}" for i,text in enumerate(remaining,1))
    lines[headings[0]]=(lines[headings[0]].rstrip("\r\n")+delimiter+delimiter+active+delimiter+delimiter
                       +"### Previous acceptance criteria"+delimiter)
    before="".join(lines)
    after=before+("" if before.endswith(delimiter) else delimiter)+delimiter+"### Prior-work reconciliation"+delimiter+delimiter
    after+=marker+delimiter+delimiter.join(changes)+delimiter
    if parser["raw_ledger"](body):
        after=parser["with_ledger"](after,{},list(range(1,len(remaining)+1)))
    if [c["text"] for c in parser["parse"](after)]!=remaining:
        raise Refused("revised criterion text did not survive native parsing")
    return after


def write_text(binding,verb,issue,body,head,fence):
    with review_checkout(binding) as source,tempfile.TemporaryDirectory() as tmp:
        root=Path(source["root"])
        if git(root,"rev-parse","HEAD")!=head:
            raise Refused("default branch moved before the Task amendment")
        program=registered_program(source, "editIssue")
        file=Path(tmp)/"body.md"
        file.write_bytes(body.encode())
        fence()
        try:
            subprocess.run([*argv_for(program),verb,str(issue),file],cwd=root,stdin=subprocess.DEVNULL,
                           capture_output=True,check=True,timeout=180)
        except subprocess.SubprocessError as error:
            raise Refused("registered Task amendment writer needs native readback") from error


def edit_body(binding,issue,body,head,fence):
    write_text(binding,"body",issue,body,head,fence)


def link_existing_owners(cfg,store,binding,issue,receipt,enabled,*,read=query,write=write_text,history=None):
    """Reference the native owner on the Task without adding a blocking edge or closing either issue."""
    from .journal import Conflict
    archive=Path(cfg["witness"]).with_suffix(".prior-work-evidence")
    with requirement_lock(cfg,issue):
        _,state=owned_state(cfg,store,binding,enabled)
        epoch=state["epoch"]
        def fence():
            _,live=owned_state(cfg,store,binding,enabled)
            action=live.get("actions",{}).get(receipt,{})
            if (live.get("retirement") or live["epoch"]!=epoch or live["stages"].get(f"{issue}/prior-work-review",[])[-1:]!=[receipt]
                    or action.get("status")!="settled" or action.get("disposition")!="approved" or action.get("issue")!=issue):
                raise Refused("open ownership requires the current signed prior-work assessment")
            return action
        action=fence()
        report=json.loads(read_plan(archive,action["assessment"]))
        packet=json.loads(read_plan(archive,action["evidence"]))
        heads={p["pr"]:p["head"] for c in report["criteria"] for p in c["inFlight"]}
        if history is None:
            from .source_owners import landed_source_owners
            def history():
                if not any(c["implementation"] or c["verification"] for c in report["criteria"]):
                    return []
                with review_checkout(binding) as source:
                    return list(landed_source_owners(binding,source["root"],packet,report,read=read))
        historical=history()
        landed={p["pr"]:p for c in historical for p in c["pulls"]}
        def owners():
            return {str(n):contribution_owners(binding,n,head,read) for n,head in sorted(heads.items())}
        observed=owners()
        key=hashlib.sha256(canonical([binding["slug"],issue])).hexdigest()
        result=dict(task=issue,owners=observed,landedSources=historical,next="continue-existing-pr" if heads else "no-open-contribution")
        if key not in state.get("existingOwnerLinks",{}) and all(issue in ns for ns in observed.values()) and not landed:
            return result
        marker=f"<!-- process-existing-owners:{key} -->"
        end="<!-- /process-existing-owners -->"
        text=[marker,"### Existing implementation",""]
        for pr,ns in observed.items():
            links=", ".join(f"#{n}" for n in ns) if ns else "no native closing Task recorded"
            text.append(f"- PR #{pr} ({links}).")
        for n,row in sorted(landed.items()):
            links=", ".join(f"#{i}" for i in row["tasks"]) or "no native closing Task recorded"
            text.append(f"- Merged PR #{n} ({links}), verified at {row['merge']}.")
        if not heads and not landed:
            text.append("The latest verified assessment identifies no open contribution.")
        text.append(end)
        path=f"repos/{binding['slug']}/issues/{issue}"
        def current_body():
            row=read(["api",path])
            if row.get("number")!=issue or row.get("state")!="open" or (row.get("type") or {}).get("name")!="Task":
                raise Refused("existing ownership needs its original open Task")
            body=row.get("body") or ""
            criteria=[dict(number=c["number"],text=c["text"]) for c in native("criteria.py")["parse"](body)]
            if criteria!=packet["criteria"]:
                raise Refused("Task criteria changed before linking existing work")
            return body
        def fresh():
            fence()
            if owners()!=observed:
                raise Refused("native Task ownership changed before linking the existing work")
            for n,r in landed.items():
                if contribution_owners(binding,n,r["merge"],read,merged=True)!=r["tasks"]:
                    raise Refused("native merged contribution ownership changed before publication")
        for _ in turns(store, 8):
            tip,live=owned_state(cfg,store,binding,enabled)
            records=live.setdefault("existingOwnerLinks",{})
            item=records.get(key)
            before=current_body()
            sep=native("criteria.py")["newline"](before)
            note=sep.join(text)
            if before.count(marker)!=before.count(end) or before.count(marker)>1:
                raise Refused("existing owner link has inconsistent markers")
            start=before.find(marker)
            stop=before.find(end,start) if start>=0 else -1
            if start>=0 and stop<start:
                raise Refused("existing owner link has inconsistent markers")
            old=before[start:stop+len(end)] if start>=0 else None
            digest=hashlib.sha256(note.encode()).hexdigest()
            old_digest=hashlib.sha256(old.encode()).hexdigest() if old else None
            status="published" if old==note else "pending"
            if old and old!=note and (not item or old_digest not in {item["note"],item.get("previous")}):
                raise Refused("existing ownership note contains a manual edit")
            if not old and item and item["status"]=="published":
                raise Refused("published ownership link was removed from its Task")
            record=dict(task=issue,receipt=receipt,status=status,note=digest,previous=old_digest)
            if status=="published" and item and item["status"]=="published" and item["note"]==digest:
                return result
            records[key]=record
            try:
                if item!=records[key]:
                    store.append(tip,live)
            except Conflict:
                continue
            if status=="pending":
                def unchanged():
                    fresh()
                    if current_body()!=before:
                        raise Refused("Task body changed before adding the owner link")
                unchanged()
                updated=before[:start]+note+before[stop+len(end):] if old else before+sep+sep+note+sep
                write(binding,"body",issue,updated,packet["revision"],unchanged)
                if note not in current_body():
                    raise Refused("existing ownership link awaits native readback")
        raise Refused("existing owner link needs journal reconciliation")


def reconcile_task(cfg,store,binding,issue,receipt,enabled,*,read=query,write=edit_body,observe=None):
    from .preparation import iteration_scope,preparation_task
    from .journal import Conflict
    archive=Path(cfg["witness"]).with_suffix(".prior-work-evidence")
    def owned():
        return owned_state(cfg,store,binding,enabled)
    def current_body():
        row=read(["api",f"repos/{binding['slug']}/issues/{issue}"])
        if row.get("number")!=issue or row.get("state")!="open" or (row.get("type") or {}).get("name")!="Task":
            raise Refused("Task amendment requires its current open native issue")
        return row.get("body") or ""
    def status_and_packet(packet):
        scope=iteration_scope(binding,packet["iteration"],read=read)
        item=next((r for r in scope["items"] if r["issue"]==issue),None)
        if not item or item["parent"]!=packet["parent"] or item["status"] not in {"Todo","Planned"}:
            raise Refused("Task moved or progressed beyond backlog reconciliation")
        return preparation_task(binding,scope,issue,read=read)
    with requirement_lock(cfg,issue):
        for _ in turns(store, 8):
            tip,state=owned()
            action=state["actions"].get(receipt) or {}
            if (action.get("issue")!=issue or action.get("stage")!="prior-work-review" or action.get("disposition")!="approved"
                    or action.get("status")!="settled" or not action.get("assessment")):
                raise Refused("Task amendment requires its settled signed prior-work assessment")
            packet=json.loads(read_plan(archive,action["evidence"]))
            records=state.setdefault("scopeReconciliations",{})
            record=records.get(receipt)
            if record and record["status"]=="published":
                return dict(task=issue,next="reassess-narrowed-task",receipt=receipt)
            before=current_body()
            if record:
                after=read_plan(archive,record["after"]).decode()
                if before==after:
                    record["status"]="published"
                    try:
                        store.append(tip,state)
                        return dict(task=issue,next="reassess-narrowed-task",receipt=receipt)
                    except Conflict:
                        continue
            if (state["stages"].get(f"{issue}/prior-work-review",[])[-1:]!=[receipt] or
                    any(str(issue) in state.get(key,{}) for key in ("tasks","migrationInventory","landedTasks"))):
                raise Refused("Task already has a different assessment or a registered delivery scope")
            current=(observe or status_and_packet)(packet)
            if current["digest"]!=packet["digest"] or any(r["state"]=="OPEN" for r in current["linkedPulls"]):
                raise Refused("Task or its PR ownership changed before amending scope")
            if not record:
                report=json.loads(read_plan(archive,action["assessment"]))
                after=narrow_body(before,packet,report,receipt)
                record=dict(task=issue,status="pending",before=save_bytes(archive,before.encode()),
                            after=save_bytes(archive,after.encode()))
                records[receipt]=record
                try:
                    store.append(tip,state)
                except Conflict:
                    continue
            if hashlib.sha256(before.encode()).hexdigest()!=record["before"]:
                raise Refused("Task body changed after the amendment was prepared")
            def fence():
                _,live=owned()
                if (live["epoch"]!=state["epoch"] or live.get("retirement") or live["scopeReconciliations"].get(receipt)!=record
                        or any(str(issue) in live.get(key,{}) for key in ("tasks","migrationInventory","landedTasks"))
                        or live["stages"].get(f"{issue}/prior-work-review",[])[-1:]!=[receipt] or current_body()!=before):
                    raise Refused("scope amendment ownership or Task body changed before publication")
                if (observe or status_and_packet)(packet)["digest"]!=packet["digest"]:
                    raise Refused("Task scope or contribution changed at publication")
            write(binding,issue,after,packet["revision"],fence)
            if current_body()!=after:
                raise Refused("scope amendment awaits exact native readback")
    raise Refused("scope amendment needs journal reconciliation")


BOX=re.compile(r"^- \[([ xX])\] (?:\d+[.)][ \t]+)?(.*)$")


def numbered_body(body):
    """The Task body with its acceptance criteria numbered in their written order, or None when the process may not
    do that itself: no criteria section, no criterion, a ticked box, or QA evidence already recorded against them."""
    lines=body.split("\n")
    start=next((i for i,line in enumerate(lines) if re.match(r"^###\s+Acceptance criteria\s*$",line.rstrip("\r"))),None)
    if start is None or "<!-- criteria-ledger" in body:
        return None
    count=0
    for index in range(start+1,len(lines)):
        text=lines[index].rstrip("\r")
        if text.startswith("### "):
            break
        box=BOX.match(text)
        if box:
            if box[1]!=" ":
                return None
            count+=1
            lines[index]=f"- [ ] {count}. {box[2]}"+("\r" if lines[index].endswith("\r") else "")
    return "\n".join(lines) if count else None


def number_criteria(binding,issue,*,read=query,write=edit_body,head=None):
    """Number a Task's unnumbered acceptance criteria through the registered issue writer, so that a description
    in the wrong form never keeps the Task from starting. True once the tracker reads back the numbered body."""
    def current():
        row=read(["api",f"repos/{binding['slug']}/issues/{issue}"])
        if row.get("number")!=issue or row.get("state")!="open":
            raise Refused("criteria numbering requires the current open Task")
        return row.get("body") or ""
    try:
        before=current()
        after=numbered_body(before)
        if after is None or after==before:
            return False
        if head is None:
            from .base_merge import default_head
            head=default_head
        def fence():
            if current()!=before:
                raise Refused("Task body changed before its criteria were numbered")
        write(binding,issue,after,head(binding),fence)
        return True
    except (Refused,OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError):
        return False
