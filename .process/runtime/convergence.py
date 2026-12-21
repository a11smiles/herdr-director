"""End a correction loop that used its turns with a review finding still open by a Governor ruling.

Development and a review that do not converge are no decision for the product owner. The Task gives its team
slot up, the Governor reads the written criteria, every review verdict in order, the developer's answers and the
diff, and the process carries out one of four rulings: more turns bound to a precise statement, the finding
dismissed and filed as backlog debt with the review settled by the ruling, the same for a finding the worker
environment cannot verify, or a product Question. Rulings are bounded too: after them the Task is held without a
team and a process defect is logged."""
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .authority import canonical
from .dispatch import BudgetExhausted,Refused,check_epoch,refunded_turns,turns_used
from .journal import Conflict
from .plans import read_plan,save_bytes
from .seat_yield import fault

REVIEWS=("conformance","qa")
RULINGS=2      # rulings per Task and review stage
CASES=4        # cases per Task and review stage, counting those the Governor returned without a ruling
GRANT=3        # turns a ruling grants each stage of the loop
RETRY=600      # seconds before a case the Governor returned without a ruling is followed by the next one
GRANT_TURNS,DISMISS,UNVERIFIABLE,PRODUCT="grant-turns","dismiss-finding","dismiss-unverifiable-here","ask-product-question"
OPTIONS=[GRANT_TURNS,DISMISS,UNVERIFIABLE,PRODUCT]
DISMISSALS=(DISMISS,UNVERIFIABLE)
SOURCE="governor-ruling/"
# A step the Governor names by a code ("route OP-TRACKER to the analyst"). No role performs a step by such a name, so a
# ruling that rests on one cannot be carried out: it is a gap in the process, never a task for the owner.
STEP=re.compile(r"\bOP-[A-Z0-9][A-Z0-9-]*\b")


def unperformable(text):
    """The step names in this ruling statement that no role can perform, in order."""
    return list(dict.fromkeys(STEP.findall(str(text or ""))))
DIFF_LIMIT=60000
QUESTION=("Development and the %s review used their turns without converging. Choose one option for the open finding. "
          +GRANT_TURNS+": a named written criterion requires what the finding asks and the head does not meet it yet; "
          "closure states precisely what must be true, and the review is bound to judge only that. "
          +DISMISS+": the finding is outside the written criteria, adds a requirement or a test harness the criteria "
          "do not name, or repeats a point an earlier head already satisfied; closure states why. It is filed as "
          "backlog debt and the review is settled approved by this ruling. "
          +UNVERIFIABLE+": the finding cannot be verified in the worker environment (it needs a macOS or Xcode "
          "build, a real device or an external service) and no written criterion demands that verification; closure "
          "names what to verify in CI or on macOS. "
          +PRODUCT+": the written criterion is genuinely ambiguous about whether the product must do this; closure is "
          "the question for the product owner, then ' Options: ' and the options you see for the answer in your own "
          "words, parted by ' | '. Quote decidingEvidence from one sentence of a finding or criterion "
          "that has no quotation mark or line break in it. Name no step by a code such as OP-TRACKER: no role performs one, and a ruling "
          "that rests on one is held as a gap in the process.")


def ruling_target(cfg):
    """The hosted Claude model that rules, so a review is never judged by the harness that wrote it."""
    targets=cfg.get("targets",{})
    named=targets.get("convergence")
    if named:
        return {key:named[key] for key in ("harness","model")}
    return dict(harness="claude",model=(targets.get("completion") or {}).get("model") or "claude-opus-5-5")


def latest_rejection(state,issue):
    """The newest review of the Task that still stands as a rejection with its finding, or None."""
    rows=[]
    for stage in REVIEWS:
        history=state.get("stages",{}).get(f"{issue}/{stage}",[])
        last=state["actions"][history[-1]] if history else {}
        if last.get("finding") and last.get("disposition") in ("revision-required","exhausted"):
            rows.append(last)
    return max(rows,key=lambda row:row.get("settledAt",0)) if rows else None


