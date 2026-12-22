"""Validate a signed, attributable implementation ruling against its original packet."""

from .dispatch import Refused, acknowledge, check_epoch, reopen, reserve, settle, turns_used
from .authority import canonical
from .journal import Conflict
import hashlib
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import os
import tempfile
import runpy
import re
from .governor_check import measure, interpret

CASE_FIELDS={"project","issue","action","measurement","evidence","options","risk","category","criteria","nextActors"}
DEFAULT_TARGET={"harness":"codex","model":"gpt-6.2-astra"}


def governor_target(cfg):
    return cfg.get("targets",{}).get("governor",DEFAULT_TARGET)


def invocation_failure(error):
    """Preserve the failing boundary without storing provider output or arguments."""
    if isinstance(error,subprocess.TimeoutExpired):
        return dict(kind="timeout",seconds=error.timeout)
    if isinstance(error,subprocess.CalledProcessError):
        return dict(kind="command-exit",code=error.returncode)
    if isinstance(error,OSError):
        return dict(kind="operating-system",errno=error.errno)
    frame=error.__traceback__
    boundary=None
    while frame:
        code=frame.tb_frame.f_code
        if Path(code.co_filename).resolve()==Path(__file__).resolve():
            boundary=code.co_name
        frame=frame.tb_next
    found=dict(kind="invalid-response" if isinstance(error,json.JSONDecodeError) else "validation",boundary=boundary)
    if isinstance(error,Refused):
        # The refusal is the process's own sentence about the answer, never the provider's text: without it a
        # refused answer and a provider that did not answer read the same afterwards.
        found["refused"]=str(error)[:200]
    if getattr(error,"reasked",False):
        found["reasked"]=True
    answers=getattr(error,"answers",None)
    if hasattr(error,"answers") and not any(str(text).strip() for text in answers or []):
        # An answer with no content in it is what a provider outage looks like, not a text that will read the same again.
        found["empty"]=True
    elif answers:
        # What the provider said, kept as a digest: an unreadable answer is the same as another only when its content is.
        found["digest"]=hashlib.sha256(json.dumps([str(text)[:ANSWER_LIMIT] for text in answers[:4]]).encode()).hexdigest()[:16]
    return found


def say_failure(packet,diagnostic):
    """Say once, where the operator reads, why a case got no ruling: the provider did not answer, or it answered and
    the process refused the answer, with the check that refused it."""
    what=("the provider's answer was refused: "+diagnostic["refused"]
          +(" (the answer is kept in "+diagnostic["answers"]+")" if diagnostic.get("answers") else "") if diagnostic.get("refused")
          else "the provider did not answer ("+", ".join(f"{key} {value}" for key,value in sorted(diagnostic.items()))+")")
    print(f"Governor case {str(packet.get('action'))[:80]} of #{packet.get('issue')} got no ruling: {what}",
          file=sys.stderr,flush=True)


TOLD=set()


def blocking_case(state,action_id):
    """The case of the Task's Governor stage that a try again of `action_id` waits for: the newest other one, while it is
    not settled (dispatch.reopen refuses a case while it stands). None when nothing blocks."""
    row=state["actions"][action_id]
    others=[key for key in state["stages"].get(f"{row['issue']}/{row['stage']}",[]) if key!=action_id]
    return others[-1] if others and state["actions"][others[-1]]["status"]!="settled" else None


def unsettled_waits(state):
    """[(Task, blocking case)] for each case waiting to be tried again behind another that is not settled."""
    found=[]
    for key,history in (state.get("stages") or {}).items():
        for action_id in history if str(key).endswith("/governor") else ():
            row=state["actions"].get(action_id) or {}
            if row.get("status")=="settled" and row.get("disposition")=="referred-to-owner" and row.get("failure")=="governor-invocation":
                blocking=blocking_case(state,action_id)
                if blocking and (row["issue"],blocking) not in found:
                    found.append((row["issue"],blocking))
    return found


