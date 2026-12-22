"""The assessed fields of a Task PR's pr-metadata block, written by the process from the risk matrix and the
recorded review verdicts.

risk.level comes from the matrix (the script's floor) and is never unknown. The conformance reviewer confirms or
raises it and gives the rationale; the QA analyst gives the confidence level, capped at the script's ceiling. The
process writes both into the block through the registered writer and names the roles that approved."""
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .dispatch import Refused
from .plans import read_plan
from .seat_yield import fault
from .launch_argv import argv_for


LEVELS=("R0","R1","R2","R3")
CONFIDENCE=("C0","C1","C2","C3","C4")
RISK_FILE="risk-evidence.json"
CONFIDENCE_FILE="confidence-request.json"
PREDATES_RISK="matrix floor; reviewer verdict predates the risk field"
OUTSIDE_RISK="matrix floor; the reviewer's rationale named files this pull request does not change"
OUTSIDE_NOTE="the recorded risk rationale names "
# What a rationale can name that is checked against the pull request's changed files.
SOURCE=("sql|tsx?|jsx?|mjs|cjs|py|json|ya?ml|tf|hcl|sh|md|gradle|pbxproj|toml|go|rs|rb|java|kt|swift|css|scss|html|"
        "xml|plist|lock|cs|c|h|cpp|php")
NAMED_PATH=re.compile(r"(?<![\w@./-])(?:[\w@.-]+/)+[\w@.-]+|(?<![\w@./-])[\w@-]+(?:\.[\w-]+)*\.(?:"+SOURCE+r")(?![\w/])")
NAMED_MIGRATION=re.compile(r"\bmigrations?\s+#?([0-9]{2,})\b",re.IGNORECASE)
RUNTIMES=frozenset(("node.js","next.js","react.js","vue.js","express.js","nuxt.js","d3.js","three.js"))
FILES_LISTED=400
HARNESS={"claude":("claude-code","Claude Code"),"codex":("codex","Codex"),"copilot":("copilot-cli","GitHub Copilot CLI")}
DEFAULT_MODEL={"codex":"gpt-6.2-astra"}
SWEEP_SECONDS=1800
UNREAD_SECONDS=300
RISK_LEVELS=("R0: localized UI, copy, styling, docs or test-only; no auth, data-handling or external-contract change. "
             "R1: business logic in non-sensitive areas, additive API changes, non-security dependency additions, "
             "limited-scope configuration. R2: authentication or authorization, personal data, schema or data "
             "migrations, infrastructure as code, CI/CD workflows, major dependency upgrades, breaking API changes, "
             "concurrency. R3: cryptography, secrets handling, security controls, regulated data, irreversible "
             "migrations, release signing or supply chain.")
CONFIDENCE_LEVELS=("C0: not verified, or a required check failed. C1: builds and static checks pass; no test "
                   "exercises the change. C2: the existing suite passes; no test targets the changed behavior. C3: new "
                   "or updated tests targeting the changed behavior pass, plus static checks. C4: C3, plus the full "
                   "suite including integration and e2e, plus every acceptance criterion verified with its evidence.")


def identity(target):
    """The agents[] entry the validator accepts as an assessor for one role's harness and model."""
    slug,name=HARNESS.get(target["harness"],(target["harness"],target["harness"]))
    model=target.get("model") or DEFAULT_MODEL.get(target["harness"],"default")
    ident=re.sub(r"[^a-z0-9.]+","-",(target["role"]+"-"+slug+"-"+model).lower()).strip("-")
    return dict(id=ident,role=target["role"],harness=name,model=model)


def ungrounded(rationale,files):
    """The paths and migration numbers a risk rationale names that are not among the pull request's changed
    files. A rationale about a file the change does not touch was written about some other diff."""
    files=[path for path in files if isinstance(path,str)]
    named=[]
    for match in NAMED_PATH.finditer(rationale or ""):
        token=match.group(0).strip(".,;:()'\"`")
        parts=token.split("/")
        if token.lower() in RUNTIMES or (len(parts)==2 and "." not in parts[-1]) or token.replace("/","").replace(".","").isdigit():
            continue  # "and/or", "R2/R3", a version: not a path
        inside=any(path==token or path.endswith("/"+token) or path.startswith(token.rstrip("/")+"/")
                   or ("/"+token.strip("/")+"/") in "/"+path for path in files)
        if not inside and token not in named:
            named.append(token)
    for match in NAMED_MIGRATION.finditer(rationale or ""):
        number=match.group(1)
        inside=any(number in path.rsplit("/",1)[-1] and ("migrat" in path.lower() or path.rsplit("/",1)[-1].startswith(number))
                   for path in files)
        if not inside and "migration "+number not in named:
            named.append("migration "+number)
    return named


NEGATION=re.compile(r"\b(?:no|not|none|without|neither|nor|never|n't)\b",re.IGNORECASE)
KNOWN={}


def risk_areas(cfg):
    """{area: [path globs]}: the areas the project's prMetadata riskPaths (with the shared policy's) configure, and the paths
    that belong to each. This is the only definition of which paths ground a risk area; {} when the project's
    configuration cannot be read, so that nothing is flagged on a guess."""
    try:
        root=Path(cfg["worktree"]).resolve()
        found=next(base/".process/project.json" for base in (root,*root.parents) if (base/".process/project.json").is_file())
        raw=found.read_bytes()
        key=hashlib.sha256(raw).hexdigest()
        if key not in KNOWN:
            tools=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))
            rules=tools["expand_metadata"](tools["effective_project"](json.loads(raw)).get("prMetadata",{}))["riskRules"]
            areas={}
            for rule in rules:
                for domain in rule["domains"]:
                    areas.setdefault(domain,[]).extend(rule["paths"])
            KNOWN[key]=(areas,tools["any_match"])
        return KNOWN[key]
    except (OSError,ValueError,KeyError,TypeError,AttributeError,StopIteration,SystemExit,RuntimeError):
        return {},None


def ungrounded_areas(rationale,files,areas):
    """The risk areas a rationale names that the project configures paths for and no changed file belongs to. A clause that
    denies the area ('no auth change') claims nothing. An area with no configured paths is never named, and neither is a
    claim made in other words than the area's name. `areas` is risk_areas(cfg). Empty when the change's files are not known."""
    table,match=areas
    files=[path for path in files if isinstance(path,str)]
    clauses=[part for part in re.split(r"[.;\n]",rationale or "") if part.strip() and not NEGATION.search(part)]
    named=[]
    for area,paths in sorted(table.items()):
        claim=r"(?<![\w-])"+r"[-\s/]?".join(re.escape(word) for word in area.split("-"))+r"(?![\w-])"
        if files and any(re.search(claim,part,re.IGNORECASE) for part in clauses) and not any(match(path,paths) for path in files):
            named.append(f"the {area} area")
    return named


