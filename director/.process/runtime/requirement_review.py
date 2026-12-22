"""Check a business analyst's criterion mappings against the measured native hierarchy."""
from pathlib import PurePosixPath
import json
import re
import subprocess
from .dispatch import Refused
from .split_coverage import split_gaps


class SourceChanged(Refused):
    pass



def closing_line(text):
    """Whether this is the line that closes a Question, alone or behind the hidden marker the process signs with."""
    return bool(re.fullmatch(r"Closed \d{4}-\d{2}-\d{2}\.",re.sub(r"\A\s*<!-- process-[a-z-]+:[a-f0-9]{64} -->\s*","",text).strip()))

def verify_source(repository,head,ref):
    if (not isinstance(ref,dict) or set(ref)!={"path","blob","quote"} or not isinstance(ref["path"],str)
            or not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}",str(ref["blob"]))
            or not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}",head) or not description(ref["quote"])):
        raise Refused("existing work needs a pinned source file and a verbatim observation")
    path=PurePosixPath(ref["path"])
    if str(path)!=ref["path"] or path.is_absolute() or not path.parts or any(p in {".git",".."} for p in path.parts):
        raise Refused("existing work evidence escaped the project source")
    command=["git","--no-replace-objects","-C",repository]
    tree=subprocess.run([*command,"--literal-pathspecs","ls-tree","-z",head,"--",str(path)],capture_output=True,check=True,timeout=60)
    if (tree.stdout.split(b"\t",1)[0] not in {f"{mode} blob {ref['blob']}".encode() for mode in ("100644","100755")}
            or tree.stdout.partition(b"\t")[2]!=str(path).encode()+b"\0"):
        raise SourceChanged(f"source evidence changed for {path}")
    content=subprocess.run([*command,"cat-file","blob",ref["blob"]],capture_output=True,check=True,timeout=60)
    if ref["quote"].encode() not in content.stdout:
        raise Refused(f"quoted evidence is absent from {path}")


def indexed(rows,key,expected,kind):
    if not isinstance(rows,list) or any(not isinstance(row,dict) or type(row.get(key))!=int for row in rows):
        raise Refused(f"invalid {kind} assessment: every row is an object whose integer {key!r} names the {kind} it assesses")
    found={row[key]:row for row in rows}
    if set(found)!=set(expected) or len(rows)!=len(found):
        raise Refused("assessment must cover each "+kind+" exactly once")
    return found


def description(value):
    return isinstance(value,str) and bool(value.strip()) and len(value)<=4000


def scope_conflicts(items,rows,tasks):
    if not isinstance(rows,list):
        raise Refused("an assessment must identify scope conflicts or record an empty list")
    failures=[]
    for row in rows:
        if (not isinstance(row,dict) or set(row)!={"kind","reason","citations"} or
                row["kind"] not in ("contradiction","duplicate-owner","dependency-conflict") or not description(row["reason"])
                or not isinstance(row["citations"],list) or len(row["citations"])<2):
            raise Refused("scope conflict needs its type, reason and both affected criteria")
        affected=set()
        for citation in row["citations"]:
            if not isinstance(citation,dict) or set(citation)!={"issue","criterion","quote"}:
                raise Refused("scope conflict requires a written criterion citation: each citation is exactly "
                              '{"issue":<number>,"criterion":<number>,"quote":"<verbatim criterion text>"}')
            issue,n=citation["issue"],citation["criterion"]
            if (type(issue)!=int or issue not in items or type(n)!=int or not 1<=n<=len(items[issue]["criteria"])
                    or not description(citation["quote"]) or citation["quote"] not in items[issue]["criteria"][n-1]
                    or (issue,n) in affected):
                raise Refused(f"scope conflict citation differs from the written criterion: #{issue} criterion {n} must be one "
                              "of the numbered written criteria of the Requirement or its Tasks, with a quote copied from its text")
            affected.add((issue,n))
        related=sorted({i for i,_ in affected})
        if row["kind"]=="duplicate-owner" and len(set(related).intersection(tasks))<2:
            raise Refused("duplicated ownership must identify two distinct delivery Tasks")
        failures.extend(dict(issue=i,criterion=n,reason=row["reason"],conflict=row["kind"],affected=related)
                        for i,n in sorted(affected))
    return failures