def read_case(state,digest,directory,authority):
    """Recover the original verified result for a Director without invoking the model or the check."""
    receipt=state.get("governorCases",{}).get(digest)
    if not receipt or not re.fullmatch(r"[a-f0-9]{64}",digest):
        raise Refused("unknown project Governor case")
    action=state["actions"][receipt]
    if action["status"]!="settled":
        return dict(issue=action["issue"],route="await-evidence",receipt=receipt)
    if action.get("failure")=="governor-invocation" and not action.get("evidence"):
        return dict(no_ruling(None,action.get("diagnostic")),issue=action["issue"])
    try:
        raw=(Path(directory)/digest).read_bytes()
    except OSError as error:
        raise Refused("missing settled Governor evidence") from error
    if hashlib.sha256(raw).hexdigest()!=action.get("evidence"):
        raise Refused("Governor evidence differs from the project journal")
    record=json.loads(raw)
    ruling=record["ruling"]
    packet={key:ruling[key] for key in CASE_FIELDS|{"conditional"} if key in ruling}
    if (hashlib.sha256(canonical(packet)).hexdigest()!=digest or packet["project"]!=state["project"]
            or packet["issue"]!=action["issue"]):
        raise Refused("Governor ruling belongs to another case")
    return dict(issue=action["issue"],**disposition(packet,ruling,record["signature"],authority,"verified-executor",
                                                    action.get("assignedAgent",DEFAULT_TARGET)))


def disposition(packet, ruling, signature, authority, principal, target=DEFAULT_TARGET):
    if principal != "verified-executor":
        raise Refused("governor result requires the registered executor")
    authority.verify(ruling, signature, principal)
    result = proposed_route(packet,ruling,target)
    if result["route"]!="measure":
        return result
    spec = packet["conditional"]
    observation = ruling.get("observation")
    if not isinstance(observation,dict) or observation.get("check")!=spec["check"]:
        raise Refused("missing registered check observation")
    runs = observation.get("runs")
    if not isinstance(runs,list) or not all(isinstance(run,dict) and type(run.get("status")) is int
                                             and type(run.get("completed")) is bool for run in runs):
        raise Refused("invalid registered check executions")
    outcome = interpret(runs) if observation.get("subject")==spec["subject"] else "indeterminate"
    if observation.get("result")!=outcome:
        raise Refused("registered check result differs from observed executions")
    if outcome=="indeterminate":
        return dict(route="owner",action=packet["action"],reason="Registered check could not determine the outcome.")
    return dict(result,route="implement",choice=spec["branches"][outcome],check=spec["check"],outcome=outcome,
                subject=spec["subject"])


def quotable(evidence,depth=3):
    """Every text of the authenticated case a quote may come from: the evidence as it was written and, when that is
    JSON, each string in it as it reads decoded, with the same for a string that itself holds JSON. A reader of the
    case reads the decoded words; the written form carries a backslash before each quotation mark and line break."""
    texts=[evidence]
    def walk(value,left):
        if isinstance(value,str):
            texts.append(value)
            if left and value[:1] in "{[":
                try:
                    walk(json.loads(value),left-1)
                except ValueError:
                    pass
        elif isinstance(value,dict):
            for item in value.values():
                walk(item,left)
        elif isinstance(value,list):
            for item in value:
                walk(item,left)
    try:
        walk(json.loads(evidence),depth)
    except ValueError:
        pass
    return texts


def quoted(citation,evidence):
    """Whether the citation is a passage of the authenticated case: its words, in their order, in one text of the
    case, with any run of white space read as one space on both sides."""
    if not isinstance(citation,str) or not isinstance(evidence,str):
        return False
    wanted=" ".join(citation.split())
    return bool(wanted) and any(wanted in " ".join(text.split()) for text in quotable(evidence))


REFUSED_ANSWER="governor answer refused"
FAILED="governor invocation failed"


def no_ruling(action,diagnostic):
    """The result of a case that got no ruling. A provider that did not answer and an answer the process refused are
    two reasons: the first is asked again when the provider is back, the second names the check that refused it."""
    result=dict(route="owner",action=action,reason=FAILED)
    if diagnostic:
        result["diagnostic"]=diagnostic
        if diagnostic.get("refused"):
            result.update(reason=REFUSED_ANSWER+": "+diagnostic["refused"],refused=diagnostic["refused"])
            if diagnostic.get("reasked"):
                result["reasked"]=True
    return result


