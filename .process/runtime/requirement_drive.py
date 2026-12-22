"""Carry every Requirement correction to its end whether or not selection has a free seat.

A correction (`requirementCorrections`) is advanced and its corrected text reviewed again only through `task_review`
of one of the Requirement's Tasks, and that runs only when selection offers a Task. Selection is not run while the
three team seats are taken, so a correction left at `written`, `dispatched`, `failed`, `stale` or `question` waited for a
seat that did not come, while the Tasks that depend on it waited on the correction. This pass reviews the Requirement's
anchor Task on its own, on a bound, every fifteen seconds the backlog service runs. Every state has its step here:
`dispatched` (the analyst's turn is read), `written` (the corrected text is reviewed), `failed` and `stale` (a new turn),
`question` (the owner's answer is read), and no row at all (a settled review that asks a correction nobody has started);
`closed` is the end of a correction whose gaps are filed for the architect or asked as Questions."""
import subprocess
import sys
import time

from .admission import LaunchHeld
from .broker import CapacityFull
from .dispatch import Refused
from .journal import Conflict

DRIVEN=("written","dispatched","failed","stale","question")
EVERY=120
# A review or correction turn no worker delivered is sent again when its own wait (undelivered.wait) is up: its Requirement is
# looked at on every bound of the backlog service's loop (fifteen seconds, DebtService.poll), so no wait here adds to it.
UNDELIVERED=15
FAILURES=(Conflict,Refused,OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError)


def driven(state):
    """The Requirements whose correction is under way and the Task each is carried by, ordered by Requirement number."""
    return [(int(requirement),row["anchor"]) for requirement,row in sorted((state.get("requirementCorrections") or {}).items(),
            key=lambda item:int(item[0])) if isinstance(row,dict) and row.get("status") in DRIVEN and isinstance(row.get("anchor"),int)]


def unrowed(cfg,state,memory):
    """The Requirements whose last settled review asks a correction (`correct-requirement`) and holds a Task no team has
    taken up, though no correction row carries them: nothing else moves such a Requirement unless selection happens to offer
    one of its Tasks. Each review receipt is read once (memory), and the Task to carry it is the first one unstarted."""
    from .requirement_correction import STAGE,standing,unheld,unstarted_tasks
    import hashlib
    from .authority import canonical
    rows=[]
    carried=state.get("requirementCorrections") or {}
    actions=state.get("actions") or {}
    for key,history in sorted((state.get("stages") or {}).items()):
        number,_,stage=key.partition("/")
        if stage!=STAGE or not number.isdigit() or not history:
            continue
        # Task, Feature and description turns share this stage name, and a correction turn is keyed under its anchor Task, never
        # the Requirement: only a key with a Requirement's own review (no planning subject) is a Requirement's.
        if not any(not (actions.get(r) or {}).get("planningSubject") for r in history):
            continue
        row=carried.get(number)
        if isinstance(row,dict) and row.get("status") in (*DRIVEN,"closed"):
            continue
        if memory.get(("unrowed",number))==history[-1]:
            continue
        try:
            found=standing(cfg,state,int(number))
            if not found or found[1].get("ready") or found[1].get("next")!="correct-requirement":
                memory[("unrowed",number)]=history[-1]
                continue
            context,_=found
            held=[n for n in unstarted_tasks(state,context)
                  if not unheld(cfg,state,int(number),n,hashlib.sha256(canonical(next(r["criteria"] for r in context["tasks"] if r["number"]==n))).hexdigest())]
        except (*FAILURES,StopIteration) as error:
            said=' '.join(str(error).split())[:200]
            if not isinstance(error,OSError):
                memory[("unrowed",number)]=history[-1]   # an unreadable packet is named once and not read again until its turn changes
            from .seat_yield import fault
            line=f"Requirement #{number} review not read for its correction ({fault(error)}: {said}); the others are read"
            if memory.get(("unrowed","skipped",number))!=line:
                memory[("unrowed","skipped",number)]=line
                print(line,file=sys.stderr,flush=True)
            continue
        if held:
            rows.append((int(number),held[0]))
        else:
            memory[("unrowed",number)]=history[-1]
    return rows


def anchor_of(cfg,state,requirement):
    """An open Task of the Requirement as its last review read it, for a Requirement with no correction row to carry it:
    one no team has taken up first, as the correction itself would choose."""
    options=anchors_of(cfg,state,requirement)
    return options[0] if options else None