def answered_criteria(context,rows):
    """The owner's recorded answers that decide Requirement criteria: for each Question in the owner's Answered state (resolved)
    that the review applies to criteria, the criteria and the id of the answer comment the review cites, when that comment is the
    owner's own (never one the process wrote). Nothing for a Question that is open, uncited or applies to no criterion."""
    from .requirement_context import own_comment
    native={q["number"]:q for q in context.get("questions",[])}
    found=[]
    for row in rows if isinstance(rows,list) else []:
        q=native.get(row.get("issue")) if isinstance(row,dict) and type(row.get("issue"))==int else None
        answer=row.get("answer") if q else None
        applies=row.get("criteria") if q else None
        # A malformed report is refused where its questions are validated (question_routes), never broken here.
        if (not q or not q.get("resolved") or not isinstance(applies,list) or not applies
                or any(type(i)!=int for i in applies) or not isinstance(answer,dict)):
            continue
        comment=answer.get("comment")
        comment=int(comment) if isinstance(comment,str) and comment.strip().isdigit() else comment
        mine=[c for c in q.get("ownerComments",[]) if c["id"]==comment and not own_comment(c["body"])]
        if mine and isinstance(answer.get("quote"),str) and answer["quote"] in mine[0]["body"]:
            cited=answer.get("incorporated")
            carried=isinstance(cited,list) and {c.get("criterion") for c in cited if isinstance(c,dict)}==set(applies)
            found.append(dict(question=q["number"],criteria=set(applies),comment=comment,carried=carried))
    return found


def record_resolution(found,number,answers):
    """Mark each contradiction the written record already decides, so that an agent resolves it and the owner is never asked:
    a Task's text against its Requirement is decided by the Requirement's written criteria (`task-text`: the Task is corrected
    to match); a contradiction that cites a Requirement criterion an answered Question of the owner decides is decided by that
    answer (`owner-answer`, with the answer's comment id: the criterion is rewritten from it). Anything else, including an
    unrelated answered Question, is a genuine product choice and stays unmarked: one Question."""
    covered=set().union(*(a["criteria"] for a in answers)) if answers else set()
    for gap in found:
        if gap["conflict"]!="contradiction":
            continue
        cited={g["criterion"] for g in found if g["reason"]==gap["reason"] and g["issue"]==number}
        # An answer decides the contradiction only when one answered Question covers EVERY Requirement criterion it cites;
        # a criterion no answer covers still needs the owner, and the one Question names that part.
        decided=next((a for a in answers if cited and cited<=a["criteria"]),None)
        # The later recorded owner statement wins over the Requirement's older written text, so an answer that decides the cited
        # criteria is looked at first: only without one does the Requirement's text decide the Task's.
        if decided:
            gap["resolution"]="owner-answer"
            gap["answerComment"]=decided["comment"]
            gap["requirementMatches"]=bool(decided.get("carried"))
        elif number in gap["affected"] and any(issue!=number for issue in gap["affected"]):
            gap["resolution"]="task-text"
        elif gap["issue"]==number and gap.get("criterion") not in covered:
            gap["undecided"]=True


