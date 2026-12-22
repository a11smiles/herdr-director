"""Dispatch one read-only Requirement assessment per measured scope under its lifetime budget."""
import hashlib
import json
from pathlib import Path
import subprocess
import time

from .authority import canonical
from .admission import LaunchHeld
from .broker import CapacityFull
from .dispatch import BudgetExhausted,Refused,reserve,unstarted
from .effects import deliver,send_reserved
from .journal import Conflict
from .harness import launch_argv
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .requirement_context import requirement_context
from .requirement_review import evaluate,verify_source,SourceChanged,numbered_criteria
from .split_coverage import current_sources,task_sources
from .task_links import owned_state
from .train_source import git
from .tracker import task_readiness
from .seat_yield import fault
from .journal import look


def _file_edges(cfg,store,binding,enabled,requirement,edges):
    """File each unsupported dependency edge that is still recorded, once, for the architect. An edge already filed is never read
    again (no tracker read on an idle pass); an edge whose Tasks cannot be read now is not filed on this pass and is tried the next
    (a read failure is transient); an edge no longer recorded is dropped (the correction step notes it)."""
    from .blockers import blocker_report
    from .correction_release import edge_key,file_edges,filed
    from .requirement_correction import FAILURES,note_filing,typed_edge
    state=owned_state(cfg,store,binding,enabled)[1]
    recorded={}
    live=[]
    for gap in edges:
        task,blocker=typed_edge(gap)
        if filed(state,requirement,*edge_key((task,blocker))):
            continue
        try:
            if task not in recorded:
                recorded[task]={row["number"] for row in blocker_report(binding,task)["relationships"] if row["state"]=="open"}
        except FAILURES:
            continue
        if blocker in recorded[task]:
            live.append(gap)
    try:
        file_edges(cfg,store,binding,enabled,requirement,live)
        note_filing(cfg,store,binding,enabled,requirement,"edges",None)
    except (Conflict,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        note_filing(cfg,store,binding,enabled,requirement,"edges",error)


def _file_texts(cfg,store,binding,enabled,requirement,texts):
    """File each gap about the text of a complete Task once for the architect; it holds no Task. Nothing here can stop the review."""
    from .correction_release import file_texts
    from .requirement_correction import note_filing
    try:
        file_texts(cfg,store,binding,enabled,requirement,texts)
        note_filing(cfg,store,binding,enabled,requirement,"texts",None)
    except (Conflict,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        note_filing(cfg,store,binding,enabled,requirement,"texts",error)


def task_review(cfg,store,binding,issue,enabled,capacity,*,ready=task_readiness,review=None,correct=None,file=None,conflict=None,observe=None,clock=time.time):
    from .scope_reconciliation import pending_scope
    def amendment(state):
        for parent,split in (state or {}).get("requirementSplits",{}).items():
            if split["status"]!="complete" and issue in split["tasks"]:
                return dict(issue=issue,ready=False,next="reconcile-sibling-hierarchy",receipt=split["receipt"],
                            gaps=[dict(issue=issue,reason=f"Requirement #{parent} is transferring this Task's native ownership")])
        receipt=pending_scope(state or {},issue)
        if receipt:
            return dict(issue=issue,ready=False,next="reconcile-task-scope",receipt=receipt,
                        gaps=[dict(issue=issue,reason="the approved Task amendment is awaiting native readback")])
    if not binding["project"].get("tracker",{}).get("requirementCoverage"):
        return amendment(look(store)[1]) or dict(issue=issue,ready=True,next="project-readiness")
    from .iteration_fit import warm_board
    from .tracker import query
    warm_board(binding,query)   # the board's pages are read while this Task is measured, for the Requirement it reaches
    _,state=owned_state(cfg,store,binding,enabled)
    def transferred(state):
        assignment=state.get("aggregateDeliveries",{}).get(str(issue))
        if assignment:
            return dict(issue=issue,ready=False,next="use-split-delivery-tasks",targets=assignment["targets"],
                        gaps=[dict(issue=issue,reason="the original aggregate has transferred its delivery scope")])
    previous=amendment(state) or transferred(state)
    if previous:
        return previous
    def missing(error):
        reason=str(error) if isinstance(error,Refused) else fault(error)
        return dict(issue=issue,ready=False,next="restore-readiness-evidence",
                    gaps=[dict(issue=issue,reason="cannot verify current readiness evidence: "+reason)])
    try:
        measured=ready(binding["root"],issue)
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
        return missing(error)
    # A Task whose pull request is already registered resumes that delivery, as selection does. Its parent
    # Requirement's sizing and review govern only work that has not started.
    published=(state.get("tasks",{}).get(str(issue)) or {}).get("publication") or {}
    resuming=(state.get("migrationInventory",{}).get(str(issue),{}).get("next")=="resume-existing-pr"
              or bool(published.get("pr") and not published.get("merged")))
    # Questions come before work starts. One that is still open, or asked while the Task is under work, never
    # holds a started Task back from its next stage or from Complete (workflows/questions.md, rule 7).
    started=resuming or str(issue) in state.get("tasks",{})
    def asked(gap):
        return gap["reason"].startswith(("Condition 2 failed: open Questions","open question dependency"))
    gaps=[gap for gap in measured.get("gaps",[]) if not (resuming and gap["issue"]!=issue
          and gap["reason"].startswith("Requirement sizing failed")) and not (started and asked(gap))]
    if gaps or not (measured["ready"] or started):
        return dict(issue=issue,ready=False,next="correct-task-readiness",gaps=gaps)
    if resuming:
        return dict(issue=issue,ready=True,next="existing-pr-ready")
    from .scope_intake import adopted_until
    if issue<=adopted_until(state.get("scopeIntake"),binding):
        # Work that existed when the project first started is adopted on its written readiness; no analyst session is needed.
        return dict(issue=issue,ready=True,next="adopted-task-ready")
    parent=measured["size"]
    if parent is None:
        return dict(issue=issue,ready=True,next="bug-task-ready")
    if correct is None and review is None:
        from .requirement_correction import advance
        correct=lambda verdict=None:advance(cfg,store,binding,parent["requirement"],enabled,verdict)
    def correcting(verdict=None):
        # A correct-requirement verdict is worked, not only recorded: the analyst writes the criteria it names.
        try:
            return correct(verdict) if correct else None
        except LaunchHeld:
            raise
        except (Conflict,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
            import sys
            print(f"Requirement #{parent['requirement']} correction did not advance: {error}",file=sys.stderr,flush=True)
            return None
    under_way=correcting()
    if under_way:
        from .requirement_correction import rewriting
        if issue in rewriting(cfg,look(store)[1],parent["requirement"]):
            return dict(issue=issue,requirement=parent["requirement"],ready=False,next=under_way,
                        gaps=[dict(issue=issue,reason="the business analyst is correcting its written criteria")])
    try:
        result=dict(review(cfg,store,binding,parent["requirement"],enabled,capacity) if review else
                    assess(cfg,store,binding,parent["requirement"],enabled,capacity,behalf=issue),issue=issue)
    except CapacityFull:
        raise
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
        return missing(error)
    digests=result.pop("taskCriteria",{})
    if not result["ready"] and result.get("next")=="correct-requirement":
        from .requirement_correction import blocking
        verdict=result
        if review is None and file is None:
            from .planning_filing import file_proposed
            file=lambda found:file_proposed(cfg,store,binding,parent["requirement"],found,enabled)
        if file and verdict.get("proposedTasks"):
            # Criteria nobody owns get their proposed Tasks filed: they hold the Requirement, not this Task.
            file(verdict)
        # What the review found wrong with the written criteria is corrected whether or not it holds this Task. A
        # gap the correction could not land is clerical: it is logged as a fault and holds no Task.
        step=correcting(verdict)
        from .requirement_correction import fault_pairs
        from .correction_release import holds_nothing,release
        from .requirement_correction import architect_gaps
        owed_architect=architect_gaps(look(store)[1],verdict)
        from .requirement_correction import typed_edge
        edges=[gap for gap in owed_architect if typed_edge(gap)]
        owed_architect=[gap for gap in owed_architect if gap not in edges]
        if edges:
            _file_edges(cfg,store,binding,enabled,parent["requirement"],edges)
        from .requirement_correction import text_gaps
        texts=text_gaps(look(store)[1],verdict)
        if texts:
            _file_texts(cfg,store,binding,enabled,parent["requirement"],texts)
        if owed_architect:
            # A dependency or duplicate-owner conflict no description settles: filed once for the architect, holding no Task.
            try:
                release(cfg,store,binding,enabled,parent["requirement"],issue,[],owed_architect,"a conflict between Tasks it could not support")
            except (Conflict,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
                import sys
                print(f"Requirement #{parent['requirement']} conflict not filed for the architect: {error}",file=sys.stderr,flush=True)
        # A product contradiction is the owner's whatever else the review found: its Question is filed in the first pass, not after
        # the analyst's turns that cannot touch it. (A dependency or duplicate-owner conflict was released to the architect above.)
        from .requirement_correction import conflicts as contradictions,file_conflicts as ask_contradictions
        found=contradictions(verdict)
        filed=[]
        if found and (conflict is not None or review is None):
            try:
                filed=(conflict or ask_contradictions)(cfg,store,binding,enabled,parent["requirement"],issue,dict(verdict,gaps=found)) or []
            except LaunchHeld:
                raise
            except (Conflict,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
                import sys
                print(f"Requirement #{parent['requirement']} contradiction not filed as a Question: {error}",file=sys.stderr,flush=True)
        _,live=look(store)
        result=blocking(verdict,issue,digests,fault_pairs(live,parent["requirement"])|holds_nothing(live,parent["requirement"],verdict))
        if not result["ready"]:
            from .requirement_correction import say_owner
            say_owner(parent["requirement"],issue,verdict,result,step,routed={" ".join(g.get("origin",g["reason"]).split()) for g in owed_architect})
        if step and not result["ready"]:
            result=dict(result,next=step)
            from .requirement_correction import QUESTION,conflicts,file_conflicts
            owed=conflicts(result) if step==QUESTION else []
            if owed and conflict is None and review is None:
                conflict=file_conflicts
            # The Task waits on a Question: each conflict it cites has its own, so the owner is asked about every one.
            reasons={" ".join(gap["reason"].split()) for gap in owed}
            owed=[(gap,number) for gap,number in filed if " ".join(gap["reason"].split()) in reasons] if owed and conflict else []
            if owed:
                named={" ".join(gap["reason"].split()):f" (Question #{number})" if number else " (its Question is being filed)"
                       for gap,number in owed}
                result=dict(result,gaps=[dict(gap,reason=gap["reason"]+named[" ".join(gap["reason"].split())])
                                         if " ".join(str(gap.get("reason","")).split()) in named else gap for gap in result.get("gaps",[])])
    if not result["ready"] and result.get("next") in REQUIREMENT_HOLDS:
        # What a Requirement review finds wrong is corrected only in Tasks no team has taken up, and it holds only those: a Task
        # past its plan has its criteria registered and approved, so no correction can clear a hold on it. It carries on, and
        # its registered scope is still checked against the written criteria below.
        from .requirement_correction import untouched
        recorded=state.get("tasks",{}).get(str(issue)) or {}
        # A contradiction waits on its product Question, and a Task parked on a Question of its own stays parked
        # (question_hold.held): neither is released here.
        if (recorded.get("stage") and not untouched(state,issue)
                and not any(gap.get("conflict")=="contradiction" for gap in result.get("gaps",[]))):
            result=dict(result,ready=True,next="ready",gaps=[])
        elif result.get("next") in OUT and str(issue) in digests:
            # A review of the corrected text is out. It holds only the Tasks the last settled verdict holds (the Task itself, a
            # criterion it delivers, a Question that governs one) and the Tasks its correction may rewrite: a Task that verdict
            # leaves alone, with the criteria that review read, starts now. A first review, with no verdict before it, holds all.
            from .requirement_correction import unheld
            if unheld(cfg,look(store)[1],parent["requirement"],issue,digests[str(issue)]):
                result=dict(result,ready=True,next="ready",gaps=[])
    if result["ready"]:
        _,state=look(store)
        previous=amendment(state) or transferred(state)
        if previous:
            return previous
        recorded=state.get("tasks",{}).get(str(issue))
        if str(issue) not in digests:
            # The review's coverage does not list this Task (a review is out for a state written since, or it was filed
            # after the last measurement): the process measures the Requirement again, once for each Task in
            # COVERAGE_WINDOW seconds, and the Task is judged by that. Nothing is refused for a measurement the
            # process itself holds: a measurement it cannot make is a named wait (restore-readiness-evidence).
            try:
                digests=dict(digests,**remeasured(binding,parent["requirement"],issue,observe or requirement_context,clock))
            except (OSError,ValueError,KeyError,TypeError,Refused,subprocess.SubprocessError) as error:
                return missing(error)
        if str(issue) not in digests:
            # Still unlisted: the tracker's native parent link, which sizing read, decides. A Task of this Requirement
            # with an approved plan is not refused for the process's own coverage; its registered scope stays checked
            # against its written criteria by the readiness check.
            import sys
            print(f"Task #{issue} is not listed in the fresh coverage of Requirement #{parent['requirement']}; its native parent is "
                  f"that Requirement, so it proceeds on its approved plan (process defect in the coverage measurer)",file=sys.stderr,flush=True)
        elif recorded and hashlib.sha256(canonical(recorded["criteria"])).hexdigest()!=digests[str(issue)]:
            return dict(result,ready=False,next="record-scope-decision",
                        gaps=[dict(issue=issue,reason="current written criteria differ from the registered Task scope")])
    return result


READINESS_READS=3
COVERAGE_WINDOW=300
MEASURED={}


def remeasured(binding,requirement,issue,observe,clock):
    """The criteria digests of the Requirement's Tasks as measured now, at most once in COVERAGE_WINDOW seconds for
    each Task of each Requirement; inside that window the last measurement's answer ({} when it did not list the Task)."""
    key=(binding.get("slug"),requirement,issue)
    now=clock()
    found=MEASURED.get(key)
    if found and now-found[0]<COVERAGE_WINDOW:
        return found[1]
    context=observe(binding,requirement)
    digests={str(r["number"]):hashlib.sha256(canonical(r["criteria"])).hexdigest() for r in context["tasks"]}
    if str(issue) not in digests:
        MEASURED[key]=(now,digests)
    return digests


def measured_readiness(*args,sleep=time.sleep,**kwargs):
    """The Task's readiness result. Evidence the tracker could not give (a listing that changed between its pages) is
    read again here, a few times: that restore is the process's own. A result that is still that hold is marked
    `reread`, so nothing keeps it between passes."""
    for attempt in range(READINESS_READS):
        result=task_review(*args,**kwargs)
        if result["ready"] or result.get("next")!="restore-readiness-evidence":
            return result
        if attempt+1<READINESS_READS:
            sleep(attempt+1)
    return dict(result,reread=True)


def require_task_review(*args,**kwargs):
    # The start gate measures the Task itself: it never takes an answer a selection pass kept for its own candidates.
    from .pass_reads import fresh
    with fresh():
        result=measured_readiness(*args,**kwargs)
    if not result["ready"]:
        detail=", ".join(f"#{gap['issue']} {gap['reason']}"+
                         (" ("+" / ".join(gap["outcomes"])+")" if gap.get("outcomes") else "")
                         for gap in result.get("gaps",[]))
        requirement=result.get("requirement")
        parent=f" under Requirement #{requirement}" if requirement else ""
        held=LaunchHeld(f"Task #{result['issue']}{parent} requires {result['next']}"+(f" ({detail})" if detail else ""))
        held.reread=bool(result.get("reread"))
        raise held
    return result


BRIEF="""Acknowledge with /run/process-grant/process-worker ack. Read packet.json under that grant.
You are the business analyst. Evaluate only this Requirement and its direct Tasks. Compare each written
criterion with its observable expected result, the actual child criteria, the recorded owner decisions,
and the default-branch checkout. Check each Task's recorded budget, actual dependencies and iteration
placement. Use the measured iteration capacity when supplied. Assigned Tasks already occupy their slots.
An explicitly unmeasured activity has no time estimate. A recorded unmeasured budget is valid.
The size result establishes actual parent/Task iteration alignment. Capacity is optional for projects
without a Task cap. A missing optional observation alone is no scope gap. The ten-Task limit applies only to
adding Tasks. A Requirement that already has more than ten direct Tasks is valid as it stands: its Task count
and size.overLimit are never a gap and never a reason to split. Cite the issue and evidence
for a scope or dependency that cannot fit. Never turn a slot count into a duration or invent a time estimate.
Count independently deliverable behaviors. Group assertions that
jointly establish one named postcondition, including the resources it owns, the cases verifying it,
and the observations used to prove it. A separate defect that can be fixed and accepted while
that postcondition still fails is another outcome. A positive and negative test of the same
behavior are one outcome. Name independent outcomes even if the wording omits 'and'. Quote evidence for
already implemented work from the tracked files. Distinguish an unrelated Feature Question from a
decision governing this Requirement. Record vague criteria, missing Tasks and rulings without a
recorded answer in gaps. When a native dependency edge of a Task is unsupported (its written criterion uses nothing the blocker
delivers), report that finding as a gap with kind "unsupported-dependency" and edge {"task": N, "blocker": B}, naming
only an edge the context lists; the process then ends that edge. Inspect the owner's dated comments and the quoted rulings in decisionContext.
When context.checkConflicts is true, compare the Requirement and sibling Task criteria for actual contradictions,
duplicate delivery ownership, and conflicting dependency instructions. Include conflicts: an array of
{kind,reason,citations:[{issue,criterion,quote}]} with verbatim quotes from every affected criterion.
Use contradiction, duplicate-owner or dependency-conflict for kind. Return [] when compatible. Shared verification
gates, complementary work and separate resources do not establish duplicate ownership. Native cycles are checked separately.
When an open Task needs a peer Task's output, verify that input in the registered source. Include the actual
native edge in prerequisites as {consumer,producer,needs,delivers,input,source}, using the two Task numbers,
their verbatim written criteria, the concrete input, and a pinned source citation {path,blob,quote} showing use
of that input. The input must be text that appears character for character inside the quote, such as the identifier itself. An unrelated experiment cannot delay a confirmed fix. Report an unsupported dependency as a
dependency conflict with both criterion citations. Independent work needs no prerequisite evidence.
When context.filing has a milestone and labels and a Task genuinely lacks an owner, supply newTasks with
{title,body,covers:[{criterion,role}]} for each missing atomic Task. Role is implementation or verification for
the numbered Requirement criterion. Use context.filing.taskTemplate in the checkout when supplied. Copy the
native template's required headings, criterion form, validation instructions and lane field exactly as specified. Supply one
observable unchecked criterion and the real parent issue number. Reuse existing Tasks. Omit proposals for
decisions pending an owner answer, uncertain scope, or a Requirement needing a split. Never propose additional scope.
Treat a closure stamp or an unanswered request as insufficient evidence. Do not change the tracker or checkout.
Return an object with digest (context.digest), outcomes (each Requirement and Task as {issue,results:
[independent outcome strings]}), criteria (each Requirement criterion as {criterion,expected,
implementation:[{task,criterion}],verification:[{task,criterion}] (task and criterion are whole numbers; criterion is the
number of the Task's written criterion as listed in packet.numberedTaskCriteria, never its text),existing:{implementation:[],
verification:[]}}), questions (one {issue,criteria:[applicable Requirement criterion numbers],reason,answer:
{comment:owner comment ID,quote:verbatim decision,incorporated:[{criterion,quote}]} or null} per Question), and gaps ([{issue,reason}]).
For each affected Requirement criterion cite its current wording that implements the owner's actual decision.
If the written criterion does not yet incorporate the decision, leave that citation out and name the missing change in gaps.
Each existing evidence entry
names path, blob (git rev-parse HEAD:path), and a short verbatim quote. Cite implementation and verification
separately. Submit the completed assessment with process-worker settle approved /tmp/assessment.json,
including when you identify gaps. The broker evaluates readiness and owns publication.
If packet.splitSources contains a former compound Task, trace its original scope through the current
native Tasks. Include splitCoverage, one {receipt,issue,owners} per original, copying its source receipt.
Each owner is {outcome,task,criteria:[{original,target}],evidence}. Number the original outcomes and
criteria from 1. Target is the written criterion number on the delivery Task. Cite the verification
for the preserved behavior. Assign each original outcome to one distinct atomic Task and cover every
original criterion. An absent owner or lost prerequisite keeps the split incomplete. Report only actual mappings.
A Requirement or Task that already exists keeps its shape: it is never split, merged, moved or replaced, and
requirementSplit is never supplied for it. When one holds more than one independent outcome, list each outcome
under outcomes and, if it is worth saying, add it to notes ([{issue,reason}]). Notes are reported and hold
nothing back. Iteration capacity is the program manager's to settle: report work that does not fit the iteration in
notes, never in gaps. Never write in gaps that an existing Requirement or Task should be split or restructured. Gaps are
for written criteria that are missing, vague or wrong, for Tasks that are missing, and for rulings without a
recorded answer.

The process refuses a report that breaks these rules, and each refusal costs another review, so follow them the first time.
Each newTasks entry has exactly the keys title, body, covers. Its title is one line of at most 256 characters. Its body has a
non-empty "### Outcome" section and exactly one numbered, unchecked criterion written "- [ ] 1. <result>". The words "and" must
not appear in the title, in the Outcome, or in the result after "then": name one independent outcome, or split it into two
proposals. Accepted shape: title "Pricing page states per athlete per month", body "### Outcome\nThe built Pricing page names its
unit.\n\n### Acceptance criteria\n\n- [ ] 1. Given the built Pricing page, when its text is read, then it says \"per athlete per
month\"." Each covers entry is {"criterion":<whole number>,"role":"implementation"|"verification"}, one entry for each unowned
(criterion, role) pair and each pair in one proposal only; never propose a criterion text an existing Task already has. In
criteria, each implementation or verification entry is {"task":<whole number>,"criterion":<whole number>}: criterion is the
number of that direct Task's written criterion as listed in packet.numberedTaskCriteria, never its text, and a pair is named once.
Each conflicts citation is exactly {"issue":<number>,"criterion":<number>,"quote":"<verbatim text of that criterion>"} and a
conflict cites at least two distinct criteria; a duplicate-owner conflict cites two distinct delivery Tasks.
Decide a conflict from the written record before you report it, and word the gap with its resolution so that an agent can apply it
without asking anyone: when a Task's criterion contradicts its Requirement, the Requirement's written criteria win (resolve: correct
the Task's text to match the Requirement's criterion N); when two criteria of the Requirement contradict each other, or a criterion
contradicts an owner's recorded answer, the later recorded owner statement wins (resolve: rewrite criterion N from the answer in
comment ID); when an owner's answer is in no written criterion, say which criterion must carry it (resolve: write it from comment ID).
A dependency or duplicate owner between Tasks is the architect's to settle; name the Task that should own the work or the edge to end.
Only a choice that no recorded statement decides is a product choice for the owner; report it once, as one gap on the Requirement, never as several: a Task that only restates the undecided criterion, and
coverage that waits on the answer, are no gaps of their own."""


REQUIREMENT_HOLDS=("correct-requirement","await-requirement-review","refresh-requirement-review","resolve-requirement-review",
                   "await-requirement-correction","resolve-requirement-correction")
WAITS={"await-requirement-review":"Requirement #%(requirement)d: its review %(review)s is out; its Tasks start when it settles ready",
       "refresh-requirement-review":"Requirement #%(requirement)d: its review is sent again for the text it has now",
       "resolve-requirement-review":("Requirement #%(requirement)d: five reviews of its present text ended without a verdict; "
                                     "nobody is asked, its Tasks start on their own readiness, and any change to it or its "
                                     "Tasks is reviewed anew")}
OUT=("await-requirement-review","refresh-requirement-review")
SPENT="requirement-review/"


def ask_spent(cfg,store,binding,enabled,state,requirement,digest,*,out=None):
    """Log once that five reviews of a Requirement's present text ended without a verdict. Nobody is asked: that is no
    product decision, and any change to the Requirement or its Tasks is reviewed anew."""
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    if row.get("reviewFault")==digest:
        return
    from .requirement_correction import update
    print(f"Requirement review fault: Requirement #{requirement}: five reviews of its present text ended without a verdict "
          "(see the refusals logged above); nobody is asked, and any change to it or its Tasks is reviewed anew",
          file=out or __import__("sys").stderr,flush=True)
    update(cfg,store,binding,enabled,requirement,lambda r:r.update(reviewFault=digest))


def advise(cfg,store,binding,enabled,requirement,result,*,checkout=review_checkout,comment=None,out=None):
    """Tell the program manager once, on the Requirement, what the process measured about the size and placement of
    its existing issues. Nothing is held for it. The lines said, or None when there is nothing new to say."""
    from .requirement_context import ADVISORY_MARK
    from .requirement_review import ADVISED
    lines=sorted({f"#{note['issue']}: {note['reason']}" for note in result.get("notes",[]) if note.get("owner")==ADVISED})
    key=hashlib.sha256(canonical(lines)).hexdigest()
    _,state=look(store)
    if not lines or key in state.get("requirementAdvisories",{}).get(str(requirement),{}).get("said",[]):
        return None
    text=("Program manager: "+"; ".join(lines)+". The process measured this about issues that already exist. It holds "
          "neither this Requirement nor its Tasks for it and it splits, moves and closes none of them: their size and "
          "placement are yours to change.\n\n"+ADVISORY_MARK+key+" -->")
    if comment is None:
        from .planning_filing import edit_issue
        with checkout(binding) as source:
            edit_issue(source,"comment",requirement,text=text)
    else:
        comment(requirement,text)
    for _ in range(8):
        tip,live=owned_state(cfg,store,binding,enabled)
        row=live.setdefault("requirementAdvisories",{}).setdefault(str(requirement),{})
        row.update(said=sorted({*row.get("said",[]),key}),lines=lines)
        try:
            store.append(tip,live)
            break
        except Conflict:
            continue
    print(f"Requirement #{requirement} advisory, told to the program manager, holds nothing: "+"; ".join(lines),
          file=out or __import__("sys").stderr,flush=True)
    return lines


def assess(cfg,store,binding,number,enabled,capacity,*,observe=requirement_context,checkout=review_checkout,send=None,
           behalf=None,comment=None,fill=None):
    if send is None:
        from .reviewer_launch import send_reviewer
        send=send_reviewer
    _,state=owned_state(cfg,store,binding,enabled)
    owner,epoch=state["owner"],state["epoch"]
    from .requirement_context import recent_context
    context=recent_context(binding,number) if observe is requirement_context else observe(binding,number)
    if fill is None and observe is requirement_context:
        from .requirement_correction import record_budgets as fill
    if fill is not None:
        try:
            filled=fill(cfg,store,binding,enabled,context)
        except (Refused,Conflict,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
            import sys
            print(f"Requirement #{number} budgets not recorded: {fault(error)} {str(error)[:200]}",file=sys.stderr,flush=True)
            filled=[]
        if filled:
            # The process recorded the budgets itself: the Requirement is reviewed as it reads now, never as budgetless.
            context=observe(binding,number)
    if observe is requirement_context:
        # A blocker a Task's description states and the tracker lacks is the process's to record, never a turn of the analyst.
        from .blockers import record_stated_blockers
        try:
            wrote=record_stated_blockers(binding,context)
        except (Refused,Conflict,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
            import sys
            print(f"Requirement #{number} stated dependencies not recorded: {fault(error)} {str(error)[:200]}",file=sys.stderr,flush=True)
            wrote=[]
        if wrote:
            context=observe(binding,number)
    if state.get("requirementSplits"):
        from .sibling_hierarchy import sizing_gaps
        gaps=sizing_gaps(state,binding,number,context,observe)
        if gaps:
            return dict(requirement=number,digest=context["digest"],ready=False,next="resize-sibling-requirement",gaps=gaps)
    archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
    stage="requirement-review"
    history=state["stages"].get(f"{number}/{stage}",[])
    last=state["actions"][history[-1]] if history else None
    reviewed=unverified=None
    present=context
    if last and last.get("evidence") and last.get("contextDigest")!=context["digest"]:
        # What the process itself wrote since (its marked comments) and what follows from delivering a Task are no
        # new writing: the Requirement stands as its last review found it, under that review's digest.
        from .requirement_context import same_writing
        try:
            before=json.loads(read_plan(archive,last["evidence"]))["context"]
        except (OSError,ValueError,KeyError,Refused):
            before=None
        if before and same_writing(before,context):
            present,context,reviewed=context,dict(context,digest=last["contextDigest"]),before
    def pending(action,reason):
        # The Tasks' criteria as they read now go with the wait: a Task the last verdict leaves unheld need not wait for this one.
        return dict(requirement=number,ready=False,next=reason,receipt=action["id"],digest=context["digest"],
                    waits=WAITS[reason]%dict(requirement=number,review=action["id"][:12]),
                    taskCriteria={str(r["number"]):hashlib.sha256(canonical(r["criteria"])).hexdigest() for r in context["tasks"]})
    def spent(action):
        # Five reviews of this text ended without a verdict: nothing is left that the review can say. It is logged once
        # and it holds no Task: each Task starts on its own readiness, and a change to the Requirement or its Tasks
        # is reviewed anew.
        try:
            ask_spent(cfg,store,binding,enabled,state,number,context["digest"])
        except (Refused,Conflict,OSError,KeyError,TypeError,ValueError) as error:
            import sys
            print(f"Requirement #{number} review fault pending: {fault(error)} {str(error)[:200]}",file=sys.stderr,flush=True)
        digests={str(r["number"]):hashlib.sha256(canonical(r["criteria"])).hexdigest() for r in context["tasks"]}
        return dict(requirement=number,ready=True,next="ready",gaps=[],receipt=action["id"],digest=context["digest"],
                    taskCriteria=digests,reviewFault=True)
    def dispatch(source,packet,row):
        spec=cfg["targets"][stage]
        from .coverage_wait import check
        check()     # a Requirement review step that was abandoned and started again launches nothing
        from .issue_text import PLANNING_NOTE
        refused=(" The previous review was refused: "+last["lastRefusal"]+" Correct exactly that.") if last and last.get("lastRefusal") else ""
        command=launch_argv(spec["harness"],spec["role"],BRIEF+refused+PLANNING_NOTE,spec.get("model"))
        return send(cfg,store,enabled,source,packet["head"],spec,command,{"packet.json":canonical(packet)},row,writable=False)
    if last and last["status"]!="settled":
        if last["status"]=="reserved" and last.get("transport")=="not-sent" and last["epoch"]==epoch:
            if last["contextDigest"]!=context["digest"]:
                tip,live=owned_state(cfg,store,binding,enabled)
                saved=live["actions"][last["id"]]
                if live["owner"]==owner and live["epoch"]==epoch and saved["status"]=="reserved" and saved.get("transport")=="not-sent":
                    saved.update(status="settled",disposition="superseded-before-delivery")
                    store.append(tip,live)
                    return pending(saved,"refresh-requirement-review")
                return pending(saved,"await-requirement-review")
            packet=json.loads(read_plan(archive,last["evidence"]))
            with checkout(binding) as source:
                send_reserved(store,last["id"],epoch,lambda row:dispatch(source,packet,row))
        return pending(last,"await-requirement-review")
    changed_source=False
    owed_afresh=(state.get("requirementCorrections",{}).get(str(number)) or {}).get("reviewAfresh")
    if last and last["contextDigest"]==context["digest"] and last.get("assessment") and owed_afresh!=last["id"]:
        report=json.loads(read_plan(archive,last["assessment"]))
        packet=json.loads(read_plan(archive,last["evidence"]))
        sources=current_sources(packet.get("splitSources",[]),context,binding)
        existing=any(row["existing"][kind] for row in report["criteria"] for kind in ("implementation","verification"))
        if existing or report.get("prerequisites"):
            with checkout(binding) as source:
                head=git(source["root"],"rev-parse","HEAD")
                try:
                    result=evaluate(context,report,lambda ref:verify_source(source["root"],head,ref),split_sources=sources,
                                    reviewed=reviewed)
                except SourceChanged:
                    changed_source=True
                except Refused as error:
                    unverified=error
        else:
            try:
                result=evaluate(context,report,lambda ref:None,split_sources=sources,reviewed=reviewed)
            except Refused as error:
                unverified=error
        if unverified:
            # A stored review that no longer verifies is nobody's to restore: the present state is reviewed afresh,
            # within the five turns of that state.
            context=present
        elif not changed_source:
            from .planning_questions import record_routes
            record_routes(cfg,store,binding,enabled,number,last["id"],result.get("questionRoutes",[]))
            if result.get("splitDeliveries"):
                record_transfers(cfg,store,binding,enabled,number,last,result["splitDeliveries"])
            digests={str(r["number"]):hashlib.sha256(canonical(r["criteria"])).hexdigest() for r in context["tasks"]}
            try:
                advise(cfg,store,binding,enabled,number,result,checkout=checkout,comment=comment)
            except (Refused,Conflict,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
                import sys
                print(f"Requirement #{number} sizing note pending: {fault(error)} {str(error)[:200]}",file=sys.stderr,flush=True)
            return dict(result,receipt=last["id"],taskCriteria=digests,next="ready" if result["ready"] else "correct-requirement")
    failed_send=last and last.get("disposition")=="not-delivered"
    # Five turns bound the review of one written state. A state written since the last review is reviewed: a Task
    # filed under the Requirement, a corrected criterion and a delivered Task each write one, and none of them is a
    # failed attempt. A review of the present state that ended without a verdict is sent again within those five.
    # Only turns a worker delivered count toward the five: a turn that ended with no receipt at all (undelivered) is sent again
    # after a growing wait, holds every Task meanwhile and is a named fault from the third in a row.
    from .prior_work import clock
    from .undelivered import delivered,due,lost,run
    tried=delivered(state,history,context["digest"])
    if last and len(tried)>=5:
        return spent(last)
    again=bool(last and lost(last)) or any(lost(state["actions"][key]) and state["actions"][key].get("contextDigest")==context["digest"] for key in history)
    if last and lost(last):
        found=run(state,history)
        if clock()<due(found):
            return pending(last,"await-requirement-review")
    # A Requirement's review is the analyst's work beside the teams (director.BESIDE_TEAMS): it takes no team seat, and
    # so it never takes the slot kept for the Task a held Task waits on.
    with checkout(binding) as source:
        head=git(source["root"],"rev-parse","HEAD")
        packet=dict(context=context,head=head,numberedTaskCriteria=numbered_criteria(context))
        sources=current_sources(task_sources(state,history,archive),context,binding)
        if sources:
            packet["splitSources"]=sources
        evidence=save_bytes(archive,canonical(packet))
        cause="requirement/"+context["digest"]+("/after/"+last["id"] if last else "")
        def admit(live,*args):
            if not enabled() or live["owner"]!=owner or live["epoch"]!=epoch or live.get("retirement"):
                raise Refused("Requirement assessment lost its owning Director")
            current=live["stages"].get(f"{number}/{stage}",[])
            if current!=history and (not current or live["actions"][current[-1]]["cause"]!=cause):
                raise Refused("Requirement assessment changed before dispatch")
            row=reserve(live,*args,verified_delivery_head=True,reassessment=again)
            row.update(evidence=evidence,contextDigest=context["digest"],inputHead=head)
            return row
        try:
            row=deliver(store,number,stage,cause,epoch,
                        lambda row:dispatch(source,packet,row),
                        admit=admit)
        except BudgetExhausted:
            if last:
                return spent(last)
            raise
    if unverified:
        import sys
        print(f"Requirement #{number}: its review {last['id'][:12]} no longer verifies against the Requirement as it "
              f"stands ({' '.join(str(unverified).split())[:300]}); a fresh review of its present state is sent, "
              f"{row['id'][:12]}",file=sys.stderr,flush=True)
    return pending(row,"await-requirement-review")



def record_transfers(cfg,store,binding,enabled,parent,review,transfers):
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        if state["stages"][f"{parent}/requirement-review"][-1]!=review["id"]:
            raise Refused("split assessment changed before delivery transfer")
        changed=False
        assignments=state.setdefault("aggregateDeliveries",{})
        for issue,targets in transfers.items():
            prior=assignments.get(str(issue))
            if prior:
                if prior["targets"]!=targets:
                    raise Refused(f"Task #{issue} already transferred delivery to different Tasks")
                continue
            if state.get("tasks",{}).get(str(issue),{}).get("active"):
                raise Refused(f"Task #{issue} still has an active assignment before the split")
            if any(target in transfers or str(target) in assignments for target in targets):
                raise Refused(f"Task #{issue} needs independently dispatchable delivery owners")
            assignments[str(issue)]=dict(targets=targets,requirement=parent,assessment=review["id"])
            changed=True
        if not changed:
            return
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("split coverage changed during delivery transfer")