def criterion_free(packet):
    return str(packet.get("action","")).startswith("stop/")


def proposed_route(packet,ruling,target=DEFAULT_TARGET):
    validate_packet(packet)
    for field in packet:
        if not packet.get(field) or ruling.get(field) != packet[field]:
            raise Refused("governor packet mismatch: " + field)
    if (
        ruling.get("actor") != target["harness"]+"-governor"
        or ruling.get("model") != target["model"]
    ):
        raise Refused("unapproved governor identity")
    if packet.get("category") == "product":
        return {"route": "backlog-question", "action": packet["action"]}
    risk = packet["risk"]
    if risk=="unknown":
        citation = ruling.get("impactEvidence")
        risk = ruling.get("impact")
        if not quoted(citation,packet["evidence"]):
            risk = "unknown"
    # A correction within the approved scope is the cautious answer to a delivery gate: its impact needs no owner (the
    # process takes that route itself when no ruling comes), so a ruling that chooses it stands whatever impact it names.
    corrects=(packet["action"].startswith("delivery-gate/") and ruling.get("choice")=="correct-within-approved-scope"
              and risk in ("high","critical"))
    if (risk not in ("low","medium") and not corrects) or ruling.get("indeterminate") is not False:
        if packet["risk"]=="unknown":
            reason = "implementation risk "+risk if risk in ("high","critical") else "the evidence did not settle the implementation choice or its impact"
            return {"route":"owner","action":packet["action"],"reason":reason}
        return {"route": "owner", "action": packet["action"]}
    choice = ruling.get("choice")
    if choice not in packet["options"]:
        raise Refused("governor selected an unknown option")
    criterion = ruling.get("criterion")
    actor = ruling.get("nextActor")
    closure = ruling.get("closure")
    # A stop is work that stopped, often for a reason no criterion speaks of (a held delivery gate): its ruling may
    # name no criterion. Every other case is about one.
    unnamed=criterion is None and criterion_free(packet)
    lacking=[name for name,absent in (("criterion",criterion not in packet["criteria"] and not unnamed),("nextActor",actor not in packet["nextActors"]),
                                      ("closure",not isinstance(closure, str) or not closure.strip())) if absent]
    if lacking:
        raise Refused("governor ruling lacks an assigned criterion, next actor or closure condition: "+", ".join(lacking))
    citation = ruling.get("decidingEvidence",packet["evidence"])
    if not quoted(citation,packet["evidence"]):
        raise Refused("governor deciding evidence must quote the authenticated case")
    route="implement"
    if packet.get("conditional"):
        if choice!="measure-"+packet["conditional"]["check"]:
            raise Refused("conditional choice requires the registered check")
        route="measure"
    return {"route": route, "choice": choice, "action": packet["action"],
            "criterion": criterion, "evidence": citation, "nextActor": actor, "closure": closure}


def validate_packet(packet):
    if (not isinstance(packet,dict) or not isinstance(packet.get("action"),str) or not packet["action"].strip()
            or packet.get("category") not in {"implementation","product"}):
        raise Refused("invalid governor case identity or category")
    evidence = packet.get("evidence")
    if (not isinstance(evidence, str) or not evidence
            or hashlib.sha256(evidence.encode()).hexdigest() != packet.get("measurement")):
        raise Refused("governor measurement does not identify the supplied evidence")
    for field in ("criteria", "options", "nextActors"):
        values = packet.get(field)
        if not isinstance(values, list) or not values or not all(isinstance(v,str) and v.strip() for v in values):
            raise Refused("invalid governor packet field: " + field)
    if not CASE_FIELDS<=set(packet)<=CASE_FIELDS|{"conditional"}:
        raise Refused("unknown or missing governor packet field")
    if "conditional" in packet:
        spec=packet["conditional"]
        if (not isinstance(spec,dict) or set(spec)!={"check","subject","branches"} or spec["check"]!="nested-signal-exit"
                or not isinstance(spec["subject"],str) or not re.fullmatch(r"[0-9a-f]{64}",spec["subject"])
                or not isinstance(spec["branches"],dict) or set(spec["branches"])!={"pass","fail"}
                or not all(isinstance(branch,str) for branch in spec["branches"].values())
                or len(set(packet["options"]))!=3
                or set(packet["options"])!={"measure-"+spec["check"],*spec["branches"].values()}):
            raise Refused("invalid registered conditional choices")