def verify_prerequisites(dependencies, tasks, repository, verify_existing, *, delivered=(), reviewed=None):
    """Check each reviewed prerequisite against the native edge and both written criteria. The edge on a producer
    that was delivered since the review closes with that Task: it counts as it stood in the reviewed context."""
    held=lambda rows,p:any(edge["number"]==p and edge["rule"]=="same-parent-peer"
                           and edge["repository"].casefold()==repository.casefold() for edge in rows)
    before={row["number"]:row for row in (reviewed or {}).get("tasks",[])}
    if not isinstance(dependencies,list):
        raise Refused("prerequisite evidence must identify individual Task relationships")
    verified=set()
    for proof in dependencies:
        if not isinstance(proof,dict) or set(proof)!={"consumer","producer","needs","delivers","input","source"}:
            raise Refused("a prerequisite must name the needed input, its source and both written outcomes")
        n,p=proof["consumer"],proof["producer"]
        def refuse(detail):
            raise Refused("prerequisite evidence must match the native edge, both written criteria and observed input: "+detail)
        if not description(repository) or type(n)!=int or type(p)!=int or n==p or n not in tasks or p not in tasks or (n,p) in verified:
            refuse("consumer and producer must be two distinct direct Tasks, each pair named once")
        if proof["needs"] not in tasks[n]["criteria"]:
            refuse(f"needs must copy one written criterion of #{n} exactly")
        if proof["delivers"] not in tasks[p]["criteria"]:
            refuse(f"delivers must copy one written criterion of #{p} exactly")
        if not description(proof["input"]) or not isinstance(proof["source"],dict) or not description(proof["source"].get("quote")):
            refuse("input and source.quote must each be written text")
        if proof["input"] not in proof["source"].get("quote",""):
            refuse("input must appear character for character inside source.quote; "
                   "use the identifier or text the source line itself contains")
        if not held(tasks[n].get("dependencies",[]),p) and not (
                p in delivered and held((before.get(n) or {}).get("dependencies",[]),p)):
            refuse(f"#{n} has no native dependency on #{p}; report an unrecorded dependency in conflicts or gaps instead")
        verify_existing(proof["source"])
        verified.add((n,p))


UNSUPPORTED="unsupported dependency"
MISSING_TASK="missing-task"


def unsupported_edge(gap,tasks):
    """A finding that a native dependency edge is unsupported, reported as {"kind": "unsupported-dependency", "edge":
    {"task": N, "blocker": B}}. The edge must be one the review was given; the kit writes it into the finding's words in
    a fixed form, so what ends the wait never depends on how the reviewer words the sentence."""
    edge=gap["edge"]
    if (gap["kind"]!="unsupported-dependency" or not isinstance(edge,dict) or set(edge)!={"task","blocker"}
            or type(edge["task"])!=int or type(edge["blocker"])!=int or edge["task"] not in tasks
            or not any(row["number"]==edge["blocker"] for row in tasks[edge["task"]].get("dependencies",[]))):
        raise Refused("an unsupported-dependency finding must name {task, blocker} of a native dependency edge in the context")
    return dict(gap,reason=f"{UNSUPPORTED} #{edge['task']} -> #{edge['blocker']}: {gap['reason']}")


def iteration_gaps(context):
    number = context["requirement"]["number"]
    work = context.get("workload", {})
    capacity = context.get("capacity")
    size = context["size"]
    failures = []
    if work.get("cycle"):
        chain = " -> ".join(f"#{n}" for n in work["cycle"])
        failures.append(dict(issue=number, reason=f"Native Task dependencies form a cycle: {chain}"))
    if capacity and (work.get("longestKnownMinutes") or 0) > capacity["durationDays"] * 24 * 60:
        chain = " -> ".join(f"#{n}" for n in work["longestKnownChain"])
        failures.append(dict(issue=number, reason=f"Recorded sequential work on {chain} exceeds the full iteration duration"))
    if capacity and not capacity["fits"]:
        failures.append(dict(issue=number,reason=f"Iteration has {capacity['availableSlots']} available Task slots for "
                             f"{len(capacity['additionalTasks'])} additional Tasks"))
    if not size["ready"]:
        failures.append(dict(issue=number,reason=f"Requirement sizing failed ({size['proposedCount']} Tasks, other iteration {size['otherIteration']})"))
    return failures


