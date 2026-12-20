"""Prepare a registered project's native plan record in an isolated interpreter."""
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import re
import runpy
import subprocess
import sys


class CriteriaChanged(ValueError):
    """The Task's written criteria on the tracker differ from those its approved plan was reviewed against. `criteria`
    is what the tracker has now, so that the process can send the Task back to its plan with the difference."""

    def __init__(self,criteria):
        super().__init__("the Task criteria changed after plan approval")
        self.criteria=criteria


def same_criteria(recorded,found):
    """Whether two lists of criterion texts say the same thing: their whitespace and a number the process put in
    front of a criterion are not part of what was written, so numbering or re-wrapping a criterion is no change."""
    def plain(text):
        return re.sub(r"^\d+[.)]\s+",""," ".join(str(text).split()))
    return [plain(text) for text in recorded]==[plain(text) for text in found]


def adopted_scope_digest(record):
    scope={key:record[key] for key in ("issue","branch","criteria","versions","approved")}
    return hashlib.sha256(json.dumps(scope,sort_keys=True,separators=(",",":"),ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def check_adopted_history(record,request):
    approval=record.get("approved")
    if adopted_scope_digest(record)!=request["adoptedHistory"] or (approval or {}).get("sha256")!=request["digest"]:
        raise ValueError("checked-out history differs from the recorded recovery decision")


def check_existing_approval(native,request,record,criteria,body):
    """Refuse an unresolved successor or a changed scope that lacks its recorded decision; record an approved one."""
    approval=record["approved"]
    if approval["version"]!=len(record["versions"]):
        if "require_current_approval" not in native or approval["sha256"]!=request["digest"]:
            raise ValueError("existing rejected or unresolved successor requires a recorded recovery decision")
        native["require_current_approval"](Path(request["root"]),request["issue"],record,body)
    if approval["sha256"]!=request["digest"]:
        decision=request.get("scopeDecision") or {}
        if (decision.get("approved")!=approval["sha256"] or decision.get("criteria")!=request["criteria"]
                or sorted(native["scope_paths"](request["text"]))!=decision.get("resources",{}).get("files")):
            raise ValueError("successor needs the recorded decision for its previous approval and current scope")
        record.setdefault("scopeDecisions",[]).append(dict(decision,priorCriteria=record["criteria"],
                                                           receipt=request["receipt"],successor=request["digest"]))
        record["criteria"]=[dict(number=k,text=text) for k,text in criteria]


def import_approval(native,path,record,request):
    """Record the authenticated plan review as the approval of a new version."""
    version = native["new_version"](record,request["text"])
    at = request["settledAt"]
    at = datetime.fromtimestamp(at,timezone.utc).isoformat() if at is not None else native["utc_now"]()
    native["record_review"](str(path),record,version,dict(result="approved",reviewer=request.get("reviewer","codex"),
                            reviewerVersion="unrecorded",at=at,receipt=request["receipt"],
                            text="Approval imported from the authenticated plan review receipt."))


def record_carried(record,request):
    """Record the files approved turns of this Task changed beyond an earlier plan: the start gate counts them as
    planned. True when the record changed and must be written."""
    carried = request.get("carried")
    # The list is the journal's and nobody else's: one that came with the branch's record is dropped, always. So is
    # the mark of a start that resumes delivered work under a successor plan: only the process says so.
    forged = record.pop("carriedScope",None) is not None
    resumed = bool(request.get("resumed"))
    if resumed != (record.pop("resumedStart",None) is not None):
        forged = True
    if resumed:
        record["resumedStart"] = dict(receipt=request["receipt"],
                                      reason="work delivered under an earlier plan is on the branch; the start does not judge it")
    if not carried:
        return forged or resumed
    if not isinstance(carried,list) or not all(isinstance(name,str) and name for name in carried):
        raise ValueError("carried scope must list file paths")
    record["carriedScope"] = dict(files=sorted(set(carried)),receipt=request["receipt"],
                                  reason="changed by approved turns of this Task beyond an earlier plan")
    return True


def prepare(request):
    return prepared(request)[0]


def prepared(request):
    """(the Task's branch, the files of delivered work the successor plan leaves out) once its record is ready."""
    root = Path(request["root"])
    tree = Path(request["tree"])
    issue = request["issue"]
    native = runpy.run_path(request["program"])
    title, body = native["fetch_issue"](root,issue)
    criteria = native["parse_criteria"](issue,body)
    if not same_criteria(request["criteria"],[line for _,line in criteria]):
        raise CriteriaChanged([line for _,line in criteria])
    branch = native["issue_slug"](issue,title,body)
    subprocess.run(["git","-c","core.hooksPath=/dev/null","-C",root,"worktree","add","-b",branch,
                    tree,request["head"]],check=True,capture_output=True,timeout=300)
    path = Path(native["record_path"](str(tree),issue,title,body))
    if not path.resolve().is_relative_to(tree.resolve()) or path.is_symlink():
        raise ValueError("native plan record escaped its disposable worktree")
    record = native["load_valid_record"](str(path),issue,branch) or native["new_record"](issue,branch,criteria)
    if request.get("adoptedHistory"):
        check_adopted_history(record,request)
    if record.get("approved"):
        check_existing_approval(native,request,record,criteria,body)
    native["check_plan"](issue,request["text"],body,record)
    carried = record_carried(record,request)
    if (record.get("approved") or {}).get("sha256") != request["digest"]:
        import_approval(native,path,record,request)
    elif carried:
        native["write_record"](str(path),record)
    return branch,owed_removals(native,tree,path,record,request)


def owed_removals(native,tree,path,record,request):
    """The files of the delivered work that lie outside the successor plan's scope: the correction the developer owes."""
    if not request.get("resumed"):
        return []
    diff = native["task_diff"](str(tree),native["record_relative"](str(tree),str(path)))
    return native["scope_outside"](record,diff,str(tree),True)[1] if not diff.empty() else []


def check_record_blob(request,tree):
    path = tree/request["record"]
    if (path.is_symlink() or not path.resolve(strict=True).is_relative_to(tree.resolve())
            or hashlib.sha256(path.read_bytes()).hexdigest() != request["sha256"]):
        raise ValueError("existing plan record differs from the inspected blob")
    return path


def conformance_prompt(native,request,record,body,version,diff,result):
    """Attach the conformance review prompt and turn state for a requested review."""
    number = request["issue"]
    plan = record["versions"][version-1]["text"]
    criteria = native["parse_criteria"](number,body)
    result["prompt"] = native["CONFORM_PROMPT"] % dict(version=version,plan=plan,
        criteria="\n".join("%d. %s" % pair for pair in criteria),diff=diff.text())
    result["turns"] = native["review_count"](record,"conform")
    result["stopped"] = native["conformance_stopped"](record,version)


def measure_gates(native,request,tree,record,body,result):
    """Run the approval, scope and conformance gates in order, recording how far the Task got."""
    number = request["issue"]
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
            conformance_prompt(native,request,record,body,version,diff,result)
        native["require_conformance"](number,record,diff)
    result.update(scope=True,conforms=True)


def verify_existing(request):
    """Evaluate the project's read-only native gates on a pinned existing Task diff."""
    native = runpy.run_path(request["program"])
    tree = Path(request["tree"])
    path = check_record_blob(request,tree)
    number = request["issue"]
    title, body = native["fetch_issue"](Path(request["root"]),number)
    branch = native["issue_slug"](number,title,body)
    record = native["load_valid_record"](str(path),number,branch)
    result = dict(approved=False,scope=False,conforms=False)
    try:
        measure_gates(native,request,tree,record,body,result)
    except native["Refused"] as error:
        if error.code != 2:
            raise ValueError("native migration measurement unavailable") from error
    return result


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        print(json.dumps(verify_existing(request) if request.get("operation")=="verify-existing"
                         else dict(zip(("branch","remove"),prepared(request)))))
    except ValueError as error:
        print(json.dumps(dict({"refusal":str(error)},**(dict(changedCriteria=error.criteria) if isinstance(error,CriteriaChanged) else {}))))
        sys.exit(2)