def read_verdict(transcript,*,classify=False,native=False):
    answers = []
    completed = 0
    for line in transcript.splitlines():
        event = json.loads(line)
        kind = event.get("type")
        if kind in {"item.started", "item.completed"}:
            item = event["item"]
            if item.get("type") not in {"agent_message", "reasoning"}:
                raise Refused("governor used a tool outside the supplied evidence")
            if kind == "item.completed" and item["type"] == "agent_message":
                answers.append(item["text"])
        elif kind == "turn.completed":
            completed += 1
            if event.get("usage", {}).get("output_tokens", 0) <= 0:
                raise Refused("no governor inference recorded")
        elif kind not in {"thread.started", "turn.started"}:
            raise Refused("governor invocation did not complete cleanly")
    if len(answers) != 1 or completed != 1:
        raise Refused("governor must complete one measured decision")
    return json.loads(answers[0]) if native else decision_fields(answers[0],classify)


def decision_fields(text,classify):
    decision = json.loads(text)
    required = {"choice","criterion","nextActor","closure","indeterminate","decidingEvidence"}
    if classify:
        required.update({"impact","impactEvidence"})
    if not isinstance(decision,dict) or set(decision)!=required:
        raise Refused("unexpected governor answer shape")
    return decision


def unfenced(text):
    """A provider's one JSON answer without the code fence a model without an output schema puts around it."""
    fenced=re.fullmatch(r"\s*```(?:json)?[ \t]*\n(.*?)\n```\s*",text,re.DOTALL)
    return fenced[1] if fenced else text


def provider_verdict(transcript,target,classify,*,native=False):
    events=[json.loads(line) for line in transcript.splitlines()]
    if any(not isinstance(e,dict) or not isinstance(e.get("type"),str) for e in events):
        raise Refused("invalid Governor provider event")
    kinds=[event["type"] for event in events]
    if not events or kinds[-1]!="result" or kinds.count("result")!=1:
        raise Refused("missing completed Governor decision")
    result=events[-1]
    if target["harness"]=="claude":
        messages=[e.get("message") for e in events if e["type"]=="assistant"]
        if (any(k not in {"system","assistant","rate_limit_event","result"} for k in kinds) or result.get("is_error") is not False
                or result.get("num_turns")!=1 or result.get("usage",{}).get("output_tokens",0)<=0
                or not messages or any(not isinstance(m,dict) or m.get("model")!=target["model"]
                                       or not isinstance(m.get("content"),list) for m in messages)):
            raise Refused("Claude Governor decision lacks one measured assigned model turn")
        blocks=[block for message in messages for block in message["content"]]
        if any(b["type"] not in {"text","thinking","redacted_thinking"} for b in blocks):
            raise Refused("Claude Governor used a tool")
        answers=[b["text"] for b in blocks if b["type"]=="text"]
    else:
        turns=[e.get("data") for e in events if e["type"]=="assistant.message"]
        if (result.get("exitCode")!=0 or result.get("usage",{}).get("totalApiDurationMs",0)<=0
                or kinds.count("assistant.turn_start")!=1 or kinds.count("assistant.turn_end")!=1
                or any(k.startswith(("tool.","subagent.","permission.")) for k in kinds)
                or any(not isinstance(m,dict) or m.get("model")!=target["model"] or m.get("toolRequests") for m in turns)):
            raise Refused("Copilot Governor decision lacks one tool-free assigned model turn")
        answers=[m["content"] for m in turns if m.get("phase")=="final_answer"]
    if len(answers)!=1:
        raise Refused("Governor must return a single answer")
    answer=unfenced(answers[0])
    return json.loads(answer) if native else decision_fields(answer,classify)