def unchanged_loop(state,issue,task):
    """The review rejection development answered twice in a row without changing the head, or None.

    The review judged the unchanged head again after the first answer and rejected it again: one more round of the
    same head cannot end differently, and the stages that already approved it have nothing new to review."""
    history=[state["actions"][key] for key in state.get("stages",{}).get(f"{issue}/development",[])]
    review=latest_rejection(state,issue)
    if (len(history)<2 or not review or task.get("answeredLift")==review["id"] or task.get("gateCorrection") or task.get("publication") or task.get("gateDecision")
            or task.get("disputedReview") or task.get("spentStage")
            or (task.get("governorBinding") or {}).get("receipt")==review["id"]):
        # A ruling that gave this finding more turns stands until development has used one.
        return None
    head=history[-1].get("head")
    same=all(row.get("status")=="settled" and row.get("disposition")=="approved" and str(row.get("cause","")).startswith("correction/")
             and row.get("head")==head and row.get("inputHead")==head for row in history[-2:])
    return review if same and head and review.get("inputHead")==head else None


def stop_unchanged(state,issue,task,review):
    """Hand the loop to the Governor now instead of sending the same head through the reviews again."""
    task["spentStage"]=dict(stage="development",back=review["stage"],receipt=review["id"],unchanged=True)
    task.update(stage="owner-decision",active=None)


def open_review(state,issue,task,last):
    """The review rejection left open because a stage of its correction loop has no turn left, or None."""
    spent=task.get("spentStage")
    if task.get("gateDecision"):
        return None
    if spent:
        review=state["actions"].get(spent.get("receipt"))
    elif last and last.get("disposition")=="exhausted" and last.get("stage") in REVIEWS:
        review=last
    elif last and last.get("disposition")=="exhausted" and last.get("stage")=="development":
        review=latest_rejection(state,issue)
    else:
        review=None
    return review if review and review.get("stage") in REVIEWS and review.get("finding") else None


def stage_rulings(task,stage):
    return [row for row in task.get("governorRulings",[]) if row["stage"]==stage]


def case_action(task,review):
    return f"convergence/{review['stage']}/{review['id']}/{len(stage_rulings(task,review['stage']))}"


RULES=", and the Governor rules on it"
SPENT="the Governor's own turns for this Task are used up"


def ruling_stop(state,issue,task,last,now):
    """The stop of a Task whose loop did not converge: the Governor rules, or the bound on rulings is reached."""
    review=open_review(state,issue,task,last)
    if not review:
        return None
    rows=stage_rulings(task,review["stage"])
    spent=(task.get("spentStage") or {}).get("stage") or review["stage"]
    defect=len([row for row in rows if row.get("choice")])>=RULINGS or len(rows)>=CASES or any(row.get("unperformable") for row in rows)
    receipt=hashlib.sha256(canonical([state["project"],issue,"governor-ruling",review["id"],len(rows)])).hexdigest()
    reason=(f"development and the {review['stage']} review did not converge after {len(rows)} Governor cases" if defect
            else f"development answered the {review['stage']} finding twice without changing the head, and the Governor rules on it"
            if (task.get("spentStage") or {}).get("unchanged")
            else f"the {spent} turns are used up with a {review['stage']} finding open"+RULES)
    return dict(stage=spent,resume=review["stage"],receipt=receipt,reason=reason,ask=False,at=now,governor=review["id"],
                **({"defect":True} if defect else {"noticed":True}))


def owner_asked(own):
    """Whether this park asks the owner about a turn budget and the owner has not chosen to keep it."""
    return bool(own) and not any(own.get(key) for key in ("governor","held","waitsOn","waitsOnTasks","waitsOnFiling","gate","verify"))


def owed_ruling(state,issue,task,now):
    """The Governor stop that replaces a park which asked the owner about a turn budget, or None."""
    from .owner_stop import stopping_action
    if not owner_asked(task.get("ownerDecision")) or task.get("active") or task["ownerDecision"].get("governorSpent"):
        # A stop the Governor had no turn left for is the owner's: it is not sent back to the Governor.
        return None
    last=None if task.get("spentStage") else stopping_action(state,issue,task)
    own=ruling_stop(state,issue,task,last,now)
    if not own and task["ownerDecision"].get("ask"):
        from .stop_rulings import task_stop
        own=task_stop(state,issue,task,task["ownerDecision"],now)
    # The issue carries a notice that asked for an answer: the new one says none is needed.
    return own and {key:value for key,value in own.items() if key!="noticed"}