def criterion_delivery_gaps(number, index, row, tasks, retired, verify_existing):
    """Check implementation and verification evidence for one written criterion."""
    if set(row) != {"criterion", "expected", "implementation", "verification", "existing"}:
        raise Refused(f"invalid coverage fields for #{number} criterion {index}")
    gaps = []
    if not description(row["expected"]):
        gaps.append(dict(issue=number, criterion=index, reason="missing observable expected result"))
    existing = row["existing"]
    if not isinstance(existing, dict) or set(existing) != {"implementation", "verification"}:
        raise Refused("invalid existing implementation evidence")
    for role in ("implementation", "verification"):
        refs = row[role]
        if not isinstance(refs, list) or not isinstance(existing[role], list):
            raise Refused("invalid child Task coverage")
        for source in existing[role]:
            verify_existing(source)
        if not refs and not existing[role]:
            gaps.append(dict(issue=number, criterion=index, reason=f"missing {role} coverage"))
        seen = set()
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) != {"task", "criterion"}:
                raise Refused("coverage must name a direct Task criterion")
            task, criterion = ref["task"], ref["criterion"]
            if (type(task) is not int or task not in tasks or type(criterion) is not int
                    or not 1 <= criterion <= len(tasks[task]["criteria"]) or (task, criterion) in seen):
                if type(task) is not int or task not in tasks:
                    why=f"#{task} is not a direct Task; the direct Tasks are "+", ".join(f"#{t}" for t in sorted(tasks))
                elif type(criterion) is not int or not 1<=criterion<=len(tasks[task]["criteria"]):
                    count=len(tasks[task]["criteria"])
                    given=(f"; you gave {json.dumps(criterion)[:80]}, and a criterion is cited by its number, never its text"
                           if type(criterion) is not int else f"; you gave {criterion}")
                    choices="; ".join(f"{n}: {text[:100]}" for n,text in enumerate(tasks[task]["criteria"],1))
                    why=(f"Task #{task} has {count} numbered written criteria, so criterion must be a whole number 1 to {count}{given}. "
                         f"They are, in order: {choices}" if count
                         else f"Task #{task} has no numbered written criterion to cite")
                else:
                    why=f"Task #{task} criterion {criterion} is named twice"
                raise Refused(f"invalid direct Task criterion for #{number} criterion {index}: {why}")
            seen.add((task, criterion))
            if task in retired:
                gaps.append(dict(issue=task, reason=f"retired aggregate cannot supply {role} for Requirement criterion {index}"))
    return gaps


INDEPENDENT="holds independent outcomes; an existing Requirement or Task is never split"
# What the process measures about the size and placement of issues that already exist. It is said to the program
# manager and holds nothing: an existing Requirement is never split and an existing Task never moved to make it fit.
ADVISORY=("Iteration has ","Requirement sizing failed (")
ADVISED="program-manager"
# A reviewer's own finding about the number of existing Tasks or their fit in the iteration is the same advice,
# whatever report it stands in: the brief asks for it in notes, and a report written before that cannot hold.
SIZE_FINDING=re.compile(r"overLimit|more than ten (?:direct )?Tasks|fit the (?:measured |working )?iteration|availableSlots|"
                        r"available Task slots|iteration(?:'s)? (?:Task )?(?:cap|capacity|limit)",re.I)


def advisory(gap):
    from .split_coverage import SINGLE
    return gap["reason"].startswith(ADVISORY) or gap["reason"]==SINGLE