def anchors_of(cfg,state,requirement):
    """The open Tasks of the Requirement as its last review read them, those no team has taken up first."""
    import json
    from pathlib import Path
    from .plans import read_plan
    from .requirement_correction import unstarted_tasks
    key=next(iter(reversed(state.get("stages",{}).get(f"{requirement}/requirement-review",[]))),None)
    action=(state.get("actions") or {}).get(key) or {}
    if not action.get("evidence"):
        return None
    context=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".requirement-evidence"),action["evidence"]))["context"]
    first=unstarted_tasks(state,context)
    return [*first,*sorted(row["number"] for row in context["tasks"] if row["state"]=="open" and row["number"] not in first)]


def live_anchor(cfg,state,binding,requirement,read=None):
    """The Task to carry a Requirement's owed turn, or None when the Requirement is closed or none of its Tasks is open now: the
    review's own reading is a record of what was open then. A tracker that cannot be read leaves the review's own choice."""
    options=anchors_of(cfg,state,requirement)
    if not options:
        return None
    if read is None:
        from .tracker import query as read
    try:
        if read(["api",f"repos/{binding['slug']}/issues/{requirement}"]).get("state")=="closed":
            return None
        for number in options:
            if read(["api",f"repos/{binding['slug']}/issues/{number}"]).get("state")!="closed":
                return number
        return None
    except (*FAILURES,AttributeError):
        return options[0]


def drop(cfg,store,binding,enabled,key,turn):
    """End the standing of a turn nobody will take again: its Requirement is closed or holds no open Task. The turn stays on the
    journal, marked, and is no longer undelivered, so nothing drives it and its wait fault clears. Only the turn that was read is
    marked: a turn launched since is not it, and nothing is marked."""
    from .task_links import owned_state
    for _ in range(4):
        tip,live=owned_state(cfg,store,binding,enabled)
        history=live["stages"].get(key,[])
        row=live["actions"].get(history[-1]) if history and history[-1]==turn else None
        if not row or row.get("moot"):
            return
        row["moot"]="its Requirement is closed or holds no open Task"
        try:
            store.append(tip,live)
            return
        except Conflict:
            continue


def faulted(cfg,state,clock):
    """The Requirements whose owner's ruling stayed unamended past its bound, with a Task to carry the correction: a
    ruling fault is said until the criterion is amended, so the correction is started or restarted for it."""
    from .rulings import overdue
    rows=[]
    for requirement in overdue(cfg,state,clock()):
        try:
            anchor=anchor_of(cfg,state,requirement)
        except (OSError,ValueError,KeyError,TypeError):
            anchor=None
        if anchor:
            rows.append((int(requirement),anchor))
    return rows


STALL=3600


def stalled(cfg,state,now):
    """One line for each Requirement whose review or correction has been out longer than STALL with Tasks still waiting on
    it: the Requirement, the gap, the Tasks held and the step the process has taken. A Task the last verdict leaves alone
    is not waiting (requirement_correction.unheld). Returns [(identity of the saying, line)]."""
    import hashlib
    from .authority import canonical
    from .requirement_correction import DAY,ROUNDS,STAGE,standing,unheld,unstarted_tasks
    lines=[]
    for number,row in sorted((state.get("requirementCorrections") or {}).items(),key=lambda item:int(item[0])):
        history=state.get("stages",{}).get(f"{number}/{STAGE}",[])
        last=(state.get("actions") or {}).get(history[-1]) if history else None
        review_out=bool(last and last.get("status")!="settled")
        if not isinstance(row,dict) or not (row.get("status") in DRIVEN or review_out):
            continue
        from .undelivered import counted
        turns=[at for at in row.get("dispatches",[]) if now-at<DAY]
        delivered=counted(row,now,DAY)
        since=min([*turns,row.get("at") or now,*([last.get("reservedAt") or now] if review_out else [])])
        found=standing(cfg,state,number)
        if now-since<STALL or not found:
            continue
        context,verdict=found
        held=[n for n in unstarted_tasks(state,context)
              if not unheld(cfg,state,number,n,hashlib.sha256(canonical(next(r["criteria"] for r in context["tasks"] if r["number"]==n))).hexdigest())]
        if not held:
            continue
        gap=" ".join(str(row.get("items") or next((g["reason"] for g in verdict.get("gaps",[])),"its review")).split())[:200]
        step=(f"correction stopped after {len(delivered)} turns in a day; its gaps are filed for the architect and hold no Task"
              if len(delivered)>=ROUNDS else
              "waiting for the owner's answer to the Question the correction raised" if row.get("status")=="question" else
              f"correction under way, turn {len(delivered)} of {ROUNDS}"
              +(f"; {len(turns)-len(delivered)} turn(s) ended with no worker delivering and are sent again after a wait"
                if len(turns)>len(delivered) else "")+"; a Task no open gap names starts without it")
        from .requirement_correction import next_steps
        holders=next_steps(verdict,state)
        lines.append(((number,len(turns),tuple(held)),
                      f"Requirement fault: Requirement #{number} has had its review or correction out for {int((now-since)//60)} min with "
                      f"{len(held)} Task(s) waiting ({', '.join(f'#{n}' for n in held)}): {gap}. Step: {step}"
                      +(f". Next step: {holders}" if holders else "")))
    return lines