def reroute(state,issue,task,now):
    """Withdraw the owner's turn-budget question: its Alert goes stale and the Governor rules instead."""
    own=owed_ruling(state,issue,task,now)
    if own:
        state.get("reviewAssignments",{}).pop(task["ownerDecision"].get("receipt"),None)
        task["ownerDecision"]=own
    return bool(own)


def notice_lines(own):
    if own.get("governor")=="stop":
        from .stop_rulings import notice_lines as stop_lines
        return stop_lines(own)
    if own.get("defect"):
        return [f"Product owner: no answer is needed. On this Task {own['reason']}. That is a defect in the process: "
                "the Task is held without a team until the process is repaired."]
    return [f"Product owner: no answer is needed. On this Task {own['reason']}. The process carries the ruling out "
            "and the Task's team slot went to other work meanwhile."]


def review_history(state,issue,load):
    """Every conformance and QA verdict of the Task in the order it was given, each with its head and finding."""
    rows=[]
    for stage in REVIEWS:
        for key in state.get("stages",{}).get(f"{issue}/{stage}",[]):
            action=state["actions"][key]
            if action.get("status")!="settled":
                continue
            row=dict(stage=stage,turn=action.get("ordinal"),head=action.get("inputHead"),verdict=action.get("disposition"),
                     settledAt=action.get("settledAt",0),receipt=key[:12])
            digest=action.get("finding") or action.get("ruledFinding")
            if digest:
                try:
                    row["finding"]=load(dict(action,finding=digest))
                except (OSError,ValueError,KeyError,Refused):
                    row["finding"]="the recorded finding could not be read"
            if action.get("governorRuling"):
                row["verdict"]="approved by Governor ruling"
            rows.append(row)
    return sorted(rows,key=lambda row:(row["settledAt"],row["stage"],row["turn"] or 0))


def development_history(cfg,state,issue,respond):
    """Each development turn: the head it took, the head it delivered, the review it answered and what it wrote."""
    rows=[]
    for key in state.get("stages",{}).get(f"{issue}/development",[]):
        action=state["actions"][key]
        if action.get("status")!="settled":
            continue
        row=dict(turn=action.get("ordinal"),inputHead=action.get("inputHead"),head=action.get("head"),
                 verdict=action.get("disposition"),settledAt=action.get("settledAt",0))
        if action.get("reviewReceipt"):
            row["answers"]=action["reviewReceipt"][:12]
        if action.get("gateEvidence"):
            row["gateCorrection"]=True
        answer=respond(cfg,key)
        if answer:
            row["response"]=answer
        rows.append(row)
    return rows


def written_response(cfg,development):
    """The developer's own words on a finding, when it left any."""
    from .worker_receipts import action_area
    try:
        text=(action_area(cfg,development)/"outbox"/"dispute.md").read_bytes()[:8000].decode("utf-8","replace").strip()
    except OSError:
        return None
    return text or None


def approved_before(state,issue,action):
    """The newest approval the same review stage gave this Task before `action`, or None."""
    rows=[state["actions"][key] for key in state.get("stages",{}).get(f"{issue}/{action['stage']}",[])]
    rows=[row for row in rows if row.get("status")=="settled" and row.get("disposition")=="approved" and row.get("inputHead")
          and row["id"]!=action["id"] and row.get("ordinal",0)<action.get("ordinal",0)]
    return max(rows,key=lambda row:row.get("ordinal",0)) if rows else None


def changed_files(repository,base,head):
    """The files that differ between two heads of the verified artifact, or None when they cannot be compared."""
    if base==head:
        return []
    try:
        names=subprocess.run(["git","--no-replace-objects","-C",str(repository),"diff","--no-ext-diff","--no-textconv",
                              "--no-renames","--name-only","-z",base,head,"--"],capture_output=True,timeout=60,check=True)
    except (OSError,subprocess.SubprocessError):
        return None
    return sorted(name.decode("utf-8","replace") for name in names.stdout.split(b"\0") if name)


