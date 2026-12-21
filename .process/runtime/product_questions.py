"""File authenticated application questions through the project's normal backlog writer."""
import contextlib
import hashlib
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

from .authority import canonical
from .config import registered_program
from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan
from .task_create import create_remote,creation_inputs
from .task_links import owned_state,requirement_lock
from .tracker import query
from .pull_review import review_checkout
from .launch_argv import argv_for


# The sections the project's Question template requires, in its order (templates/question-issue.md), each with what
# the process writes when the report that raised the Question has none: a body without one is refused by the writer.
SECTIONS=(("Question","{title}"),
          ("Why it matters","None was given: the report did not say what depends on the answer."),
          ("Options","None were given: the product owner answers in their own words."),
          ("Synthetic example","None was given: this Question was raised from the Task's stop, and no made-up case came with it."),
          ("What it blocks","{blocks}"),("Earlier product-owner words","none"),
          ("Context","- Parent: #{parent}\n- Status: Asked"))


# How the Governor writes the options of a product Question in its closure: the question, this mark, then each option
# as it words it, parted by " | ". The body gives them as it wrote them; the process adds no option of its own.
OPTIONS_MARK=" Options: "
AS_ASKED="The Governor named no separate options: they are as it wrote them in the question above."
NO_DEFAULT="\n\nRecommended default: none."
# The fixed options earlier releases wrote under every Governor-raised Question, whatever it asked.
FIXED_OPTIONS=("- Yes.\n- No; it becomes separate backlog work.",
               "- The criterion requires it for this Task.\n- The criterion does not require it for this Task; it becomes "
               "separate backlog work.")


def ruled_question(statement):
    """(the question, its Options section) of a product Question the Governor raised, from its closure."""
    text=" ".join(str(statement or "").split())
    question,_,listed=text.partition(OPTIONS_MARK.strip()+" ") if OPTIONS_MARK.strip() in text else (text,"","")
    options=[part.strip() for part in listed.split(" | ") if part.strip()]
    if len(options)<2 or not question.strip():
        return text,AS_ASKED+NO_DEFAULT
    return question.strip(),"\n".join(f"{index}. {option}" for index,option in enumerate(options,1))+NO_DEFAULT


def complete_body(body,parent,issue=None,title=""):
    """The Question body with every section its template requires, in the template's order. A report that carries
    fewer (the Governor's, from a stop or a review that did not converge, or a team member's prose with no heading at
    all) is completed here, each missing part with a plain line saying what was not given; a complete body is
    returned as it is."""
    parts=re.split(r"(?m)^### +(.+?)[ \t]*\n",body or "")
    found=dict(zip((name.strip() for name in parts[1::2]),(text.strip() for text in parts[2::2])))
    if found.get("Options") in FIXED_OPTIONS:
        # A Question queued by an earlier release: its fixed options were never the Governor's.
        found["Options"]=AS_ASKED+NO_DEFAULT
    names=[name for name,_ in SECTIONS]
    if all(found.get(name) for name in names):
        return body
    if not found.get("Question") and parts[0].strip():
        # Prose that stands before any heading, or with none, is the question as the report worded it.
        found["Question"]=parts[0].strip()
    fill=dict(parent=parent,blocks=f"#{issue}" if issue else "nothing",title=" ".join(str(title).split()) or "No question was given.")
    rows=[(name,found.get(name) or default.format(**fill)) for name,default in SECTIONS]
    rows+=[(name,text) for name,text in found.items() if name not in names]
    return "\n\n".join(f"### {name}\n\n{text}" for name,text in rows)+"\n"


class ParentGone(Refused):
    """The Feature, Requirement or Bug a product Question hangs under is closed: nothing is left for the Question to decide."""


def inherited_milestone(source,slug,read):
    """The milestone of an issue, else the nearest parent's that has one (a Question's parent may carry none): never a refusal
    for a field the process can read from the hierarchy."""
    for _ in range(3):
        title=(source.get("milestone") or {}).get("title")
        if title:
            return title
        up=read(["api",f"repos/{slug}/issues/{source['number']}/parent"])
        if not isinstance(up,dict) or not up.get("number"):
            return None
        source=up
    return None


def question_spec(binding,report,read=query,*,issue=None):
    parent=report["parent"]
    report=dict(report,body=complete_body(report["body"],parent,issue,report.get("title","")))
    source=read(["api",f'repos/{binding["slug"]}/issues/{parent}'])
    kind=(source.get("type") or {}).get("name")
    if source.get("number")==parent and source.get("state")=="closed":
        raise ParentGone(f"#{parent} is closed")
    if source.get("number")!=parent or source.get("state")!="open" or kind not in {"Requirement","Feature","Bug"}:
        raise Refused("product Question requires an open Feature, Requirement or Bug")
    labels=binding["project"].get("labels",{})
    inherited=set(labels.get("area",[]))|set(labels.get("stream",[]))
    names={item["name"] for item in source["labels"]} & inherited
    if labels.get("question"):
        names.add(labels["question"])
    milestone=inherited_milestone(source,binding["slug"],read)
    if not milestone:
        raise Refused("project issue writer requires a milestone for this Question")
    return kind,dict(report,labels=sorted(names),milestone=milestone)


def report_for(cfg,item):
    return json.loads(read_plan(Path(cfg["witness"]).with_suffix(".incidental-evidence"),item["digest"]))


def check_placement(binding,spec):
    with review_checkout(binding) as source,tempfile.TemporaryDirectory() as tmp:
        root=Path(source["root"])
        writer=registered_program(source, "newIssue")
        body=Path(tmp)/"question.md"
        body.write_text(spec["body"])
        command=[*argv_for(writer),"--check-question-placement",spec["title"],body,"Asked","--kind","Question",
                 "--parent",str(spec["parent"]),"--milestone",spec["milestone"]]
        for label in spec["labels"]:
            command.extend(["--label",label])
        subprocess.run(command,cwd=root,check=True,capture_output=True,stdin=subprocess.DEVNULL,timeout=300)


