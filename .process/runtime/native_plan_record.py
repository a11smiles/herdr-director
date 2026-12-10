"""Prepare a registered project's native plan record in an isolated interpreter."""
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import runpy
import subprocess
import sys


def prepare(request):
    root = Path(request["root"])
    tree = Path(request["tree"])
    issue = request["issue"]
    native = runpy.run_path(request["program"])
    title, body = native["fetch_issue"](root,issue)
    criteria = native["parse_criteria"](issue,body)
    if [line for _,line in criteria] != request["criteria"]:
        raise ValueError("the Task criteria changed after plan approval")
    branch = native["issue_slug"](issue,title,body)
    subprocess.run(["git","-c","core.hooksPath=/dev/null","-C",root,"worktree","add","-b",branch,
                    tree,request["head"]],check=True,capture_output=True,timeout=300)
    path = Path(native["record_path"](str(tree),issue,title,body))
    if not path.resolve().is_relative_to(tree.resolve()) or path.is_symlink():
        raise ValueError("native plan record escaped its disposable worktree")
    record = native["load_valid_record"](str(path),issue,branch) or native["new_record"](issue,branch,criteria)
    approval=record.get("approved")
    if request.get("adoptedHistory"):
        scope={key:record[key] for key in ("issue","branch","criteria","versions","approved")}
        digest=hashlib.sha256(json.dumps(scope,sort_keys=True,separators=(",",":"),ensure_ascii=False,
                                         allow_nan=False).encode()).hexdigest()
        if digest!=request["adoptedHistory"] or (approval or {}).get("sha256")!=request["digest"]:
            raise ValueError("checked-out history differs from the recorded recovery decision")
    if approval:
        if approval["version"]!=len(record["versions"]):
            if "require_current_approval" not in native or approval["sha256"]!=request["digest"]:
                raise ValueError("existing rejected or unresolved successor requires a recorded recovery decision")
            native["require_current_approval"](root,issue,record,body)
        if approval["sha256"]!=request["digest"]:
            decision=request.get("scopeDecision") or {}
            if (decision.get("approved")!=approval["sha256"] or decision.get("criteria")!=request["criteria"]
                    or sorted(native["scope_paths"](request["text"]))!=decision.get("resources",{}).get("files")):
                raise ValueError("successor needs the recorded decision for its previous approval and current scope")
            record.setdefault("scopeDecisions",[]).append(dict(decision,priorCriteria=record["criteria"],
                                                               receipt=request["receipt"],successor=request["digest"]))
            record["criteria"]=[dict(number=k,text=text) for k,text in criteria]
    native["check_plan"](issue,request["text"],body,record)
    if (record.get("approved") or {}).get("sha256") != request["digest"]:
        version = native["new_version"](record,request["text"])
        at = request["settledAt"]
        at = datetime.fromtimestamp(at,timezone.utc).isoformat() if at is not None else native["utc_now"]()
        native["record_review"](str(path),record,version,dict(result="approved",reviewer=request.get("reviewer","codex"),
                                reviewerVersion="unrecorded",at=at,receipt=request["receipt"],
                                text="Approval imported from the authenticated plan review receipt."))
    return branch


def verify_existing(request):
    """Evaluate the project's read-only native gates on a pinned existing Task diff."""
    native = runpy.run_path(request["program"])
    tree = Path(request["tree"])
    path = tree/request["record"]
    if (path.is_symlink() or not path.resolve(strict=True).is_relative_to(tree.resolve())
            or hashlib.sha256(path.read_bytes()).hexdigest() != request["sha256"]):
        raise ValueError("existing plan record differs from the inspected blob")
    number = request["issue"]
    title, body = native["fetch_issue"](Path(request["root"]),number)
    branch = native["issue_slug"](number,title,body)
    record = native["load_valid_record"](str(path),number,branch)
    result = dict(approved=False,scope=False,conforms=False)
    try:
        native["require_branch"](str(tree),record)
        if "require_current_approval" in native:
            native["require_current_approval"](request["root"],number,record,body)
        else:
            native["require_approved"](number,record)
        version = record["approved"]["version"]
        native["check_plan"](number,record["versions"][version-1]["text"],body,record)
        native["require_findings"](number,record)
        result.update(approved=True,version=version,plan=record["approved"]["sha256"])
        if "scope_paths" in native:
            result["files"]=sorted(native["scope_paths"](record["versions"][version-1]["text"]))
        diff = native["task_diff"](str(tree),request["record"])
        result["diff"] = diff.digest
        if not diff.empty():
            native["require_scope"](record,diff)
            result["scope"] = True
            if request.get("review"):
                plan=record["versions"][version-1]["text"]
                criteria=native["parse_criteria"](number,body)
                result["prompt"]=native["CONFORM_PROMPT"] % dict(version=version,plan=plan,
                    criteria="\n".join("%d. %s" % pair for pair in criteria),diff=diff.text())
                result["turns"]=native["review_count"](record,"conform")
                result["stopped"]=native["conformance_stopped"](record,version)
            native["require_conformance"](number,record,diff)
        result.update(scope=True,conforms=True)
    except native["Refused"] as error:
        if error.code != 2:
            raise ValueError("native migration measurement unavailable") from error
    return result


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        print(json.dumps(verify_existing(request) if request.get("operation")=="verify-existing" else {"branch":prepare(request)}))
    except ValueError as error:
        print(json.dumps({"refusal":str(error)}))
        sys.exit(2)