def evaluate(context,report,verify_existing,*,split_sources=(),reviewed=None):
    root=context["requirement"]
    number=root["number"]
    if not isinstance(report,dict) or report.get("digest")!=context["digest"]:
        raise Refused(f"coverage assessment is stale for Requirement #{number}")
    fields={"digest","outcomes","criteria","questions","gaps"}
    if "prerequisites" in report:
        fields.add("prerequisites")
    if context.get("checkConflicts") or "conflicts" in report:
        fields.add("conflicts")
    if "newTasks" in report:
        fields.add("newTasks")
    if "requirementSplit" in report:
        fields.add("requirementSplit")
    if "notes" in report:
        fields.add("notes")
    if set(report) not in (fields,fields|{"splitCoverage"}):
        raise Refused("invalid coverage assessment fields")
    tasks={row["number"]:row for row in context["tasks"]}
    verify_prerequisites(report.get("prerequisites",[]), tasks, context.get("repository"), verify_existing,
                         delivered=set(context.get("delivered",[])), reviewed=reviewed)
    items={number:root,**tasks}
    failures=[]
    if "conflicts" in fields:
        found=scope_conflicts(items,report["conflicts"],tasks)
        record_resolution(found,number,answered_criteria(context,report.get("questions")))
        failures.extend(found)
    measured=iteration_gaps(context)
    failures.extend(gap for gap in measured if not advisory(gap))
    advice=[gap for gap in measured if advisory(gap)]
    size=context["size"]
    capacity=context.get("capacity")
    work=context.get("workload",{})
    outcomes=indexed(report["outcomes"],"issue",items,"Requirement or Task")
    compound={}
    for n,row in outcomes.items():
        results=row.get("results")
        if (set(row)!={"issue","results"} or not isinstance(results,list) or
                any(not description(text) for text in results) or len(set(results))!=len(results)):
            raise Refused(f"invalid independently demonstrable outcomes on #{n}")
        if len(results)!=1:
            compound[n]=results
    retired={s["issue"] for s in split_sources if s["issue"] in tasks and tasks[s["issue"]]["state"]=="closed"}
    assignments=report.get("splitCoverage",[])
    split_failures=(split_gaps(split_sources,assignments,tasks,outcomes,context["repository"])
                   if split_sources or "splitCoverage" in report else [])
    transfers={}
    if not split_failures:
        for assignment in assignments:
            owners=[r["task"] for r in assignment["owners"]]
            if assignment["issue"] not in owners:
                transfers[assignment["issue"]]=sorted(owners)
        retired.update(transfers)
    # An issue that exists keeps its shape: one that holds more than one outcome is said, never held back or split.
    notes=[]
    for n,results in compound.items():
        if n not in retired and results:
            notes.append(dict(issue=n,reason=INDEPENDENT,outcomes=results))
        elif n not in retired:
            failures.append(dict(issue=n,reason="missing verifiable outcome",outcomes=results))
    criteria=indexed(report["criteria"],"criterion",range(1,len(root["criteria"])+1),"Requirement criterion")
    if not criteria:
        failures.append(dict(issue=number,reason="missing written acceptance criteria"))
    for i,row in criteria.items():
        failures.extend(criterion_delivery_gaps(number, i, row, tasks, retired, verify_existing))
    routes,decision_gaps=question_routes(context["questions"],report["questions"],root["criteria"],context["feature"]["number"],context.get("decisionOwner"),root)
    failures.extend(decision_gaps)
    gaps=report["gaps"]
    if not isinstance(gaps,list):
        raise Refused("invalid analyst findings")
    question_ids={q["number"] for q in context["questions"]}
    for gap in gaps:
        if (not isinstance(gap,dict) or set(gap) not in ({"issue","reason"},{"issue","reason","kind","edge"},{"issue","reason","kind"})
                or ("edge" not in gap and "kind" in gap and gap["kind"]!=MISSING_TASK) or type(gap["issue"])!=int
                or gap["issue"] not in items.keys()|question_ids or not description(gap["reason"])):
            raise Refused("analyst gaps must name an affected issue and its missing result or decision")
        if "edge" in gap:
            gap=unsupported_edge(gap,tasks)
            gaps[gaps.index(next(g for g in gaps if g.get("edge")==gap["edge"] and g["issue"]==gap["issue"]))]=gap
        if SIZE_FINDING.search(gap["reason"]):
            advice.append(gap)
        else:
            failures.append(gap)
    gaps=[gap for gap in gaps if gap not in advice]
    if any(gap.get("kind")==MISSING_TASK for gap in gaps) and not report.get("newTasks"):
        raise Refused('a gap of kind "missing-task" says a Task is missing: supply newTasks (one {title,body,covers} entry for each '
                      "missing Task, as the brief describes) so the process can file it, or drop the gap if no Task is missing")
    for note in report.get("notes",[]) if isinstance(report.get("notes",[]),list) else [None]:
        if (not isinstance(note,dict) or set(note)!={"issue","reason"} or type(note["issue"])!=int
                or note["issue"] not in items.keys()|question_ids or not description(note["reason"])):
            raise Refused("analyst notes must name an issue and what was observed")
        notes.append(note)
    failures.extend(gap for gap in split_failures if not advisory(gap))
    # An existing Task that holds more than one outcome keeps its shape: said, in the words of that rule.
    advice.extend(dict(issue=gap["issue"],reason=INDEPENDENT) for gap in split_failures if advisory(gap))
    notes.extend(dict(gap,owner=ADVISED) for gap in advice)
    proposals=[]
    if report.get("newTasks") is not None:
        from .planning_filing import verify_tasks
        proposals=verify_tasks(context,report)
    coverage_gaps={"missing implementation coverage","missing verification coverage"}
    if (proposals and not size["proposedCount"] and size.get("iteration") and not size["otherIteration"]
            and not size.get("placementDecision")):
        coverage_gaps.add("Requirement sizing failed (0 Tasks, other iteration [])")
    may_file=proposals and all(g["reason"] in coverage_gaps and g["issue"]==number for g in failures if not g.get("clerical"))
    partition=None
    if "requirementSplit" in report:
        from .requirement_split import check_partition,sibling_scopes
        oversized=((size["proposedCount"]>10 and not size["ready"]) or size["otherIteration"] or
                   capacity and (not capacity["fits"] or (work.get("longestKnownMinutes") or 0)>capacity["durationDays"]*24*60))
        partition=check_partition(context,report,criteria,outcomes[number]["results"],oversized)
        partition["siblings"]=sibling_scopes(context,partition)
    delivers={}
    for i,row in criteria.items():
        for role in ("implementation","verification"):
            for owner in row[role]:
                delivers.setdefault(str(owner["task"]),set()).add(i)
    return dict(requirement=number,digest=context["digest"],ready=not failures,gaps=failures,
                **({"delivers":{task:sorted(found) for task,found in sorted(delivers.items())}} if delivers and failures else {}),
                **({"findings":list(gaps)} if gaps else {}),**({"notes":notes} if notes else {}),
                **({"resolvedQuestions":sorted(q["number"] for q in context["questions"] if q["resolved"])} if failures else {}),
                **({"requirementSplit":partition} if partition else {}),
                **({"taskProposals":len(proposals)} if may_file and not gaps else {}),
                **({"proposedTasks":len(proposals)} if proposals else {}),
                **({"questionRoutes":routes} if routes else {}),
                **({"splitDeliveries":transfers} if transfers and not failures else {}))