def own_base(git,base,head,run,known=()):
    """The commit a Task's own changes are measured from: the newest default-branch commit already merged into
    its head, else `base`. `known` names default-branch commits and refs (the base the process last merged in, the
    branch itself where the repository carries it). Commits merged in from the default branch are not the Task's."""
    best=base
    for name in known:
        found=run([*git,"merge-base",str(name),head],capture_output=True,text=True,timeout=60) if name else None
        commit=found.stdout.strip() if found is not None and found.returncode==0 else ""
        if commit and commit!=best and run([*git,"merge-base","--is-ancestor",best,commit],capture_output=True,
                                           timeout=60).returncode==0:
            best=commit
    return best


def matrix_floor(checkout,base,head,*,run=subprocess.run,known=()):
    """{"floor","domains","rules","files"} of the paths a Task's own commits change, from the risk matrix the
    project registers at `base`; None when it cannot be measured (the verdict is then not asked for, and the
    matrix decides at publication). The paths are the pull request's own: what `head` changes since the newest
    default-branch commit merged into it (`known`), which is what its three-dot diff against the base branch shows."""
    from .coaching_changes import metadata_rules
    git=["git","-c","core.hooksPath=/dev/null","-C",str(checkout)]
    try:
        changed=run([*git,"diff","--name-only","--no-renames",own_base(git,base,head,run,known),head,"--"],
                    capture_output=True,text=True,timeout=60)
        project=run([*git,"show",base+":.process/project.json"],capture_output=True,text=True,timeout=60)
        if changed.returncode or project.returncode:
            return None
        paths=[line for line in changed.stdout.splitlines() if line]
        rules=metadata_rules()
        settings=rules["settings_of"](rules["effective_project"](json.loads(project.stdout)))
        floor,domains,matched=rules["risk_floor"](paths,settings)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError,SystemExit):
        return None
    return dict(floor=floor,domains=domains,rules=[dict(minLevel=row["minLevel"],domains=row["domains"],
                                                         files=row["files"][:20]) for row in matched],
                files=paths if len(paths)<=FILES_LISTED else None)


def risk_example(evidence):
    return dict(risk=dict(level=evidence["floor"],rationale="<one sentence: why this level and not the next one up>"))


def risk_brief(evidence):
    """What the conformance reviewer is told about the risk verdict its approval carries."""
    sources="; ".join("%s from %s (%s)"%(row["minLevel"],", ".join(row["files"][:5]),", ".join(row["domains"]))
                      for row in evidence["rules"]) or "no risk rule matches a changed path"
    allowed=", ".join(LEVELS[LEVELS.index(evidence["floor"]):])
    files=evidence.get("files")
    own=("" if files is None else " This pull request's own changes are %d file%s: %s. Commits merged in from the "
         "default branch are not its changes, even where your checkout's history shows them: rate only these files, "
         "and name no other file or migration in the rationale."
         %(len(files),"" if len(files)==1 else "s",", ".join(files[:40])+(" and more" if len(files)>40 else "")))
    return ("\nYour approval also records this change's risk for its pull request. The risk matrix gives the floor "
            +evidence["floor"]+": "+sources+". "+RISK_LEVELS+" Confirm the floor, or raise it when the change is "
            "riskier than its paths show; a level below the floor is refused. Approve with settle approved "
            "<risk.json>, a JSON file of exactly this shape: "+json.dumps(risk_example(evidence),separators=(",",":"))
            +" with level one of "+allowed+". The floor and its sources are in /run/process-grant/"+RISK_FILE+"."+own)


def recheck_brief(named):
    """What the conformance reviewer is told when its earlier risk rationale named files outside the change."""
    return ("\nThis turn is a recheck of the risk verdict only. The code is the head you already approved. Your "
            "earlier rationale named "+", ".join(named)+", which this pull request does not change, so it was not "
            "published. Confirm conformance as before and give the risk level and a rationale grounded in this pull "
            "request's own files.")


def verify_risk(evidence,report):
    """The risk verdict of a conformance approval, or a Refused that names the accepted values and an example."""
    allowed=LEVELS[LEVELS.index(evidence["floor"]):]
    risk=report.get("risk") if isinstance(report,dict) else None
    reason=None
    if not isinstance(report,dict) or set(report)!={"risk"} or not isinstance(risk,dict) or set(risk)!={"level","rationale"}:
        reason="a conformance approval carries a JSON object holding only risk, with level and rationale"
    elif risk["level"] not in LEVELS:
        reason="risk.level is %s, not one of %s"%(json.dumps(risk["level"]),", ".join(allowed))
    elif risk["level"] not in allowed:
        reason=("risk.level %s is below the matrix floor %s; confirm the floor or raise it (%s)"
                %(risk["level"],evidence["floor"],", ".join(allowed)))
    elif not isinstance(risk["rationale"],str) or not risk["rationale"].strip() or "\n" in risk["rationale"].strip() \
            or risk["rationale"].strip().lower()=="unknown" or risk["rationale"].startswith("<"):
        reason="risk.rationale is one sentence saying why this level and not the next one up"
    elif evidence.get("files") is not None and ungrounded(risk["rationale"],evidence["files"]):
        reason=("risk.rationale names %s, which this pull request does not change; its own changes are %s (commits "
                "merged in from the default branch are not its changes). Rate and explain only those files"
                %(", ".join(ungrounded(risk["rationale"],evidence["files"])),", ".join(evidence["files"][:40])))
    if reason:
        refusal=Refused(reason+". Accepted shape: "+json.dumps(risk_example(evidence),separators=(",",":")))
        refusal.example=risk_example(evidence)
        raise refusal
    return dict(level=risk["level"],rationale=risk["rationale"].strip())


def confidence_example():
    return dict(confidence=dict(level="C3"))


def confidence_brief():
    """What the QA analyst is told about the confidence verdict its approval carries."""
    return (" Your approval also records the confidence that this change meets its requirements, for its pull "
            "request. "+CONFIDENCE_LEVELS+" Add confidence to qa.json beside report, of exactly this shape: "
            +json.dumps(confidence_example()["confidence"],separators=(",",":"))+" with level one of "
            +", ".join(CONFIDENCE)+", judged from what you ran on the assigned head. The process caps it at the "
            "ceiling the hosted checks support once the pull request exists (pr-metadata --evidence: its basis "
            "lists the checks that passed, its limitations those that failed or did not run), so state what your "
            "own verification supports.")