def cited(finding,files):
    """The changed files a finding names, by path or by file name."""
    text=" ".join(str(value) for value in finding.values()) if isinstance(finding,dict) else str(finding)
    return [name for name in files if name in text or Path(name).name in text]


def repository_of(cfg,state,issue):
    from .worker_receipts import source_for
    try:
        return source_for(cfg,state,issue)["repository"]
    except (OSError,KeyError,ValueError,RuntimeError,subprocess.SubprocessError):
        return None


def approval_scope(cfg,state,issue,action,*,repository=repository_of,diff=changed_files):
    """(the earlier approved head, the files changed since it), or None when no earlier approval can be compared."""
    prior=approved_before(state,issue,action)
    head=action.get("inputHead")
    if not prior or not head:
        return None
    repo=prior["inputHead"]==head or repository(cfg,state,issue)
    files=[] if prior["inputHead"]==head else diff(repo,prior["inputHead"],head) if repo else None
    return None if files is None else (prior["inputHead"],files)


def binding(state,task,stage):
    """The Governor statement the stage's review is bound to, until that review approves."""
    bound=task.get("governorBinding")
    if not bound or bound.get("stage")!=stage:
        return None
    later=[state["actions"][key] for key in state.get("stages",{}).get(f"{bound['issue']}/{stage}",[])]
    if any(row.get("disposition")=="approved" and row.get("settledAt",0)>=bound["at"] and row["id"]!=bound["receipt"]
           for row in later):
        return None
    return bound


def check_review_finding(cfg,state,action,finding,*,scope=approval_scope):
    """Refuse a QA finding outside a binding Governor ruling, or about work QA approved that no change touched."""
    task=state.get("tasks",{}).get(str(action["issue"])) or {}
    rows=finding.get("findings") if isinstance(finding,dict) and isinstance(finding.get("findings"),list) else [finding]
    bound=binding(state,task,action["stage"])
    if bound and bound.get("kind")!="stop" and any(isinstance(row,dict) and row.get("criterion")!=bound["criterion"] for row in rows):
        raise Refused(f"a Governor ruling binds this {action['stage']} review to one statement: {bound['statement']} "
                      f"Judge only that, under the criterion \"{bound['criterion']}\". Approve when it holds and report "
                      "anything else as an incidental finding")
    if action["stage"]!="qa":
        return
    measured=scope(cfg,state,action["issue"],action)
    if not measured:
        return
    approved,files=measured
    if not any(cited(row,files) for row in rows):
        changed=", ".join(files[:12])+(" and more" if len(files)>12 else "") if files else "no file"
        raise Refused(f"QA approved this Task at {approved[:12]}, and a finding at {str(action.get('inputHead'))[:12]} may "
                      f"only concern what changed since then ({changed}). Cite the changed lines the finding is about, "
                      "naming their file. Approve when the change holds, and report anything about unchanged work as an "
                      "incidental finding")


def brief_lines(cfg,state,task,action,*,scope=approval_scope):
    """What a worker of the loop is told about a binding ruling and about work its stage already approved."""
    stage=action["stage"]
    text=""
    bound=binding(state,task,(task.get("governorBinding") or {}).get("stage"))
    if bound and bound.get("kind")=="stop":
        text+=f"\nA Governor ruling returned this Task to work. What this turn must do: {bound['statement']}"
    elif bound and stage in ("development",bound["stage"]):
        text+=(f"\nA Governor ruling binds this correction loop. What must be true: {bound['statement']} "
               f"It is judged under the criterion \"{bound['criterion']}\". "
               +("Deliver exactly that." if stage=="development" else
                 "Judge only that: approve when it holds, and report anything else as an incidental finding."))
    if stage=="qa":
        measured=scope(cfg,state,action["issue"],action)
        if measured:
            text+=(f"\nQA approved this Task at {measured[0][:12]}. A finding now may only concern what changed since "
                   "then and must cite the changed lines, naming their file: "+(", ".join(measured[1][:12]) or "no file")+".")
    if stage=="completion":
        ruled=[row for row in task.get("governorRulings",[]) if row.get("limitation") and row.get("head")==action.get("inputHead")]
        for row in ruled:
            from .process_text import clean_limitation
            text+="\nKeep this sentence in the PR description beside the QA evidence: "+clean_limitation(row["limitation"])
    return text