def citation_lacks(n,applies,citations,criteria,root):
    """What is wrong with the quotes a report gives for an answered Question that it lists as applying to criteria, as the
    message the reviewer is refused with: each criterion in the Question's own list needs one verbatim quote of the
    written criterion, or must come out of the list. Nothing when the quotes cover the list exactly."""
    good=set()
    bad=[]
    seen=set()
    for c in citations:
        # Several distinct verbatim quotes of one criterion are fine (a criterion may state the answer in two places); the
        # same quote twice is not.
        if (isinstance(c,dict) and set(c)=={"criterion","quote"} and type(c["criterion"])==int and c["criterion"] in applies
                and description(c["quote"]) and c["quote"] in criteria[c["criterion"]-1] and (c["criterion"],c["quote"]) not in seen):
            seen.add((c["criterion"],c["quote"]))
            good.add(c["criterion"])
        else:
            bad.append(c)
    missing=[i for i in applies if i not in good]
    if not missing and not bad:
        return ""
    number=f"#{root['number']}" if root else "the Requirement"
    first=(missing or applies)[0]
    parts=[]
    if missing:
        parts.append("criteria "+", ".join(map(str,missing))+" of its criteria list have no verbatim quote")
    if bad:
        parts.append(f"{len(bad)} citation(s) are not exactly {{\"criterion\":<a number in its criteria list>,\"quote\":<text copied verbatim from that written criterion>}}")
    return (f"Question #{n} lists criteria {', '.join(map(str,applies))} as applying, but {'; '.join(parts)}. For each listed criterion "
            f"cite a verbatim quote, for example {{\"criterion\":{first},\"quote\":\"<words copied from criterion {first} of "
            f"{number}>\"}} in answer.incorporated, or remove that criterion from this Question's \"criteria\" because the "
            "answer does not govern it, or leave answer.incorporated out to say the answer is written into no criterion.")