def verify_confidence(report):
    """The confidence verdict of a QA approval, or a Refused that names the accepted values and an example."""
    given=report.get("confidence") if isinstance(report,dict) else None
    if not isinstance(given,dict) or set(given)!={"level"} or given["level"] not in CONFIDENCE:
        refusal=Refused("the QA report's confidence is "+json.dumps(given)+"; it needs exactly a level, one of "
                        +", ".join(CONFIDENCE)+". Add to qa.json: \"confidence\":"
                        +json.dumps(confidence_example()["confidence"],separators=(",",":")))
        refusal.example=confidence_example()
        raise refusal
    return given["level"]


def approvals(state,issue,head):
    """The newest approved conformance and QA turns on a Task's delivered head."""
    found={}
    from .narrow_correction import reviewed_heads
    # A narrow correction (narrow_correction) is judged by the approvals of the head it corrected.
    heads=reviewed_heads(state,issue,state.get("tasks",{}).get(str(issue)) or {},head)
    for action in state.get("actions",{}).values():
        if (action.get("issue")==issue and action.get("stage") in {"conformance","qa"}
                and action.get("status")=="settled" and action.get("disposition")=="approved"
                and action.get("inputHead") in heads):
            held=found.get(action["stage"])
            if held is None or action.get("settledAt",0)>=held.get("settledAt",0):
                found[action["stage"]]=action
    return found


def block_risk(body):
    """The risk level and rationale a description's pr-metadata block states, or None."""
    found=re.search(r"<!-- pr-metadata:[ \t]*\r?\n(.*?)\r?\n[ \t]*-->",body or "",re.DOTALL)
    try:
        risk=json.loads(found.group(1))["assessments"]["risk"]
        return dict(level=risk["level"],rationale=risk["rationale"])
    except (AttributeError,ValueError,KeyError,TypeError):
        return None


def conformance_risk(state,issue,head,archive,*,load=read_plan):
    """The risk level and rationale the Task's newest approved conformance turn on this head gave, or None."""
    held=approvals(state,issue,head).get("conformance") or {}
    try:
        verdict=json.loads(load(archive,held["assessment"]))["risk"]
        return dict(level=verdict["level"],rationale=verdict["rationale"])
    except (OSError,ValueError,KeyError,TypeError):
        return None


def approver(cfg,stage,action):
    """The identity of the role that approved: its registered stage target, with the harness the turn ran on."""
    target=dict(cfg["targets"][stage])
    assigned=(action or {}).get("assignedAgent") or {}
    if assigned.get("harness") and assigned["harness"]!=target["harness"]:
        target=dict(target,harness=assigned["harness"],model=assigned.get("model"))
    elif assigned.get("model"):
        target["model"]=assigned["model"]
    if (action or {}).get("coachingRole"):
        target["role"]=action["coachingRole"]
    return identity(target)


def recorded(cfg,state,issue,head,evidence,*,load=read_plan):
    """(the --assess content for a Task PR, notes): the recorded verdicts, and for a verdict that predates its
    field the matrix floor and the ceiling, attributed to the roles that approved. Empty when no role approved
    this head: an assessment is never attributed to a role that did not make it."""
    witness=Path(cfg["witness"])
    found=approvals(state,issue,head)
    if not found:
        # No role approved this head here: the writer still gives the matrix level, and names no assessor.
        return {},["no approval is recorded on this head"]
    floor,ceiling=evidence["risk"]["floor"],evidence["confidence"]["ceiling"]
    notes=[]
    risk=None
    conformance=found.get("conformance")
    if conformance and conformance.get("assessment"):
        try:
            verdict=json.loads(load(witness.with_suffix(".review-evidence"),conformance["assessment"]))["risk"]
            risk=dict(level=LEVELS[max(LEVELS.index(verdict["level"]),LEVELS.index(floor))],
                      rationale=verdict["rationale"])
        except (OSError,ValueError,KeyError,TypeError):
            risk=None
        attribution=evidence.get("attribution") or {}
        changed=[*(attribution.get("files") or []),*(attribution.get("excluded") or [])]
        named=ungrounded(risk["rationale"],changed) if risk and changed else []
        task=state.get("tasks",{}).get(str(issue)) or {}
        if (risk and changed and not named and (task.get("riskRecheck") or {}).get("head")!=head
                and LEVELS.index(risk["level"])>LEVELS.index(floor)):
            # A level raised above the floor on areas no changed file belongs to is asked for again, once for a head.
            named=ungrounded_areas(risk["rationale"],changed,risk_areas(cfg))
        if named:
            # A rationale about files this pull request does not change is never published; nor is its level.
            risk=dict(level=floor,rationale=OUTSIDE_RISK)
            notes.append(OUTSIDE_NOTE+", ".join(named)+", which the pull request does not change")
    if risk is None:
        risk=dict(level=floor,rationale=PREDATES_RISK)
        notes.append("risk from the matrix floor "+floor)
    # A PR that never had a conformance turn (work adopted from before the process) was approved by its QA turn,
    # and one whose QA turn is not recorded on this head by its conformance turn.
    qa=found.get("qa")
    risk["assessor"]=approver(cfg,"conformance",conformance) if conformance else approver(cfg,"qa",qa)
    level=None
    if qa and qa.get("assessment"):
        try:
            level=json.loads(load(witness.with_suffix(".qa-evidence"),qa["assessment"]))["confidence"]["level"]
        except (OSError,ValueError,KeyError,TypeError):
            level=None
    if level not in CONFIDENCE:
        level=ceiling if ceiling in CONFIDENCE else "C0"
        notes.append("confidence from the ceiling "+level)
    confidence=dict(level=level,assessor=approver(cfg,"qa",qa) if qa else approver(cfg,"conformance",conformance))
    ruled=[row["limitation"] for row in state.get("tasks",{}).get(str(issue),{}).get("governorRulings",[])
           if row.get("limitation") and row.get("head")==head]
    from .narrow_correction import base_for,limitation
    own=state.get("tasks",{}).get(str(issue)) or {}
    if base_for(state,issue,own,head):
        # The block never claims conformance and QA reviewed this head: it says which head they reviewed.
        ruled.append(limitation(own["narrow"]))
        notes.append("conformance and QA approved "+own["narrow"]["base"]+"; this head is a narrow correction of it")
    if ruled:
        # A review settled by a Governor ruling is stated where the confidence is read.
        confidence["limitations"]=ruled
    narrow=dict(base=own["narrow"]["base"],head=head,digest=own["narrow"]["entries"][-1]["digest"]) if base_for(state,issue,own,head) else None
    return dict(risk=risk,confidence=confidence,**({"narrowCorrection":narrow} if narrow else {})),notes