def case_packet(cfg,state,issue,task,review,*,load=None,respond=written_response,repository=repository_of,
                diff=changed_files):
    """The Governor case for one open finding, assembled from the journal and the verified artifact."""
    from .reviews import measured_diff
    from .worker_receipts import load_review
    load=load or (lambda action:load_review(cfg,action))
    head=review.get("inputHead")
    facts=dict(question=QUESTION%review["stage"],writtenCriteria=task["criteria"],
               openFinding=dict(stage=review["stage"],turn=review.get("ordinal"),head=head,finding=load(review)),
               reviews=review_history(state,issue,load),development=development_history(cfg,state,issue,respond),
               priorRulings=[{key:row[key] for key in ("case","choice","criterion","statement","reason","head") if key in row}
                             for row in stage_rulings(task,review["stage"])])
    repo=repository(cfg,state,issue)
    prior=approved_before(state,issue,review)
    base=prior["inputHead"] if prior else (task.get("started") or {}).get("head")
    if prior:
        files=diff(repo,base,head) if repo and base!=head else [] if base==head else None
        rows=facts["openFinding"]["finding"]
        rows=rows.get("findings") if isinstance(rows,dict) and isinstance(rows.get("findings"),list) else [rows]
        facts["approvedEarlier"]=dict(head=base,changedSince=files,
                                      findingCites=sorted({name for row in rows for name in cited(row,files or [])}),
                                      rule=("A finding about work this review approved at the earlier head stands only "
                                            "where the diff since that head touches it."))
    if repo and base and head and base!=head:
        try:
            patch,size,_=measured_diff(repo,base,head,DIFF_LIMIT)
        except (OSError,subprocess.SubprocessError):
            patch,size=None,0
        facts["diff"]=dict(base=base,head=head,**({"patch":patch} if patch is not None else
                                                  {"limit":f"the diff of {size} bytes exceeds the case limit or is unavailable"}))
    text=json.dumps(facts,sort_keys=True,ensure_ascii=False)
    # Each route is a bounded step of the process and none of them changes the product by itself.
    return dict(project=cfg["project"],issue=issue,action=case_action(task,review),risk="medium",category="implementation",
                options=list(OPTIONS),nextActors=["developer","reviewer","architect","product-owner"],
                criteria=list(task["criteria"]),evidence=text,measurement=hashlib.sha256(text.encode()).hexdigest())


def finding_rows(finding):
    rows=finding.get("findings") if isinstance(finding,dict) and isinstance(finding.get("findings"),list) else [finding]
    return [row for row in rows if isinstance(row,dict)]


def short(text,limit):
    text=" ".join(str(text or "").split())
    return text if len(text)<=limit else text[:limit].rsplit(" ",1)[0]+" (shortened)"


def debt_observation(issue,review,row,finding):
    """The backlog report of a dismissed finding, in the incidental-finding form."""
    first=(finding_rows(finding) or [{}])[0]
    expected,observed=short(first.get("expected"),3000),short(first.get("observed"),3000)
    elsewhere=row["choice"]==UNVERIFIABLE
    return dict(title=short(("Verify in CI/macOS" if elsewhere else "Review finding dismissed")+f" for Task #{issue}: {expected}",200),
                observed=(f"The {review['stage']} review of Task #{issue} at {review.get('inputHead')} found: {observed} "
                          f"A Governor ruling dismissed the finding for that Task: {short(row['statement'],2000)}"),
                outcome=("Verify in CI/macOS, where the worker environment cannot: " if elsewhere
                         else "Decide this as its own backlog work: ")+expected)


def file_debt(cfg,state,issue,review,row,finding):
    """Enter the dismissed finding in the backlog-filing queue once and return its identity."""
    findings=state.setdefault("incidentalFindings",{})
    source=SOURCE+review["id"]
    known=next((key for key,item in findings.items() if item.get("issue")==issue and item.get("source")==source),None)
    if known:
        return known
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(debt_observation(issue,review,row,finding)))
    identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
    findings.setdefault(identity,dict(issue=issue,source=source,status="awaiting-architect",digest=digest))
    return identity