def question_routes(native,assessment,criteria,feature,owner,root=None):
    questions=indexed(assessment,"issue",[q["number"] for q in native],"Question")
    failures=[]
    routes=[]
    for q in native:
        n=q["number"]
        row=questions[n]
        applies=row.get("criteria")
        if (set(row)!={"issue","criteria","reason","answer"} or not description(row["reason"]) or not isinstance(applies,list)
                or any(type(i)!=int or not 1<=i<=len(criteria) for i in applies) or len(set(applies))!=len(applies)):
            raise Refused(f"Question #{n} requires an explicit applicability decision")
        if q["parent"]==feature and not applies:
            continue
        answer=row["answer"]
        comments={r["id"]:r["body"] for r in q["ownerComments"]}
        if isinstance(answer,dict) and isinstance(answer.get("comment"),str) and answer["comment"].strip().isdigit():
            # A comment id written as digits is the same id: a typing slip of the reviewer is no missing answer.
            answer=dict(answer,comment=int(answer["comment"]))
        cited=(isinstance(answer,dict) and set(answer)-{"incorporated"}=={"comment","quote"}
               and type(answer["comment"])==int and description(answer["quote"])
               and answer["quote"] in comments.get(answer["comment"],"")
               and not closing_line(answer["quote"]))
        if not q["resolved"] or not cited:
            failures.append(dict(issue=n,reason="applicable Question needs a recorded owner answer and resolution"))
            prior=[i for i,body in comments.items() if not closing_line(body)]
            if prior:
                routes.append(dict(issue=n,parent=q["parent"],criteria=applies,role="business-analyst",
                                   comments=prior,next="reconcile-owner-response"))
            else:
                routes.append(dict(issue=n,parent=q["parent"],criteria=applies,role="product-owner",
                                   owner=owner,next="record-answer-on-backlog-question"))
            continue
        citations=answer.get("incorporated")
        if isinstance(citations,list) and citations:
            lacking=citation_lacks(n,applies,citations,criteria,root)
            if lacking:
                raise Refused(lacking)
        if (not applies or not isinstance(citations,list) or not citations or
                any(not isinstance(c,dict) or set(c)!={"criterion","quote"} or type(c["criterion"])!=int
                    or c["criterion"] not in applies or not description(c["quote"])
                    or c["quote"] not in criteria[c["criterion"]-1] for c in citations)
                or {c["criterion"] for c in citations}!=set(applies)):
            # The Question is answered and resolved: only the wording of the criteria is left, which holds no Task.
            failures.append(dict(issue=n,reason="owner answer needs a current written criterion citation for each affected outcome",
                                 clerical=True))
            routes.append(dict(issue=n,parent=q["parent"],criteria=applies,role="business-analyst",answerComment=answer["comment"],
                               next="incorporate-answer-in-written-criteria"))
    return routes,failures


def numbered_criteria(context):
    """Each direct Task's written criteria as the validator counts them: {"852": [{"criterion": 1, "text": ...}]}. A
    result cites a Task criterion by that number, never by its text."""
    return {str(row["number"]):[dict(criterion=n,text=text) for n,text in enumerate(row["criteria"],1)]
            for row in context.get("tasks",[])}