def record_session_hint(transcript,harness="codex"):
    if isinstance(transcript,bytes):
        transcript=transcript.decode("utf-8",errors="replace")
    sessions=set()
    for line in (transcript or "").splitlines():
        try:
            event=json.loads(line)
        except ValueError:
            continue
        if not isinstance(event,dict):
            continue
        session=None
        if harness=="codex" and event.get("type")=="thread.started":
            session=event.get("thread_id")
        elif harness=="claude" and (event.get("type"),event.get("subtype"))==("system","init"):
            session=event.get("session_id")
        elif harness=="copilot" and event.get("type")=="session.start" and isinstance(event.get("data"),dict):
            session=event["data"].get("sessionId")
        if isinstance(session,str):
            sessions.add(session)
    if len(sessions)==1:
        ledger=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/agent_logs.py"))
        ledger["update_hint"](harness,sessions.pop(),dict(role=harness+"-governor"))


ANSWER_CHECKS=("governor ruling lacks","governor selected an unknown option","governor deciding evidence must quote",
               "conditional choice requires","unexpected governor answer shape","Governor must return a single answer")


def asked_again(packet,error,choices):
    """What the Governor is told when its answer was refused by a check on the answer itself, or None when the
    refusal was about something a second answer cannot change (the case, the provider's identity, a tool it used)."""
    if isinstance(error,Refused) and not str(error).startswith(ANSWER_CHECKS):
        return None
    why=str(error) if isinstance(error,Refused) else "the answer was not one JSON object"
    return ("\nYour answer to this case was refused by the process: "+why+". Answer the same case once more as one JSON "
            "object with every field of the schema. When indeterminate is false, choice is exactly one of "
            +json.dumps(choices)+", criterion is copied exactly from "+json.dumps(packet["criteria"])
            +(" or is null when the stop is about no criterion" if criterion_free(packet) else " and never null")+", nextActor is exactly one of "+json.dumps(packet["nextActors"])+" (who acts next on your "
            "ruling), closure is a sentence that is not empty, and decidingEvidence is one sentence copied from the "
            "evidence. When the evidence cannot decide, set indeterminate to true.")


def invoke(packet, cwd, authority, key, *, target=DEFAULT_TARGET,run=subprocess.run,timeout=120):
    validate_packet(packet)
    classify = packet["risk"]=="unknown"
    filename = "governor-impact-answer.schema.json" if classify else "governor-answer.schema.json"
    schema = Path(__file__).resolve().parents[1]/"policy"/filename
    contract=json.loads(schema.read_bytes())
    choices=["measure-"+packet["conditional"]["check"]] if packet.get("conditional") else packet["options"]
    for field,values in (("choice",choices),("criterion",packet["criteria"]),("nextActor",packet["nextActors"])):
        contract["properties"][field]["enum"]=[*values,None]
    guides = schema.parents[1]/"guide"
    context = "\n".join((guides/(name+".md")).read_text() for name in ("herdr","governor"))
    prompt = (context + "\nYou are the governor in this invocation. Use only the following case's evidence "
              "and options to decide the written criterion. Return one decision. If the evidence cannot "
              "decide, set indeterminate. Do not use tools.\n" + json.dumps(packet))
    answers=[]
    def answered(asked):
        answer=provider_answer(cwd,target,asked,contract,run=run,timeout=timeout,classify=classify,heard=answers)
        ruling = {**packet, **answer, "actor":target["harness"]+"-governor", "model":target["model"]}
        return ruling,proposed_route(packet,ruling,target)
    try:
        ruling,route=answered(prompt)
    except (Refused,json.JSONDecodeError) as error:
        error.answers=answers
        # The provider answered and the answer was refused: it is asked once more in this same turn, told which check
        # refused it and what that field must hold. A second refusal says that it was asked again.
        again=asked_again(packet,error,choices)
        if not again:
            raise
        try:
            ruling,route=answered(prompt+again)
        except (Refused,json.JSONDecodeError) as second:
            second.reasked,second.answers=True,answers
            raise
    if route["route"]=="measure":
        ruling["observation"]=measure(packet["conditional"]["subject"])
    signature = authority.sign(ruling, key)
    result = disposition(packet, ruling, signature, authority, "verified-executor",target)
    return {"ruling": ruling, "signature": signature, "result": result, "answers": answers}