def limitation(review,row,finding):
    first=(finding_rows(finding) or [{}])[0]
    how=("could not be verified in the worker environment and is filed to verify in CI/macOS" if row["choice"]==UNVERIFIABLE
         else "was dismissed for this Task and filed as backlog debt")
    from .process_text import clean_limitation
    return clean_limitation(f"QA at {str(review.get('inputHead'))[:12]} is settled by a Governor ruling: its finding "
                            f"\"{short(clean_limitation(str(first.get('expected') or '')),240)}\" {how}. "
                            f"{short(clean_limitation(str(row['statement'] or '')),400)}")


def ruled_qa_report(cfg,state,issue,task,review,row,finding):
    """The QA report of a head settled by ruling: QA's last approved evidence, with the ruling stated beside it."""
    prior=approved_before(state,issue,review)
    earlier={}
    if prior and prior.get("assessment"):
        try:
            earlier=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".qa-evidence"),prior["assessment"]))
        except (OSError,ValueError,Refused):
            earlier={}
    kept={entry.get("criterion"):entry.get("evidence") for entry in earlier.get("criteria",[]) if isinstance(entry,dict)}
    note=row["limitation"]
    criteria=[dict(criterion=name,evidence=((f"At {str(earlier.get('head'))[:12]} QA recorded: {kept[name]} " if kept.get(name) else "")+note))
              for name in task["criteria"]]
    head=review["inputHead"]
    table="\n".join(f"| {entry['criterion']} | PASS by Governor ruling | {entry['evidence']} |" for entry in criteria)
    report=dict(issue=issue,head=head,plan=task["approvedPlan"],criteria=criteria,
                report=f"QA for #{issue} at `{head}`, settled by a Governor ruling.\n| Criterion | Result | Evidence |\n|---|---|---|\n{table}\n\nLimitation: {note}")
    for key in ("probes","caseEvidence","confidence"):
        if key in earlier:
            report[key]=earlier[key]
    return save_bytes(Path(cfg["witness"]).with_suffix(".qa-evidence"),json.dumps(report,sort_keys=True,ensure_ascii=False).encode())


def grant(state,issue,task,review,row):
    """Ruling (a): the loop runs on for a bounded number of turns, bound to the Governor's statement."""
    from .owner_stop import resume
    resume(state,issue,task,grant=GRANT)
    # A ruling is no owner's answer: the Task joins the slot queue in the order of its wait, behind kept slots.
    task.pop("slotResumed",None)
    task["slotWait"]=row["at"]
    turns=dict(task.get("ownerTurns",{}))
    base=task.get("historyBaseline",{}).get("remaining",{})
    for stage in dict.fromkeys(("development","conformance",review["stage"])):
        key=f"{issue}/{stage}"
        used=turns_used(state,key)+state.get("nativeReviewCharges",{}).get(key,0)-refunded_turns(state,issue,stage)
        if used+GRANT-base.get(stage,5)>turns.get(stage,0):
            turns[stage]=used+GRANT-base.get(stage,5)
    task["ownerTurns"]=turns
    task["governorBinding"]=dict(issue=issue,stage=review["stage"],receipt=review["id"],case=row["case"],
                                 criterion=row["criterion"],statement=row["statement"],at=row["at"])


def dismiss(cfg,state,issue,task,review,row,finding):
    """Rulings (b) and (c): the finding becomes backlog debt and the review is settled approved by the ruling."""
    from .owner_stop import moved_on
    from .workflow import NEXT,restore_inherited_stop
    row["debt"]=file_debt(cfg,state,issue,review,row,finding)
    row["limitation"]=limitation(review,row,finding)
    review.update(disposition="approved",governorRuling=row["case"],ruledFinding=review.pop("finding"))
    if review["stage"]=="qa":
        review["assessment"]=ruled_qa_report(cfg,state,issue,task,review,row,finding)
        task["qaReceipt"]=review["id"]
    if (task.get("reviewStop") or {}).get("receipt")==review["id"]:
        task.pop("reviewStop")
    for field in ("exhaustedLaunch","governorBinding","disputeCase"):
        task.pop(field,None)
    state.get("reviewAssignments",{}).pop(review["id"],None)
    moved_on(state,issue,task)
    # The Task joins the slot queue in the order of its wait: recording the ruling needs no seat.
    task.update(stage=NEXT[review["stage"]],correction=None,active=None,slotWait=row["at"])
    task.pop("slotResumed",None)
    restore_inherited_stop(state,issue)