def outside(notes):
    """What a recorded rationale named outside the pull request, from the notes of `recorded`; [] when grounded."""
    for note in notes:
        if note.startswith(OUTSIDE_NOTE):
            return note[len(OUTSIDE_NOTE):].rsplit(", which the pull request does not change",1)[0].split(", ")
    return []


def published_outside(body,evidence):
    """What the risk rationale in a hosted block names outside the pull request's changed files."""
    found=re.search(r"<!-- pr-metadata:[ \t]*\r?\n(.*?)\r?\n[ \t]*-->",body or "",re.DOTALL)
    attribution=evidence.get("attribution") or {}
    changed=[*(attribution.get("files") or []),*(attribution.get("excluded") or [])]
    try:
        rationale=json.loads(found.group(1))["assessments"]["risk"]["rationale"]
    except (AttributeError,ValueError,KeyError,TypeError):
        return []
    return ungrounded(rationale,changed) if changed and isinstance(rationale,str) else []


def script(binding,number,head,*flags,run=subprocess.run):
    command=Path(__file__).resolve().parents[1]/"scripts/pr-metadata"
    return run([*argv_for(command),str(number),"--notes-only","--expected-head",head,*flags],cwd=binding["root"],
               env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"]),capture_output=True,stdin=subprocess.DEVNULL,
               text=True,timeout=180)


def write_block(binding,number,head,assess,*,run=subprocess.run,write=True):
    """Write the block with the assessed fields through the registered project writer; without `write`, the
    description it would write."""
    with tempfile.TemporaryDirectory(prefix="process-assess-") as scratch:
        path=Path(scratch)/"assess.json"
        path.write_text(json.dumps(assess))
        reply=script(binding,number,head,"--assess",str(path),*(("--write",) if write else ()),run=run)
    if reply.returncode:
        raise Refused(f"PR metadata could not be written (exit {reply.returncode}): {reply.stderr.strip()}")
    return reply.stdout


def same_text(first,second):
    """Whether two descriptions are the same text, whatever line endings the host gave them."""
    plain=lambda text:(text or "").replace("\r\n","\n").rstrip("\n")
    return plain(first)==plain(second)


def unassessed(measurement):
    """Whether a measured block lacks an assessed field the process writes itself."""
    report=measurement.get("validationReport","")
    return measurement.get("valid") is False and not measurement.get("malformed") and any(
        re.match(r"- (?:the key )?assessments\.(?:risk|confidence)\.(?:level|assessor|rationale) ",line)
        or re.match(r"- (?:Refused: PR #[0-9]+'s lane |the lane is unknown)",line)
        for line in report.splitlines())


def needs_writing(measurement,assess,body,notes=()):
    """Whether the hosted block lacks an assessed field, or differs from a recorded reviewer verdict. A valid
    block is left alone where a person assessed it and where the process has only its own default to offer."""
    if unassessed(measurement):
        return True
    if not assess:
        return False
    found=re.search(r"<!-- pr-metadata:[ \t]*\r?\n(.*?)\r?\n[ \t]*-->",body or "",re.DOTALL)
    try:
        held=json.loads(found.group(1))["assessments"]
        risk,confidence=held["risk"],held["confidence"]
    except (AttributeError,ValueError,KeyError,TypeError):
        return False
    if assess.get("narrowCorrection") and json.loads(found.group(1)).get("narrowCorrection")!=assess["narrowCorrection"]:
        return True
    person=lambda section:str(section.get("assessor")).startswith("human:@")
    defaulted=" ".join(notes)
    return (("risk from" not in defaulted and not person(risk)
             and (risk.get("assessor"),risk.get("rationale"))!=(assess["risk"]["assessor"]["id"],assess["risk"]["rationale"]))
            or ("confidence from" not in defaulted and not person(confidence)
                and confidence.get("assessor")!=assess["confidence"]["assessor"]["id"]))


UNATTRIBUTED="attribution.contributionBand is unknown: none of"
UNCOMPUTED=(UNATTRIBUTED,"assessments.confidence.level is unknown: ")


def developer_turns(state,issue):
    """The ids of a Task's approved developer turns in the journal: what attributes its commits to the process."""
    return tuple(sorted(row.get("id") or "" for row in (state.get("actions") or {}).values()
                        if row.get("issue")==issue and row.get("stage")=="development"
                        and row.get("status")=="settled" and row.get("disposition")=="approved" and row.get("head")))