ANSWER_LIMIT=16000


def answer_text(transcript,harness):
    """What the provider wrote as its answer, as it wrote it, for the case record: the text of its messages, or the end
    of its output when that cannot be read. Never more than ANSWER_LIMIT characters."""
    found=[]
    try:
        for line in str(transcript or "").splitlines():
            event=json.loads(line)
            if harness=="claude" and event.get("type")=="assistant":
                found+=[block.get("text","") for block in event["message"]["content"] if block.get("type")=="text"]
            elif harness=="copilot" and event.get("type")=="assistant.message":
                found.append(str(event["data"].get("content") or ""))
            elif harness=="codex" and event.get("type")=="item.completed" and event["item"].get("type")=="agent_message":
                found.append(str(event["item"].get("text") or ""))
    except (ValueError,KeyError,TypeError,AttributeError):
        found=[]
    text="\n".join(found) if found else str(transcript or "")[-ANSWER_LIMIT:]
    return text[:ANSWER_LIMIT]


def keep_answers(artifact,packet,answers,refused=None):
    """Write what the provider answered on this case beside its private record, accepted or refused, so a refusal can
    be read back. Returns the file's name, or None when there was no answer or it could not be written."""
    if not answers:
        return None
    kept=artifact.with_name(artifact.name+".answers.json")
    try:
        with tempfile.NamedTemporaryFile("w",dir=artifact.parent,delete=False) as out:
            json.dump(dict(case=packet["action"],issue=packet["issue"],answers=[str(text)[:ANSWER_LIMIT] for text in answers[:4]],
                           refused=refused),out)
        os.replace(out.name,kept)
    except OSError:
        return None
    return kept.name


def provider_answer(cwd,target,prompt,contract,*,run=subprocess.run,timeout=120,classify=False,native=False,heard=None):
    argv = ["codex", "--no-daemon", "exec", "--ignore-user-config", "--ephemeral",
            "--skip-git-repo-check", "--sandbox", "read-only", "--model", target["model"],
            "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "apps",
            "--disable", "plugins", "--disable", "multi_agent", "-c", 'web_search="disabled"',
            "--json"]
    harness=target["harness"]
    env=dict(os.environ,PROCESS_ROLE=harness+"-governor")
    if harness=="claude":
        from .worker_identity import session_variables
        env.update(session_variables(harness))
        from .hosted_worker import claude_binary
        argv=[claude_binary(env),"-p","--tools","","--disable-slash-commands","--setting-sources","",
              "--settings",'{"disableAllHooks":true}',"--system-prompt","Decide from the supplied evidence only.",
              "--no-session-persistence","--strict-mcp-config",
              "--mcp-config",'{"mcpServers":{}}',"--output-format","stream-json","--verbose","--max-turns","1",
              "--model",target["model"]]
    elif harness=="copilot":
        env["COPILOT_HOME"]=str(Path(cwd)/"copilot")
        argv=["copilot","--no-auto-update","--disable-builtin-mcps","--no-custom-instructions","--no-ask-user",
              "--available-tools","--output-format","json","--model",target["model"]]
    elif harness!="codex":
        raise Refused("unregistered Governor harness")
    if harness!="codex":
        prompt+="\nReturn a single JSON object conforming to this schema:\n"+json.dumps(contract)
    try:
        if harness=="codex":
            with tempfile.NamedTemporaryFile(mode="w",dir=cwd,suffix=".schema.json") as case_schema:
                json.dump(contract,case_schema)
                case_schema.flush()
                reply=run([*argv,"--output-schema",case_schema.name,"-"],cwd=cwd,input=prompt,capture_output=True,
                          text=True,timeout=timeout,check=True,env=env)
        else:
            reply=run(argv,cwd=cwd,input=prompt,capture_output=True,text=True,timeout=timeout,check=True,env=env)
    except (subprocess.TimeoutExpired,subprocess.CalledProcessError) as error:
        record_session_hint(error.stdout,harness)
        raise
    record_session_hint(reply.stdout,harness)
    if heard is not None:
        heard.append(answer_text(reply.stdout,harness))
    if harness=="codex":
        return read_verdict(reply.stdout,classify=classify,native=native)
    return provider_verdict(reply.stdout,target,classify,native=native)