def question_report(issue,parent,review,row,finding):
    first=(finding_rows(finding) or [{}])[0]
    from .product_questions import ruled_question
    question,options=ruled_question(short(row["statement"],3000))
    return dict(parent=parent,title=short(f"Task #{issue}: {question}",200),
                body=(f"### Question\n{question}\n\n### Why it matters\nTask #{issue} and its "
                      f"{review['stage']} review did not converge on the criterion \"{row['criterion']}\". The review "
                      f"expects: {short(first.get('expected'),2000)}\n\n### Options\n{options}"))


def ask_product(cfg,state,issue,task,review,row,finding,parent,now):
    """Ruling (d): the ambiguity goes to the owner as a product Question. The Task waits on that, not on a budget."""
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(question_report(issue,parent,review,row,finding)))
    identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
    state.setdefault("productQuestions",{}).setdefault(identity,dict(issue=issue,source=SOURCE+review["id"],status="pending",digest=digest))
    row["question"]=identity
    task["ownerDecision"].update(productQuestion=identity,reason="the Governor raised a product Question that is being filed")


def restop(state,issue,task,now,*,spent=False):
    """The Governor returned no ruling: the next case opens, or the bound is reached. With the Governor's own turns
    spent (`spent`) no next case can open and nobody in the process can move the Task: its owner is asked, once,
    with the counts (stop_rulings.owner_end), as for any other stop the Governor has no turn left for."""
    from .owner_stop import stopping_action
    last=None if task.get("spentStage") else stopping_action(state,issue,task)
    own=ruling_stop(state,issue,task,last,now)
    if own:
        task["ownerDecision"]=own


def task_parent(binding,issue):
    from .tracker import query
    parent=query(["api",f"repos/{binding['slug']}/issues/{issue}/parent"])
    if type(parent.get("number")) is not int:
        raise Refused("the Task has no parent to file a product Question under")
    return parent["number"]


def apply_ruling(cfg,store,epoch,issue,packet,result,now,*,load=None,parent=None):
    """Carry one Governor result out once, for the case that is still the Task's open case."""
    from .worker_receipts import load_review
    load=load or (lambda action:load_review(cfg,action))
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        task=state.get("tasks",{}).get(str(issue)) or {}
        own=task.get("ownerDecision") or {}
        review=state["actions"].get(own.get("governor")) or {}
        if (task.get("stage")!="owner-decision" or own.get("defect") or own.get("productQuestion") or not review.get("finding")
                or case_action(task,review)!=packet["action"]):
            return None
        finding=load(review)
        row=dict(stage=review["stage"],receipt=review["id"],case=packet["action"],head=review.get("inputHead"),at=now)
        choice=result.get("choice") if result.get("route")=="implement" else None
        if choice==PRODUCT and parent is None:
            choice=None
            result=dict(reason="the Task's parent could not be read to file the product Question")
        if choice and (steps:=unperformable(result.get("closure"))):
            choice=None
            row.update(reason="the ruling rests on "+", ".join(steps)+", a step no role performs: a gap in the process, held for "
                       "its repair",unperformable=steps,statement=" ".join(result["closure"].split()))
        elif choice:
            row.update(choice=choice,criterion=result["criterion"],statement=" ".join(result["closure"].split()))
        else:
            row["reason"]=result.get("reason") or "the Governor returned no ruling"
        task.setdefault("governorRulings",[]).append(row)
        if choice==GRANT_TURNS:
            grant(state,issue,task,review,row)
        elif choice in DISMISSALS:
            dismiss(cfg,state,issue,task,review,row,finding)
        elif choice==PRODUCT:
            ask_product(cfg,state,issue,task,review,row,finding,parent,now)
        else:
            restop(state,issue,task,now,spent=row.get("reason")==SPENT)
        try:
            store.append(tip,state)
            return row
        except Conflict:
            continue
    raise Conflict("Governor ruling needs journal reconciliation")