def carry(cfg,store,binding,requirement,anchor,enabled,capacity,*,assess=None,advance=None,release=None,file=None,update=None,out=None):
    """Move the Requirement's own correction one step, with no regard for the readiness of the Task that carries it. A
    review of the anchor Task answers first for that Task (a Task blocked by an undelivered Task is never reviewed past its
    readiness, so its Requirement's `written` correction was never reviewed again); the Requirement's text is reviewed and
    the verdict worked here, as task_review does for a Task that is ready. When nothing in the verdict is the analyst's to
    write, the verdict is still worked: its conflicts no description settles are released and filed once for the architect,
    its product contradictions are filed as Questions, and the correction ends, so no Task waits on a step nobody owns."""
    out=out or sys.stderr
    if assess is None:
        from .analyst import assess
    if advance is None:
        from .requirement_correction import advance
    if release is None:
        from .correction_release import release
    if file is None:
        from .requirement_correction import file_conflicts as file
    advance(cfg,store,binding,requirement,enabled)
    verdict=dict(assess(cfg,store,binding,requirement,enabled,capacity,behalf=anchor),issue=anchor)
    if verdict.get("ready") or verdict.get("next")!="correct-requirement":
        return verdict
    if advance(cfg,store,binding,requirement,enabled,verdict) is not None:
        return verdict
    from .requirement_correction import architect_gaps,conflicts
    if update is None:
        from .requirement_correction import update
    owed_architect=architect_gaps(store.read()[1] or {},verdict)
    from .requirement_correction import typed_edge
    edges=[gap for gap in owed_architect if typed_edge(gap)]
    owed_architect=[gap for gap in owed_architect if gap not in edges]
    if edges:
        from .analyst import _file_edges
        _file_edges(cfg,store,binding,enabled,requirement,edges)
    from .requirement_correction import text_gaps
    texts=text_gaps(store.read()[1] or {},verdict)
    if texts:
        from .analyst import _file_texts
        _file_texts(cfg,store,binding,enabled,requirement,texts)
    if owed_architect:
        release(cfg,store,binding,enabled,requirement,anchor,[],owed_architect,"a conflict between Tasks it could not support")
    owed=conflicts(verdict)
    if owed:
        file(cfg,store,binding,enabled,requirement,anchor,dict(verdict,gaps=owed))
    _,state=store.read()
    if ((state or {}).get("requirementCorrections",{}).get(str(requirement)) or {}).get("status") in DRIVEN:
        update(cfg,store,binding,enabled,requirement,lambda r:r.update(status="closed"))
        print(f"Requirement #{requirement} correction ended: nothing in its review is the business analyst's to write; "
              f"{len(owed_architect)} conflict(s) between Tasks are released and filed for the architect and "
              f"{len(owed)} product contradiction(s) are Questions for the owner",file=out,flush=True)
    return verdict