def name_lines(cfg,state,binding,pr,head,issue,measurement,fence,log,backfill=None):
    """Record from the journal the notes of the commits of a head's approved developer turns that have none, whatever
    band the block states: a band computed from a partial set of notes is known and wrong. How many commits were
    noted; a failure is said and counts as none. A Task whose journal records no developer turn is left alone."""
    if issue is None or measurement.get("malformed") or not (backfill or developer_turns(state,issue)):
        return 0
    try:
        noted=(backfill or backfill_notes)(cfg,state,binding,pr,head,issue,fence=fence)
    except (Refused,OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
        log("PR #%d attribution not recorded from the journal: %s"%(pr,str(error)[:200] or fault(error)))
        return 0
    if noted:
        log("PR #%d attribution recorded from the journal: %d commit(s) of its developer turns had no note"%(pr,noted))
    return noted


UNRECORDED="attribution not yet recorded for %d developer commits"
RECORDED=set()


def unrecorded(cfg,state,binding,pr,head,issue,*,run=subprocess.run,deadline=None):
    """How many commits of the head's approved developer turns carry no attribution note yet. Nothing is recorded or
    pushed. A head already found complete for these turns is not read again."""
    if issue is None or not developer_turns(state,issue):
        return 0
    return backfill_notes(cfg,state,binding,pr,head,issue,run=run,push=False,deadline=deadline)


PENDING="not ready this build: notes pending"  # check_budget.PENDING % "notes"
MEMBER_SECONDS=60
CHECK_SECONDS=240


def without_unrecorded(cfg,state,binding,observed,*,count=None,log=None,member_seconds=None,check_seconds=None):
    """A train inventory without the pull requests whose approved developer turns have commits no attribution note
    names yet: the band of such a pull request is computed from a partial set of notes, so none joins a train until
    the sweep has recorded them and rewritten its block. A head that cannot be read is not held back. Each member's
    read has a time budget of its own inside one for the whole check: a member whose notes are not read in time is
    left out of this build as "not ready this build: notes pending" and the rest of the train is built; the sweep
    records its notes and the next build finds them remembered."""
    if not isinstance(observed,dict) or not observed.get("candidates"):
        return observed
    count=count or unrecorded
    log=log or announce
    member_seconds=MEMBER_SECONDS if member_seconds is None else member_seconds
    from . import check_budget
    last=time.monotonic()+(CHECK_SECONDS if check_seconds is None else check_seconds)
    if check_budget.end() is not None:
        last=min(last,check_budget.end())
    out,found=[],[]
    def read(row):
        """How many commits of this member's turns have no note yet, or NotesPending when its read ran out of time."""
        try:
            owed=0
            for issue in row["issues"]:
                if time.monotonic()>=last:
                    raise NotesPending(PENDING)
                owed+=count(cfg,state,binding,row["pr"],row["head"],issue,
                            **({} if count is not unrecorded else dict(deadline=min(last,time.monotonic()+member_seconds))))
            return owed
        except NotesPending as error:
            return error
        except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
            return 0
    # Each member's read is its own scratch repository: they run side by side, as the metadata checks do.
    from concurrent.futures import ThreadPoolExecutor
    from . import train_measure
    with train_measure.timed("notes"), ThreadPoolExecutor(max_workers=4) as pool:
        answers=list(pool.map(read,observed["candidates"]))
    for row,owed in zip(observed["candidates"],answers):
        if isinstance(owed,NotesPending):
            out.append(row)
            found.extend(dict(issue=issue,pr=row["pr"],head=row["head"],detail=PENDING,
                              reason="metadata-out-of-compliance") for issue in row["issues"])
            line="PR #%d is held out of this build at %s: %s"%(row["pr"],row["head"][:12],PENDING)
            if NOTICES.get(row["pr"])!=(row["head"],line):
                NOTICES[row["pr"]]=(row["head"],line)
                log(line)
            continue
        if owed:
            out.append(row)
            found.extend(dict(issue=issue,pr=row["pr"],head=row["head"],detail=UNRECORDED%owed,
                              reason="metadata-out-of-compliance") for issue in row["issues"])
            line="PR #%d is held out of the train at %s: %s; the process records them from the journal and rewrites its block"%(
                row["pr"],row["head"][:12],UNRECORDED%owed)
            if NOTICES.get(row["pr"])!=(row["head"],line):
                NOTICES[row["pr"]]=(row["head"],line)
                log(line)
    if not out:
        return observed
    return dict(observed,candidates=[row for row in observed["candidates"] if row not in out],
                excluded=[*observed.get("excluded",[]),*found])


NOTICES={}


def assess_task(cfg,state,issue,binding,pr,head,measurement,body,fence,*,write=write_block,log=None,backfill=None):
    """Write a Task PR's assessed fields from the recorded verdicts when the hosted block lacks them. True when
    the description was written; a write that fails is logged and left to the correction path. When the recorded
    risk rationale names files the pull request does not change, nothing is written and the step that asks the
    conformance reviewer for a fresh verdict on this head is returned instead, once for each head."""
    log=log or announce
    # Lines nobody is named for are named from the journal's developer turns first; the block is then written again.
    noted=name_lines(cfg,state,binding,pr,head,issue,measurement,fence,log,backfill)
    try:
        assess,notes=recorded(cfg,state,issue,head,measurement["evidence"])
    except (OSError,KeyError,TypeError,ValueError) as error:
        log("PR #%d metadata not written from the recorded verdicts: %s"%(pr,str(error)[:300] or fault(error)))
        return False
    named=outside(notes)
    task=state.get("tasks",{}).get(str(issue)) or {}
    if named and task and (task.get("riskRecheck") or {}).get("head")!=head:
        return dict(next="recheck-task-risk",named=named)
    held=task.get("deliveryRisk") or {}
    if (held.get("state")=="asked" and held.get("head")==head and held.get("published") and not noted
            and block_risk(body)==held["published"] and not needs_writing(measurement,assess,body,notes)):
        # The conformance reviewer, asked again for the risk verdict the delivery review faulted, leaves the published
        # rationale as it is: both positions go to the Governor as one case.
        return dict(next="confirm-task-risk",finding=held["findings"],review=held["review"],published=held["published"],
                    confirmed=dict(level=assess["risk"]["level"],rationale=assess["risk"]["rationale"]))
    if not noted and not needs_writing(measurement,assess,body,notes):
        return False
    try:
        # Nothing is written when the writer has nothing to change: what is left is for the correction path.
        if same_text(write(binding,pr,head,assess,write=False),body):
            return False
        fence()
        write(binding,pr,head,assess)
    except (Refused,OSError,subprocess.SubprocessError) as error:
        log("PR #%d metadata not written from the recorded verdicts: %s"%(pr,str(error)[:300] or fault(error)))
        return False
    log("PR #%d metadata written from the recorded verdicts%s"%(pr,": "+"; ".join(notes) if notes else ""))
    return True


def announce(line):
    print(line,file=sys.stderr,flush=True)


class Pulls(list):
    """The open pull requests the sweep reads, nearest to merge first; `leading` holds the (number, head) of those
    that ride an open train and the trains themselves."""
    leading=frozenset()


def open_pulls(binding,state,*,read=None):
    """(pr, head, issue, train) of the project's open train PRs and Task PRs: a Task PR is one the process
    published, or one into the default branch that closes exactly one issue. A Task still being delivered is left
    out: its publication writes the description, block included, until the Task completes. So is a draft train none
    of whose recorded members is still open: it delivers nothing and is closed by the train cleanup."""
    if read is None:
        from .tracker import query as read
    rows=read(["pr","list","--repo",binding["slug"],"--state","open","--limit","100","--json",
               "number,headRefOid,headRefName,baseRefName,closingIssuesReferences,isDraft,body"])
    prefix=((binding.get("project") or {}).get("train") or {}).get("branchPrefix")
    tasks={(task.get("publication") or {}).get("pr"):int(key) for key,task in state.get("tasks",{}).items()
           if isinstance(task.get("publication"),dict)}
    found=[]
    for row in rows:
        if prefix and row["headRefName"].startswith(prefix):
            if not spent_train(row,rows):
                found.append((row["number"],row["headRefOid"],None,True))
            continue
        closing=[entry["number"] for entry in row.get("closingIssuesReferences") or []]
        issue=tasks.get(row["number"]) or (closing[0] if len(closing)==1 else None)
        if issue is not None and state.get("tasks",{}).get(str(issue),{}).get("stage","complete")!="complete":
            continue
        if issue is not None and row["baseRefName"]==binding["branch"]:
            found.append((row["number"],row["headRefOid"],issue,False))
    # The nearest to merge are read first: the trains, then the pull requests they carry, then the rest.
    from .train_cleanup import members
    riding={number for row in rows if prefix and row["headRefName"].startswith(prefix) and row.get("isDraft")
            for number in members(row.get("body"))}
    rank=lambda row:0 if row[3] else 1 if row[0] in riding else 2
    ordered=Pulls(sorted(found,key=rank))
    ordered.leading=frozenset(row[:2] for row in ordered if rank(row)<2)
    return ordered


def spent_train(row,rows):
    """True for a draft train whose record includes pull requests and none of them is still open."""
    from .train_cleanup import members
    included=members(row.get("body")) if row.get("isDraft") else []
    return bool(included) and not {entry["number"] for entry in rows}.intersection(included)


def undelivered(state,issue,pr,head):
    """Whether this is an existing pull request whose team still owes this head a review: registered for the Task,
    and not measured complete at this head."""
    entry=state.get("migrationInventory",{}).get(str(issue)) or {}
    check=entry.get("completionCheck") or {}
    return bool(str(issue) not in state.get("tasks",{}) and entry.get("pr")==pr and entry.get("next")=="resume-existing-pr"
                and (check.get("next"),check.get("head"))!=("complete",head))


SECURITY_OWED="needs a completed security review"


def first_reason(report):
    return next((line[2:] for line in report.splitlines() if line.startswith("- ")),report.strip()[:200] or "unknown")


def hosted_body(binding,pr,read=None):
    if read is None:
        from .tracker import query as read
    return read(["pr","view",str(pr),"--repo",binding["slug"],"--json","body"])["body"] or ""


class NotesPending(Refused):
    """The attribution notes of a head could not be read in the time given; nothing was recorded."""


def turns_key(pr,head,turns):
    return dict(pr=pr,head=head,turns=hashlib.sha256("\n".join(turns).encode()).hexdigest())


def memo_file(cfg,pr,turns):
    """One small file per (pull request, developer turns) under the broker's cache: a newer head replaces the older."""
    cache=cfg.get("cache") if isinstance(cfg,dict) else None
    return Path(cache)/"notes-complete"/("pr-%d-%s.json"%(pr,turns_key(pr,"",turns)["turns"][:16])) if cache else None


def complete_before(cfg,pr,head,turns):
    """Whether an earlier process found this head complete for these turns (the cache keeps the last head per pull request and set of turns)."""
    path=memo_file(cfg,pr,turns)
    try:
        return bool(path) and json.loads(path.read_text())==turns_key(pr,head,turns)
    except (OSError,ValueError):
        return False


def remember(cfg,pr,head,turns):
    """Keep that a head is complete across processes: written whole and renamed in place. Best effort."""
    path=memo_file(cfg,pr,turns)
    if not path:
        return
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile("w",dir=path.parent,prefix=".pr-",delete=False) as handle:
            json.dump(turns_key(pr,head,turns),handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name,path)
    except OSError:
        pass


def backfill_notes(cfg,state,binding,pr,head,issue,*,fence=lambda:None,run=subprocess.run,push=True,deadline=None):
    """Record the attribution notes of an open pull request's developer turns from the journal and push them: how
    many commits were noted. The commits are those of the Task's approved developer turns on the pull request's own
    line, from where it left the default branch. Nothing is pushed when
    every such commit has a note, or the journal records no developer turn of the Task. A note a worker wrote is never
    replaced. With push=False the notes are counted and left unrecorded. A head found complete is remembered for the
    Task's turns, in this process and, in the cache, in the next: it reads nothing. With a `deadline` (monotonic
    seconds) a read that cannot finish by then raises NotesPending."""
    from .artifacts import record_rounds
    from .scratch_repo import borrow,fetch as fetch_lean
    turns=developer_turns(state,issue)
    seen=(pr,head,turns)
    if seen in RECORDED or complete_before(cfg,pr,head,turns):
        return 0
    if deadline is not None and deadline-time.monotonic()<1:
        raise NotesPending("attribution notes are not ready in the time this check has")
    from .worker_receipts import task_rounds
    env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    with tempfile.TemporaryDirectory(prefix="process-notes-") as scratch:
        def git(*args,check=True):
            limit=300 if deadline is None else min(300,deadline-time.monotonic())
            if limit<1:
                raise NotesPending("attribution notes are not ready in the time this check has")
            try:
                done=run(["git","--no-replace-objects","-c","core.hooksPath=/dev/null","-C",scratch,*args],env=env,
                         capture_output=True,text=True,stdin=subprocess.DEVNULL,timeout=limit)
            except subprocess.TimeoutExpired:
                if deadline is None:
                    raise
                raise NotesPending("attribution notes are not ready in the time this check has") from None
            if done.returncode and check:
                raise Refused("attribution notes could not be recorded: git %s failed"%args[0])
            return done.stdout.strip()
        remote=run(["git","-C",binding["root"],"remote","get-url","origin"],env=env,capture_output=True,text=True,
                   stdin=subprocess.DEVNULL,timeout=60).stdout.strip()
        if not remote:
            raise Refused("attribution notes could not be recorded: the checkout has no origin")
        git("init","--bare","--quiet")
        git("remote","add","origin",remote)
        borrow(scratch,binding["root"],run=run,env=env)
        branch=binding.get("branch")
        fetch_lean(git,"--no-tags","--quiet","origin","+refs/pull/%d/head:refs/heads/pull"%pr,
                   *(["+refs/heads/%s:refs/heads/base"%branch] if branch else []))
        if git("rev-parse","refs/heads/pull")!=head:
            raise Refused("the pull request moved while its attribution notes were recorded")
        if git("ls-remote","origin","refs/notes/agent"):
            git("fetch","--no-tags","--quiet","origin","+refs/notes/agent:refs/notes/agent")
        # The pull request's own line starts where it left the default branch. The head a Task was started at can
        # be later than that (a Task taken up again from its open pull request), so it is used only without a base.
        task=(state.get("tasks") or {}).get(str(issue)) or {}
        start=git("merge-base","refs/heads/base","refs/heads/pull") if branch else (task.get("started") or {}).get("head")
        if not start:
            return 0
        rounds,since=[],start
        for turn in task_rounds(cfg,state,issue,start):
            # A turn whose head the branch no longer holds (a line that was replaced) names nothing here; the turn
            # after it is counted from the last one that does.
            if run(["git","-C",scratch,"merge-base","--is-ancestor",turn["head"],head],env=env,capture_output=True,
                   stdin=subprocess.DEVNULL,timeout=60).returncode==0:
                rounds.append(dict(turn,since=since))
                since=turn["head"]
        before=set(git("notes","--ref=agent","list",check=False).splitlines())
        record_rounds(git,start,rounds)
        added=len(set(git("notes","--ref=agent","list",check=False).splitlines())-before)
        if not added:
            RECORDED.add(seen)
            remember(cfg,pr,head,turns)
            return 0
        if not push:
            return added
        git("config","user.name","Process")
        git("config","user.email","process@localhost")
        fence()
        shared=run([*argv_for(Path(__file__).resolve().parents[1]/"scripts/agent-note"),"push-notes","origin"],cwd=scratch,
                   capture_output=True,stdin=subprocess.DEVNULL,timeout=110)
        if shared.returncode or shared.stderr:
            raise Refused("attribution notes were recorded and could not be pushed")
        RECORDED.add(seen)
        remember(cfg,pr,head,turns)
        return added


def repair_pull(cfg,state,binding,pr,head,issue,*,measure,write=write_block,log=announce,fence=lambda:None,
                body=hosted_body,backfill=None):
    """Validate one open Task PR's block and repair it through the writer when invalid. The outcome, for the log.
    Lines nobody is named for are first given their notes from the journal's developer turns; a field the process
    still cannot compute is "incomplete": the pull request is kept off every train and its Task's completion is
    measured again, so that the stage that owns the field supplies it."""
    measurement=measure(binding,pr,head)
    if name_lines(cfg,state,binding,pr,head,issue,measurement,fence,log,backfill):
        measurement=measure(binding,pr,head)
    if measurement.get("valid") and measurement.get("current"):
        # A block can be well formed and still explain its risk with files the pull request does not change.
        named=published_outside(body(binding,pr),measurement.get("evidence") or {})
        if not named:
            return "valid"
        log("PR #%d metadata held: the published risk rationale names %s, which the pull request does not change"
            %(pr,", ".join(named)))
        return "ungrounded"
    if measurement.get("malformed"):
        log("PR #%d metadata invalid: %s"%(pr,first_reason(measurement["validationReport"])))
        return "invalid"
    before=first_reason(measurement["validationReport"] if not measurement.get("valid") else measurement["attributionReport"])
    assess,notes=recorded(cfg,state,issue,head,measurement["evidence"])
    owed=undelivered(state,issue,pr,head)
    if owed and not assess:
        # Nobody has approved this head yet, so there is no assessor to name: a block that says "unknown" is never
        # published as a stand-in. The block is written from the verdict once the head's QA approves it.
        log("PR #%d metadata waits: no role has approved %s yet; its block names its assessor when QA approves this head"
            %(pr,head[:12]))
        return "pending"
    def waits(reason):
        # A level that needs a security review is not a field to repair: the Task's team owes this head the review.
        if owed and SECURITY_OWED in reason:
            log("PR #%d metadata waits: %s; its team dispatches the security review of %s after QA"%(pr,reason,head[:12]))
            return True
        return False
    if outside(notes):
        # The reviewer is asked again by the Task's own completion check; the sweep publishes no stand-in.
        log("PR #%d metadata held: %s"%(pr,next(note for note in notes if note.startswith(OUTSIDE_NOTE))))
        return "ungrounded"
    try:
        if same_text(write(binding,pr,head,assess,write=False),body(binding,pr)):
            # The writer has nothing to change: what is left is a gate, not a field the process fills.
            if waits(before):
                return "pending"
            return incomplete(pr,before,log) or (log("PR #%d metadata invalid: %s"%(pr,before)) or "invalid")
        fence()
        write(binding,pr,head,assess)
    except Refused as error:
        # The writer exited non-zero: nothing was written, so this is not the block's refusal to be repaired.
        log("PR #%d the process could not write its block: %s; tried again next pass"%(pr,(str(error).strip() or before)[:300]))
        return "not written"
    after=measure(binding,pr,head)
    if after.get("valid"):
        log("PR #%d metadata repaired: %s"%(pr,before))
        return "repaired"
    left=first_reason(after["validationReport"])
    if waits(left):
        return "pending"
    return incomplete(pr,left,log) or (log("PR #%d metadata repaired: %s; still invalid: %s"%(pr,before,left)) or "invalid")


def incomplete(pr,reason,log):
    """"incomplete" when what is left is a field the process cannot compute: said once with the stage that owns it."""
    from .metadata_owners import STAGES,kind
    stage=STAGES.get((kind(reason) or ("",))[0]) if any(mark in reason for mark in UNCOMPUTED) else None
    if not stage:
        return None
    log("PR #%d is kept off the train: %s. The process could not compute it from the journal; its Task's completion is "
        "measured again and %s supplies it"%(pr,reason,stage))
    return "incomplete"


def repair_train(binding,pr,head,*,run=subprocess.run,log=announce,fence=lambda:None,read=None):
    """Check a train PR's train-metadata block against its members and rewrite it when it differs."""
    command=Path(__file__).resolve().parents[1]/"scripts/pr-metadata"
    options=dict(cwd=binding["root"],env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"]),capture_output=True,
                 stdin=subprocess.DEVNULL,text=True,timeout=300)
    args=[*argv_for(command),"--train",str(pr),"--notes-only","--expected-head",head]
    wanted=run([*args,"--json"],**options)
    if wanted.returncode:
        log("PR #%d metadata invalid: %s"%(pr,(wanted.stderr.strip().splitlines() or ["train metadata unreadable"])[-1]))
        return "invalid"
    try:
        nameless=[agent.get("id") for agent in json.loads(wanted.stdout).get("agents",[])
                  if "unknown" in (agent.get("role"),agent.get("harness"),agent.get("model"))]
    except (ValueError,AttributeError):
        nameless=[]
    body=hosted_body(binding,pr,read)
    found=re.search(r"<!-- train-metadata:[ \t]*\r?\n(.*?)\r?\n[ \t]*-->",body,re.DOTALL)
    # The promotion publishes the principal review's results into the members' rows; the members' own figures do
    # not contain them. They are no difference, and a rewrite from the members would take the review out again.
    reviewed=False
    try:
        recorded=json.loads(found.group(1)) if found else None
        rows=recorded.get("prs") if isinstance(recorded,dict) else None
        if isinstance(rows,list) and all(isinstance(row,dict) for row in rows):
            reviewed=any("security" in row for row in rows)
            recorded=dict(recorded,prs=[{key:value for key,value in row.items() if key!="security"} for row in rows])
        current=found is not None and recorded==json.loads(wanted.stdout)
    except ValueError:
        current=False
    if reviewed and not current:
        log("PR #%d metadata invalid: its train block differs from its members and carries the principal review's "
            "results; the promotion rewrites it with them, so it is left as it is"%pr)
        return "invalid"
    unknown="PR #%d metadata invalid: agent %s has an unknown role, harness or model in its commit notes"
    if current:
        if nameless:
            log(unknown%(pr,nameless[0]))
        return "invalid" if nameless else "valid"
    fence()
    written=run([*args,"--write"],**options)
    if written.returncode:
        log("PR #%d metadata invalid: %s"%(pr,(written.stderr.strip().splitlines() or ["train metadata not written"])[-1]))
        return "invalid"
    log("PR #%d metadata repaired: train block rewritten from its members"%pr
        +("; agent %s has an unknown role, harness or model in its commit notes"%nameless[0] if nameless else ""))
    return "repaired"


def train_busy(state,pr):
    """Whether a build is assembling a train, or a build or promotion that names this train pull request has not
    ended. Such a job writes the train's description itself; a second writer makes it refuse its own write."""
    for job in state.get("jobs",{}).values():
        if job.get("job") not in ("train-build","train-promotion") or job.get("state")=="complete":
            continue
        named={(job.get(key) or {}).get("pr") for key in ("publication","published")}
        named.add(((job.get("promotion") or {}).get("train") or {}).get("pr"))
        if pr in named or (job["job"]=="train-build" and not named-{None}):
            return True
    return False


VERDICT_STAGES=("security","qa","conformance","delivery-review")


def verdicts(state,issue,head):
    """What is recorded about a Task PR's head that its block is written from: the settled security, QA, conformance
    and delivery review turns on it, and the security verdict the process published for it."""
    record=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue)) or {}
    review=record.get("securityReview") or {}
    return (sorted(row["id"] for row in state.get("actions",{}).values()
                   if row.get("issue")==issue and row.get("status")=="settled" and row.get("stage") in VERDICT_STAGES
                   and head in (row.get("head"),row.get("inputHead"))),
            [review.get(name) for name in ("review","verdict","base")] if review.get("head")==head else None)


