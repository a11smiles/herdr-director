"""File authenticated application questions through the project's normal backlog writer."""
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import tempfile

from .authority import canonical
from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan
from .task_create import create_remote,creation_inputs
from .task_links import owned_state,requirement_lock
from .tracker import query
from .pull_review import review_checkout


def question_spec(binding,report,read=query):
    parent=report["parent"]
    source=read(["api",f'repos/{binding["slug"]}/issues/{parent}'])
    kind=(source.get("type") or {}).get("name")
    if source.get("number")!=parent or source.get("state")!="open" or kind not in {"Requirement","Feature","Bug"}:
        raise Refused("product Question requires an open Feature, Requirement or Bug")
    labels=binding["project"].get("labels",{})
    inherited=set(labels.get("area",[]))|set(labels.get("stream",[]))
    names={item["name"] for item in source["labels"]} & inherited
    if labels.get("question"):
        names.add(labels["question"])
    milestone=(source.get("milestone") or {}).get("title")
    if not milestone:
        raise Refused("project issue writer requires a milestone for this Question")
    return kind,dict(report,labels=sorted(names),milestone=milestone)


def report_for(cfg,item):
    return json.loads(read_plan(Path(cfg["witness"]).with_suffix(".incidental-evidence"),item["digest"]))


def check_placement(binding,spec):
    with review_checkout(binding) as source,tempfile.TemporaryDirectory() as tmp:
        root=Path(source["root"])
        writer=(root/source["project"]["scripts"]["newIssue"]).resolve(strict=True)
        if not writer.is_relative_to(root):
            raise Refused("Question placement requires the registered project writer")
        body=Path(tmp)/"question.md"
        body.write_text(spec["body"])
        command=[writer,"--check-question-placement",spec["title"],body,"Asked","--kind","Question",
                 "--parent",str(spec["parent"]),"--milestone",spec["milestone"]]
        for label in spec["labels"]:
            command.extend(["--label",label])
        subprocess.run(command,cwd=root,check=True,capture_output=True,stdin=subprocess.DEVNULL,timeout=300)


def open_question(cfg,store,binding,identity,proposal,enabled,*,read=query,prepare=creation_inputs,send=create_remote,
                  placement=check_placement):
    _,state=owned_state(cfg,store,binding,enabled)
    pending=state.get("productQuestions",{}).get(identity)
    if not pending:
        raise Refused("product Question needs an authenticated report")
    kind,spec=question_spec(binding,report_for(cfg,pending),read)
    if set(proposal)!=set(spec) or dict(proposal,labels=sorted(proposal["labels"]))!=spec:
        raise Refused("Question fields differ from the submitted question or its parent's placement")
    parent=spec["parent"]
    identity_key=hashlib.sha256(canonical([parent,spec["title"],spec["body"]])).hexdigest()
    with requirement_lock(cfg,parent):
        for _ in range(8):
            tip,state=owned_state(cfg,store,binding,enabled)
            receipts=state.setdefault("filedProductQuestions",{})
            record=receipts.get(identity_key)
            if record:
                marker="<!-- process-question:"+record["token"]+" -->\n\n"
                pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/issues/{parent}/sub_issues?per_page=100'])
                matches=[row["number"] for page in pages for row in page if
                         (row.get("type") or {}).get("name")=="Question" and row["user"]["id"]==record["author"]
                         and (row.get("body") or "").startswith(marker)]
                if len(matches)!=1 or record.get("number",matches[0])!=matches[0]:
                    raise Refused("Question creation awaits a unique hosted receipt")
                if record.get("number"):
                    return record
                record["number"]=matches[0]
                try:
                    store.append(tip,state)
                    return record
                except Conflict:
                    continue
            placement(binding,spec)
            author,fields=prepare(binding,parent,spec,kind="Question",parent_kind=kind)
            record=dict(token=secrets.token_hex(24),author=author)
            receipts[identity_key]=record
            try:
                store.append(tip,state)
            except Conflict:
                continue
            _,live=owned_state(cfg,store,binding,enabled)
            if live["epoch"]!=state["epoch"] or live["filedProductQuestions"][identity_key]!=record:
                raise Refused("Question filing reservation changed before creation")
            send(binding,parent,fields,"<!-- process-question:"+record["token"]+" -->\n\n"+spec["body"],kind="Question")
    raise Conflict("Question filing needs journal reconciliation")


def advance_question_filing(cfg,store,binding,identity,enabled,write,*,read=query):
    _,state=owned_state(cfg,store,binding,enabled)
    pending=state["productQuestions"][identity]
    if pending["status"]=="filed":
        return
    _,spec=question_spec(binding,report_for(cfg,pending),read)
    number=write(binding,identity,spec,"Question",spec["parent"],spec)
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        item=state["productQuestions"][identity]
        expected=hashlib.sha256(canonical([spec["parent"],spec["title"],spec["body"]])).hexdigest()
        if number!=state.get("filedProductQuestions",{}).get(expected,{}).get("number"):
            raise Refused("Question writer returned a different issue from its filing receipt")
        if item["status"]=="filed":
            return
        item.update(status="filed",number=number,parent=spec["parent"])
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("Question readback needs reconciliation")