def drive(cfg,store,binding,enabled,capacity,*,memory,review=None,clock=time.time,out=None,step=None):
    """Advance each Requirement correction once per EVERY seconds. A failure of one never stops the others. Returns the
    Requirement numbers driven."""
    out=out or sys.stderr
    if not binding["project"].get("tracker",{}).get("requirementCoverage"):
        return []
    if review is None:
        from .analyst import task_review as review
    _,state=store.read()
    done=[]
    rows=driven(state or {})
    try:
        rows+=[row for row in unrowed(cfg,state or {},memory) if row[0] not in {n for n,_ in rows}]
    except (*FAILURES,StopIteration) as error:
        said=' '.join(str(error).split())[:200]
        if memory.get(("unrowed","error"))!=said:
            memory[("unrowed","error")]=said
            print(f"Requirements with a correction nobody started not read: {said}",file=out,flush=True)
    owed={}
    try:
        from .undelivered import pending,standing
        owed=pending(state or {})
        keys=dict(standing(state or {}))
        for number in sorted(set(owed)-{n for n,_ in rows}):
            try:
                # One reading for each attempt: the Requirement's evidence and its Tasks are read when its latest turn changes.
                last=(state or {})["stages"][keys[str(number)]][-1]
                if memory.get(("anchor",number,"at"))!=last:
                    memory[("anchor",number)]=live_anchor(cfg,state or {},binding,number)
                    memory[("anchor",number,"at")]=last
                anchor=memory[("anchor",number)]
                if anchor is None:
                    drop(cfg,store,binding,enabled,keys[str(number)],last)
                    owed.pop(number,None)
                    continue
            except (*FAILURES,StopIteration) as error:
                said=' '.join(str(error).split())[:200]
                if memory.get(("undelivered",number))!=said:
                    memory[("undelivered",number)]=said
                    print(f"Requirement #{number} turn no worker delivered not carried: {said}",file=out,flush=True)
                continue
            if anchor:
                rows.append((number,anchor))
    except (OSError,ValueError,KeyError,TypeError) as error:
        print(f"Requirement turns no worker delivered not read: {' '.join(str(error).split())[:200]}",file=out,flush=True)
    try:
        rows+=[row for row in faulted(cfg,state or {},clock) if row[0] not in {n for n,_ in rows}]
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        print(f"Ruling faults not read for their corrections: {' '.join(str(error).split())[:200]}",file=out,flush=True)
    try:
        for said,line in stalled(cfg,state or {},clock()):
            # A step that has not moved for its bound is driven again by the Requirement itself, not by a Task's readiness.
            if said[0] not in {str(n) for n,_ in rows}:
                found=((state or {}).get("requirementCorrections",{}).get(said[0]) or {}).get("anchor")
                found=found if isinstance(found,int) else anchor_of(cfg,state or {},int(said[0]))
                if found:
                    rows.append((int(said[0]),found))
            if memory.get(("stall",said[0]))!=said:
                memory[("stall",said[0])]=said
                print(line,file=out,flush=True)
    except (*FAILURES,StopIteration) as error:
        said=' '.join(str(error).split())[:200]
        if memory.get(("stall","error"))!=said:
            memory[("stall","error")]=said
            print(f"Requirement stalls not read: {said}",file=out,flush=True)
    for requirement,anchor in rows:
        # A Requirement owed a fresh turn is looked at when its wait is up, and at the latest every minute (its text may have
        # changed meanwhile and is then sent at once); every other one by its bound.
        gate=("owed",requirement) if requirement in owed else requirement
        if clock()<memory.get(gate,0):
            continue
        memory[gate]=clock()+(min(max(owed[requirement]-clock(),UNDELIVERED),60) if requirement in owed else EVERY)
        try:
            result=review(cfg,store,binding,anchor,enabled,capacity)
            if isinstance(result,dict):
                # task_review answers for the anchor Task, and its answer always names the Requirement (requirement_review.evaluate
                # sets it), so the Requirement is carried here whatever the Task's own answer: a standing verdict that asks a
                # correction the analyst can write nothing for ends here, its conflicts filed and its correction closed. A verdict
                # that is ready, awaiting a review or carried by the analyst's turn is left alone by carry itself.
                (step or carry)(cfg,store,binding,requirement,anchor,enabled,capacity)
            done.append(requirement)
        except (LaunchHeld,CapacityFull):
            continue  # a seat or an admission hold: the next bound tries again
        except FAILURES as error:
            print(f"Requirement #{requirement} correction not advanced by the process: {' '.join(str(error).split())[:300]}; "
                  f"it is tried again in {EVERY} seconds",file=out,flush=True)
    return done