class MetadataSweep:
    """Each cycle, validate the block of every open Task PR and train PR, a few at a time, and repair it. A Task PR
    whose head has a newly recorded verdict is read in the same cycle, ahead of the rest, so a pull request that
    passed is valid for a train at once and not at its next interval."""

    def __init__(self,cfg,store,enabled,*,clock=time.monotonic,every=SWEEP_SECONDS,batch=2):
        self.cfg,self.store,self.enabled,self.clock,self.every,self.batch=cfg,store,enabled,clock,every,batch
        self.checked={}
        self.said={}
        self.flagged=set()
        self.recorded={}
        self.next_at=0

    def due(self,pulls,leading=frozenset()):
        now=self.clock()
        waiting=[row for row in pulls if self.checked.get(row[:2],-self.every)+self.every<=now]
        waiting=sorted(waiting,key=lambda row:self.checked.get(row[:2],-self.every))
        # Every train and every member of a train that is due is read in the cycle: they are what merges next.
        first=[row for row in waiting if row[:2] in leading]
        return first+[row for row in waiting if row[:2] not in leading][:self.batch]

    def log(self,pr,line):
        # One line per PR and reason, however many cycles it stays that way.
        if self.said.get(pr)!=line:
            self.said[pr]=line
            announce(line)

    def fence(self):
        if not self.enabled():
            raise Refused("this broker no longer leads the project")

    def run(self,binding,state,*,pulls=open_pulls,checkout=None,measure=None,task=repair_pull,train=repair_train):
        if not self.enabled() or self.clock()<self.next_at:
            return []
        self.next_at=self.clock()+60
        from .pull_review import _read_metadata,review_checkout
        results=[]
        try:
            found=pulls(binding,state)
            # A busy train is left out without being stamped, so it is read as soon as its job ends.
            busy=[row for row in found if row[3] and train_busy(state,row[0])]
            for row in busy:
                self.log(row[0],"PR #%d metadata left to its train job: a build or promotion of this train is writing "
                         "its description"%row[0])
            for pr,head,issue,is_train in found:
                if not is_train:
                    mark=verdicts(state,issue,head)
                    if self.recorded.get((pr,head),mark)!=mark:
                        # A verdict was recorded since this head was last read: it is due now, first.
                        self.checked[(pr,head)]=float("-inf")
                    self.recorded[(pr,head)]=mark
            rows=self.due([row for row in found if row not in busy],getattr(found,"leading",frozenset()))
        except Exception:
            # A host that cannot list the pull requests is asked again after a full interval, not every cycle.
            self.next_at=self.clock()+self.every
            raise
        if not rows:
            return results
        with (checkout or review_checkout)(binding) as source:
            for pr,head,issue,is_train in rows:
                self.checked[(pr,head)]=self.clock()
                say=lambda line,pr=pr:self.log(pr,line)
                try:
                    if is_train:
                        outcome=train(source,pr,head,log=say,fence=self.fence)
                    else:
                        outcome=task(self.cfg,state,source,pr,head,issue,measure=measure or _read_metadata,log=say,
                                     fence=self.fence)
                except (Refused,OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
                    outcome="invalid"
                    if isinstance(error,Refused) and " unavailable (exit " in str(error):
                        # The validator could not read its evidence: nothing was found wrong with the pull request.
                        # It is read again after five minutes instead of a full interval, and the line says so.
                        outcome="unread"
                        self.checked[(pr,head)]=self.clock()-self.every+UNREAD_SECONDS
                        say("PR #%d metadata not read, tried again in %d minutes: %s"%(pr,UNREAD_SECONDS//60,str(error)[:400]))
                    else:
                        say("PR #%d metadata invalid: %s"%(pr,str(error)[:200] or fault(error)))
                if outcome in ("valid","repaired") and not is_train:
                    from .metadata_owners import end_defect
                    end_defect(self.cfg,pr)
                if outcome in ("ungrounded","incomplete") and issue is not None:
                    self.flagged.add(str(issue))
                results.append((pr,outcome))
        return results
