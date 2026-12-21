"""Send a Task whose written criteria changed after its plan was approved back to its plan, by the process itself.

The product owner may add, change or remove an acceptance criterion of a Task at any time. A plan approved against the
earlier criteria no longer covers them, and the project's start of that plan refuses it (task_start.CriteriaChanged).
Nobody on the Task's team can lift that and the Governor has nothing to rule on, so the process does it: the approved
plan is superseded by a recorded plan scope decision that carries the new criteria and the files the approved plan
covered, the Task returns to plan (its architect drafts a plan for the new criteria, the plan review judges it, and
the start then passes on that plan), and its branch, pull request and delivered commits stay as they are. The turns
of the draft and the review stages up to now are credited as lost to a change the process answers, so that the new
plan has the stage limits the first had."""
import difflib
import re

from .dispatch import Refused

SOURCE="the process, on the Task's criteria changing after its plan was approved"


def plain(text):
    """A criterion as written: its whitespace collapsed and a number the process put in front of it left out."""
    return re.sub(r"^\d+[.)]\s+",""," ".join(str(text).split()))


def changes(old,new):
    """(added, changed, removed) between two lists of criterion texts, as (number, text) and (number, old, new) rows.
    Numbers are the criterion's place in the list it is from: a new one for what was added or changed, an old one
    for what was removed. A criterion that only moved or was renumbered is none of them."""
    before,after=[plain(text) for text in old],[plain(text) for text in new]
    added,changed,removed=[],[],[]
    for tag,i1,i2,j1,j2 in difflib.SequenceMatcher(None,before,after,autojunk=False).get_opcodes():
        if tag=="insert":
            added+=[(j+1,new[j]) for j in range(j1,j2)]
        elif tag=="delete":
            removed+=[(i+1,old[i]) for i in range(i1,i2)]
        elif tag=="replace":
            pairs=min(i2-i1,j2-j1)
            changed+=[(j1+k+1,old[i1+k],new[j1+k]) for k in range(pairs)]
            added+=[(j+1,new[j]) for j in range(j1+pairs,j2)]
            removed+=[(i+1,old[i]) for i in range(i1+pairs,i2)]
    return added,changed,removed


def difference(old,new):
    """The exact change of the numbered criteria, in words: what the architect and the reviewer are told."""
    added,changed,removed=changes(old,new)
    lines=[]
    lines+=[f"Added criterion {number}: {text}" for number,text in added]
    lines+=[f"Changed criterion {number}: was \"{was}\"; now \"{now}\"" for number,was,now in changed]
    lines+=[f"Removed criterion {number} (it read: {text})" for number,text in removed]
    return "\n".join(lines)


def returns(task,found):
    """Whether this approved, unstarted-or-delivered Task whose start was refused for its criteria is to go back to
    plan: it holds an approved plan, no turn is out, and the tracker's criteria differ from its own."""
    return bool(task.get("approvedPlan") and not task.get("active") and task.get("stage")=="development"
                and [plain(text) for text in task["criteria"]]!=[plain(text) for text in found])


def credit(state,issue,task):
    """Count the turns of the draft and plan-review stages up to now as lost to a fault the process answers
    (dispatch.process_fault_turns), so that the stage limits are not spent by a change nobody on the team made."""
    kept=list(task.get("processFaultTurns",[]))
    new=[key for stage in ("refinement","plan") for key in state.get("stages",{}).get(f"{issue}/{stage}",[]) if key not in kept]
    if new:
        task["processFaultTurns"]=kept+new
    return new


def rerecord(state,issue,found):
    """Record the criteria the project now reads when they are the Task's own words written differently (spacing, the
    number in front of a line): the approved plan covers them as it stands, so nothing returns to plan. Returns True when
    the Task's recorded criteria were replaced."""
    task=state["tasks"][str(issue)]
    own=list(task.get("criteria") or [])
    if (own and own!=list(found) and not task.get("active") and task.get("approvedPlan")
            and [plain(text) for text in own]==[plain(text) for text in found]):
        task["criteria"]=list(found)
        task.pop("publicationError",None)
        return True
    return False


def apply(state,issue,found,now,*,read_plan_text,machine):
    """Record the return of the Task to its plan for criteria `found`, in `state`. Returns the decision and the
    words of the change. Raises Refused when the Task is not in the state this answers."""
    from .broker import record_successor
    from .scope_amendment import carried
    from .plans import extract_scope
    task=state["tasks"][str(issue)]
    if not returns(task,found):
        raise Refused("the Task is not an approved plan whose criteria changed")
    said=difference(task["criteria"],found)
    files=sorted({*extract_scope(read_plan_text(task["approvedPlan"]),task["criteria"]),*carried(state,issue)})
    resources=task.get("resources") or {}
    request=dict(issue=issue,epoch=state["epoch"],approved=task["approvedPlan"],criteria=list(found),
                 resources=dict(files=files,sql=bool(resources.get("sql")),heavy=bool(resources.get("heavy"))),source=SOURCE,
                 reason=("The Task's written criteria changed after its plan was approved. "+said)[:4000])
    previous=list(task["criteria"])
    result,_=record_successor(state,request,machine=machine,read_plan_text=read_plan_text,check_registration=None)
    task.setdefault("criteriaChanges",[]).append(dict(decision=result["decision"],plan=request["approved"],before=previous,
                                                      after=list(found),change=said,at=now))
    credit(state,issue,task)
    task.pop("publicationError",None)
    return result["decision"],said


def brief(task):
    """What the architect drafting the plan and the review of it are told of the criteria that changed, or ''."""
    row=next((row for row in task.get("criteriaChanges",[]) if row["decision"]==task.get("scopeDecision")),None)
    if not row:
        return ""
    return ("\nThe product owner changed this Task's written acceptance criteria after its plan was approved. The criteria "
            "in this brief are the current ones; the approved plan was written for the earlier ones, and this plan must "
            "cover the current ones. The exact change of the numbered criteria:\n"+row["change"]+
            "\nThe Task's branch, pull request and commits already delivered stay: plan only what these criteria still "
            "need, and say in the plan which delivered work already meets which criterion.")