def hand_to_question(cfg,store,epoch,issue,now):
    """Once the Governor's Question is filed, the Task is held on it like any Task that raised a Question."""
    from .question_hold import describe,hold,release
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        task=state.get("tasks",{}).get(str(issue)) or {}
        own=task.get("ownerDecision") or {}
        row=state.get("productQuestions",{}).get(own.get("productQuestion")) or {}
        if task.get("stage")!="owner-decision" or own.get("productQuestion") is None or row.get("status")!="filed":
            return False
        task.pop("spentStage",None)
        if row.get("applied"):
            # The answer was recorded before the hold began: the Task goes back to be judged against it.
            release(state,issue,task,now)
        else:
            task.pop("ownerDecision")
            task["stage"]=own["resume"]
            hold(state,issue,task,describe(cfg,state,[row]),now)
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    raise Conflict("Question hold needs journal reconciliation")


def evaluator(cfg,authority,target):
    from .governor import invoke
    def evaluate(case):
        with tempfile.TemporaryDirectory(dir=cfg["governorScratch"]) as scratch:
            return invoke(case,scratch,authority,cfg["governorSigningKey"],target=target,timeout=300)
    return evaluate


def rule(cfg,store,authority,*,evaluate=None,clock=time.time,parent=None,packet=case_packet,load=None):
    """Open and carry out the Governor case of every Task whose correction loop did not converge."""
    from .governor import decide_case
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    target=ruling_target(cfg)
    evaluate=evaluate or evaluator(cfg,authority,target)
    for key,task in state.get("tasks",{}).items():
        own=task.get("ownerDecision") or {}
        if (task.get("stage")!="owner-decision" or not own.get("governor") or own.get("defect")
                or key in state.get("landedTasks",{})):
            continue
        issue=int(key)
        try:
            if own.get("productQuestion"):
                hand_to_question(cfg,store,state["epoch"],issue,int(clock()))
                continue
            if own["governor"]=="stop":
                # A stop with no open review finding has its own case (stop_rulings).
                continue
            review=state["actions"][own["governor"]]
            rows=stage_rulings(task,review["stage"])
            if rows and not rows[-1].get("choice") and clock()-rows[-1]["at"]<RETRY:
                # A Governor that could not be reached or could not decide is asked again later, not at once.
                continue
            case=packet(cfg,state,issue,task,review)
            try:
                result=decide_case(store,cfg["machine"],state["epoch"],case,authority,cfg["governorEvidence"],evaluate,target=target)
            except BudgetExhausted:
                # Its own turns are used up: a bounded further allowance, then the forward default. Nobody is asked.
                from .governor_continue import default,extend
                result=None
                if extend(store,state["epoch"],issue):
                    try:
                        result=decide_case(store,cfg["machine"],state["epoch"],case,authority,cfg["governorEvidence"],evaluate,target=target)
                    except BudgetExhausted:
                        result=None
                result=result or default(case,GRANT_TURNS)
            if result["route"]=="await-evidence":
                continue
            above=None
            if result.get("route")=="implement" and result.get("choice")==PRODUCT:
                try:
                    above=(parent or default_parent(cfg))(issue)
                except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError):
                    above=None
            row=apply_ruling(cfg,store,state["epoch"],issue,case,result,int(clock()),load=load,parent=above)
            if row:
                print(f"Task #{key} Governor ruling on its {row['stage']} finding: "
                      +(row.get("choice") or "none, "+row["reason"]),file=sys.stderr,flush=True)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{key} Governor ruling pending: {fault(error)}: {' '.join(str(error).split())[:300]}",
                  file=sys.stderr,flush=True)


def default_parent(cfg):
    from .config import project_binding
    return lambda issue:task_parent(project_binding(cfg["worktree"]),issue)