# Look-ups, a pass apart, that find no issue for a reservation before its create is sent again.
RESEND_AFTER=3


def open_question(cfg,store,binding,identity,proposal,enabled,*,read=query,prepare=creation_inputs,send=create_remote,
                  placement=check_placement):
    _,state=owned_state(cfg,store,binding,enabled)
    pending=state.get("productQuestions",{}).get(identity)
    if not pending:
        raise Refused("product Question needs an authenticated report")
    kind,spec=question_spec(binding,report_for(cfg,pending),read,issue=pending.get("issue"))
    if set(proposal)!=set(spec) or dict(proposal,labels=sorted(proposal["labels"]))!=spec:
        raise Refused("Question fields differ from the submitted question or its parent's placement")
    parent=spec["parent"]
    identity_key=hashlib.sha256(canonical([parent,spec["title"],spec["body"]])).hexdigest()
    # The placement check and the creation inputs take longer than the journal stands still, and neither reads the
    # journal: they are measured once, before the reservation, and each journal read is held to its own write.
    hold=getattr(store,"hold",contextlib.nullcontext)
    prepared,sent=None,False
    def inputs():
        nonlocal prepared
        if prepared is None:
            placement(binding,spec)
            prepared=prepare(binding,parent,spec,kind="Question",parent_kind=kind)
        return prepared
    def change(record,update):
        """Write one change to this filing's reservation; false when the reservation is no longer the one read."""
        for _ in range(8):
            with hold():
                tip,state=owned_state(cfg,store,binding,enabled)
                if state.get("filedProductQuestions",{}).get(identity_key)!=record:
                    return False
                state["filedProductQuestions"][identity_key].update(update)
                try:
                    store.append(tip,state)
                except Conflict:
                    continue
            record.update(update)
            return True
        raise Conflict("Question filing needs journal reconciliation")
    with requirement_lock(cfg,parent):
        for _ in range(8):
            _,state=owned_state(cfg,store,binding,enabled)
            record=state.get("filedProductQuestions",{}).get(identity_key)
            if record:
                marker="<!-- process-question:"+record["token"]+" -->\n\n"
                pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/issues/{parent}/sub_issues?per_page=100'])
                matches=sorted(row["number"] for page in pages for row in page if
                               (row.get("type") or {}).get("name")=="Question" and row["user"]["id"]==record["author"]
                               and (row.get("body") or "").startswith(marker))
                if record.get("number"):
                    if record["number"] not in matches:
                        raise Refused("Question creation awaits a unique hosted receipt")
                    return record
                if matches:
                    # The first one created is the Question. A later one with the same token is the owner's to
                    # close: the process says so once and closes nothing.
                    update=dict(number=matches[0],**({"duplicates":matches[1:]} if matches[1:] else {}))
                    if not change(record,update):
                        continue
                    if matches[1:]:
                        print(f"Question #{matches[0]} under #{parent} was created more than once: "
                              f"{', '.join('#'+str(n) for n in matches[1:])} carry the same filing and are left for the "
                              f"owner to close. #{matches[0]} is the Question the process uses",file=sys.stderr,flush=True)
                    return record
                if sent:
                    raise Refused("Question creation awaits a unique hosted receipt")
                # Reserved, and no issue carries its token. Three look-ups a pass apart find none: the create did
                # not land, and it is sent again under the same token. This look-up is the one that precedes it.
                lookups=record.get("lookups",0)+1
                if not change(record,dict(lookups=lookups%RESEND_AFTER)):
                    continue
                if lookups<RESEND_AFTER:
                    raise Refused("Question creation awaits a unique hosted receipt")
                author,fields=inputs()
                if author!=record["author"]:
                    raise Refused("Question filing reservation belongs to another author")
            else:
                author,fields=inputs()
                record=dict(token=secrets.token_hex(24),author=author)
                with hold():
                    tip,state=owned_state(cfg,store,binding,enabled)
                    if identity_key in state.get("filedProductQuestions",{}):
                        continue
                    state.setdefault("filedProductQuestions",{})[identity_key]=record
                    try:
                        store.append(tip,state)
                    except Conflict:
                        continue
            _,live=owned_state(cfg,store,binding,enabled)
            if live["epoch"]!=state["epoch"] or live["filedProductQuestions"][identity_key]!=record:
                raise Refused("Question filing reservation changed before creation")
            send(binding,parent,fields,"<!-- process-question:"+record["token"]+" -->\n\n"+spec["body"],kind="Question")
            sent=True
    raise Conflict("Question filing needs journal reconciliation")


def advance_question_filing(cfg,store,binding,identity,enabled,write,*,read=query):
    _,state=owned_state(cfg,store,binding,enabled)
    pending=state["productQuestions"][identity]
    if pending["status"] in ("filed","dropped"):
        return
    try:
        _,spec=question_spec(binding,report_for(cfg,pending),read,issue=pending.get("issue"))
    except ParentGone as gone:
        # The Requirement the Question belongs to is closed: there is nothing to ask. It is dropped, holds nothing, and says so.
        for _ in range(8):
            tip,state=owned_state(cfg,store,binding,enabled)
            state["productQuestions"][identity].update(status="dropped",applied=True,reason=str(gone))
            try:
                store.append(tip,state)
                break
            except Conflict:
                continue
        print(f"Product Question for Task #{pending.get('issue')} is dropped: {gone}, so it has nothing left to decide",
              file=sys.stderr,flush=True)
        return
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