def decide_case(store, machine, epoch, packet, authority, evidence_dir, evaluate, *, target=DEFAULT_TARGET, successor=None, retry=False):
    """Use a preauthenticated case. Journal identifiers only. A private signed record carries the ruling."""
    validate_packet(packet)
    digest = hashlib.sha256(canonical(packet)).hexdigest()
    folder = Path(evidence_dir)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise Refused("private governor evidence directory required")
    artifact = folder / digest
    with (folder/(digest+".lock")).open("a+b") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            _,state = store.read()
            if not state or state["project"]!=packet["project"] or (state.get("owner") or {}).get("machine")!=machine:
                raise Refused("governor case belongs to another broker")
            check_epoch(state,epoch)
            return {"route":"await-evidence","receipt":state.get("governorCases",{}).get(digest)}
        return settle_case(store,machine,epoch,packet,authority,artifact,evaluate,target,successor=successor,retry=retry)


def settle_case(store,machine,epoch,packet,authority,artifact,evaluate,target,*,successor=None,retry=False):
    digest = artifact.name
    diagnostic=None
    for _ in range(8):
        reopened=False
        base, state = store.read()
        if (not state or state["project"] != packet["project"] or
                (state.get("owner") or {}).get("machine") != machine):
            raise Refused("governor case belongs to another broker")
        check_epoch(state, epoch)
        from .dispatch import worker_task
        worker = packet["action"].removeprefix("implementation/") if packet["action"].startswith("implementation/") else None
        task = worker_task(state, packet["issue"], successor or worker)
        adopted = not task and packet["action"].startswith("stop/pr/") and str(packet["issue"]) in state.get("migrationInventory",{})
        if adopted:
            # The process's own case about an existing pull request it parked: the case carries that work's criteria.
            task = dict(criteria=packet["criteria"],active=None,stage="owner-decision")
        if successor:
            reservation=state.get("governorCases",{}).get(digest)
            current=state["actions"].get(successor,{})
            if (task.get("active")!=successor or current.get("status")!="acknowledged"
                    or current.get("issue")!=packet["issue"] or current.get("epoch")!=epoch
                    or not reservation or state["actions"][reservation].get("workerReceipt")!=worker):
                raise Refused("successor must own the active grant for the reserved Governor case")
        if not task or not set(packet["criteria"]) <= set(task["criteria"]):
            raise Refused("governor packet exceeds registered criteria")
        if packet["category"] == "product":
            return {"route":"backlog-question", "action":packet["action"]}
        if packet["risk"] not in {"low","medium","high","critical","unknown"}:
            return {"route":"owner", "action":packet["action"]}
        cases = state.setdefault("governorCases", {})
        if digest in cases:
            action_id = cases[digest]
            target=state["actions"][action_id].get("assignedAgent",DEFAULT_TARGET)
            if not artifact.is_file():
                rec = state["actions"][action_id]
                if rec.get("evidence"):
                    raise Refused("missing settled governor evidence")
                if rec.get("disposition") == "referred-to-owner":
                    if not (retry and rec.get("failure")=="governor-invocation" and not (rec.get("diagnostic") or {}).get("refused")):
                        return no_ruling(packet["action"],rec.get("diagnostic"))
                    # A provider that did not answer is asked again as the same case: its one action keeps the number of
                    # tries and the last failure, and no action is added for each try.
                    reopened=True
                # The prior executor released its lock without leaving a signed ruling.
            if not reopened:
                break
        if packet["action"].startswith("implementation/") and packet["action"]!="implementation/"+str(task.get("active")):
            raise Refused("implementation case no longer belongs to the assigned worker")
        repair_worker = worker if state["actions"].get(worker, {}).get("repairPr") else None
        if reopened:
            before=dict(state["actions"][action_id])
            try:
                action=reopen(state,action_id,epoch,repair_worker=repair_worker,process_case=bool(adopted))
            except Refused as error:
                if str(error)!="prior delivery needs reconciliation":
                    raise
                # Another case of the Task is still open: its settlement comes first, and this one is tried when it has.
                # Said once for each pair; after 30 minutes the wait-fault check lists it (wait_faults.unsettled_faults).
                blocking=blocking_case(state,action_id)
                if (packet["issue"],blocking) not in TOLD:
                    TOLD.add((packet["issue"],blocking))
                    print(f"Governor case for Task #{packet['issue']} waits for its earlier case {blocking} to settle",
                          file=sys.stderr,flush=True)
                return dict(route="await-evidence",issue=packet["issue"],receipt=action_id)
            action.update(attempts=before.get("attempts",1)+1,lastDiagnostic=before.get("diagnostic"))
        else:
            measurement_key = str(packet["issue"]) + "/" + packet["measurement"]
            measurements = state.setdefault("governorMeasurements", {})
            if measurement_key in measurements:
                raise Refused("existing governor case already owns this measurement")
            action = reserve(state, packet["issue"], "governor", digest, epoch, new_governor_measurement=True,
                             repair_worker=repair_worker, process_case=bool(adopted))
        action["assignedAgent"]={key:target[key] for key in ("harness","model")}
        if packet["action"].startswith("implementation/"):
            action["workerReceipt"]=task["active"]
        if packet.get("conditional"):
            stage=task["stage"]
            action["conditionalTask"]=dict(stage=stage,active=task["active"],plan=task.get("approvedPlan"),
                artifact=task.get("artifact"),turns=turns_used(state,f"{packet['issue']}/{stage}"))
        if not reopened:
            action_id = action["id"]
            cases[digest] = action_id
            measurements[measurement_key] = action_id
        try:
            store.append(base, state)
        except Conflict:
            continue
        try:
            record = evaluate(packet)
            keep_answers(artifact,packet,record.pop("answers",None))
            disposition(packet, record["ruling"], record["signature"], authority, "verified-executor",target)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            diagnostic=invocation_failure(error)
            kept=keep_answers(artifact,packet,getattr(error,"answers",None),diagnostic.get("refused"))
            if kept:
                diagnostic["answers"]=kept
            say_failure(packet,diagnostic)
            record = None
        if record is not None:
            with tempfile.NamedTemporaryFile("w",dir=artifact.parent,delete=False) as out:
                json.dump(record,out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(out.name,artifact)
        break
    else:
        raise Conflict("governor case reservation busy")
    if artifact.is_file():
        record = json.loads(artifact.read_text())
        result = disposition(packet,record["ruling"],record["signature"],authority,"verified-executor",target)
    else:
        result = no_ruling(packet["action"],diagnostic)
    for _ in range(8):
        base,state = store.read()
        check_epoch(state,epoch)
        item = state["actions"][action_id]
        if item["status"] == "settled":
            if item.get("evidence") != (hashlib.sha256(artifact.read_bytes()).hexdigest() if artifact.is_file() else None):
                raise Refused("governor receipt differs from recorded evidence")
            return result
        if artifact.is_file():
            acknowledge(state,action_id,epoch,"governor-executor")
            settle(state,action_id,epoch,"approved" if result["route"]=="implement" else "referred-to-owner")
            item["evidence"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
            if result.get("outcome"):
                item["conditionalActor"]=result["nextActor"]
        else:
            item.update(status="settled", disposition="referred-to-owner", failure="governor-invocation")
            if diagnostic:
                item["diagnostic"]=diagnostic
        try:
            store.append(base,state)
        except Conflict:
            continue
        return result
    raise Conflict("governor ruling awaits journal reconciliation")
