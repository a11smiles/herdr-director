"""Run the registered project's start command against the authenticated plan and task revision."""
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile

from .dispatch import Refused
from .config import registered_program
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .task_completion import task_status
from .train_source import git


def start_task(binding,state,issue,source,plans,storage,fence,*,current_status=task_status):
    task = state["tasks"][str(issue)]
    history = state["stages"].get(f"{issue}/plan",[])
    review = state["actions"][history[-1]] if history else {}
    digest = task.get("approvedPlan")
    recovery=state.get("planHistoryDecisions",{}).get(task.get("adoptedPlan"),{})
    adopted=(not history and recovery.get("issue")==issue and recovery.get("retain")==digest
             and recovery.get("criteria")==task["criteria"])
    reviewed=(review.get("stage")=="plan" and review.get("issue")==issue and review.get("status")=="settled"
              and review.get("disposition")=="approved" and review.get("plan")==digest)
    if not digest or task.get("active") or task["stage"]!="development" or not (adopted or reviewed):
        raise Refused("task start requires the current authenticated plan approval")
    receipt=recovery["history"] if adopted else review["id"]
    text = read_plan(plans,digest).decode()
    with review_checkout(binding) as trusted,tempfile.TemporaryDirectory() as scratch:
        root = Path(trusted["root"])
        scripts = trusted["project"]["scripts"]
        command = [registered_program(trusted, "startTask")]
        if scripts["startTask"] == "@process":
            command.append("--start-task")
        head = source["revision"]
        git(root,"fetch","--no-tags","--",source["repository"],head)
        tree = Path(scratch)/"task"
        request = dict(program=str(registered_program(trusted, "planRecord")),root=str(root),tree=str(tree),issue=issue,head=head,
                       criteria=task["criteria"],text=text,digest=digest,settledAt=review.get("settledAt"),receipt=receipt)
        if adopted:
            request["adoptedHistory"]=receipt
        request["reviewer"]=review.get("assignedAgent",{}).get("harness","codex")
        if task.get("scopeDecision"):
            request["scopeDecision"]=task["scopeDecisions"][task["scopeDecision"]]
        from .scope_amendment import carried
        earlier=carried(state,issue)
        if earlier:
            # Files approved turns already changed beyond an earlier plan: the start gate counts them as planned.
            request["carried"]=earlier
        prepared = subprocess.run([sys.executable,"-I","-B",Path(__file__).with_name("native_plan_record.py")],
                                  input=json.dumps(request),text=True,capture_output=True,timeout=300)
        if prepared.returncode:
            if prepared.returncode==2:
                try:
                    reason=json.loads(prepared.stdout)["refusal"]
                except (ValueError,KeyError):
                    reason=None
                if reason:
                    raise Refused(reason)
            log=save_bytes(storage,(prepared.stdout+"\n"+prepared.stderr).encode())
            raise Refused(f"project plan record preparation requires readback (exit {prepared.returncode}, log {log})")
        branch=json.loads(prepared.stdout)["branch"]
        fence()
        result = subprocess.run([*command,str(issue)],cwd=tree,capture_output=True,stdin=subprocess.DEVNULL,
                                env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),timeout=300)
        log = save_bytes(storage,result.stdout+b"\n"+result.stderr)
        if result.returncode:
            raise Refused(f"project start command refused Task {issue} (exit {result.returncode}, log {log})")
        status = current_status(trusted,issue)
        if status not in trusted["project"]["tracker"]["openStatuses"]:
            raise Refused("project task-start status readback does not permit development")
        return dict(plan=digest,receipt=receipt,head=head,branch=branch,status=status,log=log)
