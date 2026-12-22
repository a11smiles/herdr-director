"""Create a typed Task and its parent link in one GitHub mutation after reserving capacity."""
import hashlib
import re
import json
import secrets
import subprocess
from urllib.parse import quote

from .dispatch import Refused
from .journal import Conflict, turns
from .planning_filing import still_current, verify_current_task
from .requirement_size import requirement_size
from .task_links import owned_state, require_parent_room, requirement_lock
from .tracker import query


TASK_TYPE = """query($owner:String!,$repo:String!,$after:String){viewer{databaseId}
  repository(owner:$owner,name:$repo){id nameWithOwner issueTypes(first:100,after:$after){
  nodes{id name} pageInfo{hasNextPage endCursor}}}}"""
CREATE = """mutation($input:CreateIssueInput!){createIssue(input:$input){issue{number
  parent{number} issueType{name} repository{nameWithOwner}}}}"""


def marked(body, token):
    return "<!-- process-task:" + token + " -->\n\n" + body


def creation_inputs(binding, parent, spec, read=query,*,kind="Task",parent_kind="Requirement"):
    slug = binding["slug"]
    owner, repo = slug.split("/")
    path = "repos/" + slug
    args = ["api", "graphql", "-f", "query=" + TASK_TYPE, "-f", "owner=" + owner, "-f", "repo=" + repo]
    after = []
    seen = set()
    while True:
        reply = read(args + after)
        data = reply["data"]
        repository = data["repository"]
        if reply.get("errors") or repository["nameWithOwner"].casefold() != slug.casefold():
            raise Refused("cannot identify Task issue type on the target repository")
        page = repository["issueTypes"]
        kinds = [row["id"] for row in page["nodes"] if row["name"] == kind]
        if len(kinds) == 1:
            break
        cursor = page["pageInfo"]["endCursor"]
        if kinds or not page["pageInfo"]["hasNextPage"] or not cursor or cursor in seen:
            raise Refused("registered repository has no unique Task issue type")
        seen.add(cursor)
        after = ["-f", "after=" + cursor]
    requirement = read(["api", path + "/issues/" + str(parent)])
    if (requirement["number"] != parent or requirement["state"] != "open" or
            (requirement.get("type") or {}).get("name") != parent_kind):
        raise Refused(f"{kind} creation requires an open {parent_kind}")
    pages = read(["api", "--paginate", "--slurp", path + "/milestones?state=open&per_page=100"])
    milestones = [row["node_id"] for page in pages for row in page if row["title"] == spec["milestone"]]
    if len(milestones) != 1:
        raise Refused("Task milestone must identify one open milestone")
    labels = []
    for label in spec["labels"]:
        found = read(["api", path + "/labels/" + quote(label, safe="")])
        if found["name"] != label:
            raise Refused("Task label changed before creation")
        labels.append(found["node_id"])
    return data["viewer"]["databaseId"], dict(repositoryId=repository["id"], parentIssueId=requirement["node_id"],
                labelIds=labels, issueTypeId=kinds[0], milestoneId=milestones[0], title=spec["title"])


def create_remote(binding, parent, fields, body,*,kind="Task"):
    raw = json.dumps(dict(query=CREATE, variables=dict(input=dict(fields, body=body))))
    response = subprocess.run(["gh", "api", "graphql", "--input", "-"], input=raw,
                              capture_output=True, text=True, timeout=120)
    if response.returncode:
        raise Refused("Task creation needs hosted readback")
    answer = json.loads(response.stdout)
    issue = answer["data"]["createIssue"]["issue"]
    if (answer.get("errors") or issue["parent"]["number"] != parent or issue["issueType"]["name"] != kind
            or issue["repository"]["nameWithOwner"].casefold() != binding["slug"].casefold()):
        raise Refused("Task creation returned an unexpected attachment")


def observed(binding, parent, record, read=query):
    pages = read(["api", "--paginate", "--slurp",
                  f'repos/{binding["slug"]}/issues/{parent}/sub_issues?per_page=100'])
    prefix = marked("", record["token"])
    matches = [row["number"] for page in pages for row in page
               if (row.get("body") or "").startswith(prefix) and row["user"]["id"] == record["author"]
               and (row.get("type") or {}).get("name") == "Task"]
    if len(matches) > 1:
        raise Refused("ambiguous hosted Task creation receipt")
    return matches[0] if matches else None


# Seconds a reserved creation waits for its Task to show on the Requirement before it is sent again. GitHub shows a
# created sub-issue within seconds; a creation still unseen after this long was never made.
RESEND_AFTER = 300
REPEAT_AFTER = 900
_SAID = {}


def say_changed(key, text, *, out=None, clock=None, said=_SAID):
    """Say a waiting line when it changes, and again only after a quarter of an hour: never once every pass."""
    import sys, time
    now = (clock or time.monotonic)()
    last = said.get(key)
    if last and last[0] == text and now-last[1] < REPEAT_AFTER:
        return False
    said[key] = (text, now)
    (out or (lambda line: print(line, file=sys.stderr, flush=True)))(text)
    return True


def overdue(record, now):
    """Whether a reserved creation has gone unseen long enough to be sent again. A reservation made before send
    times were recorded has waited longer than that already."""
    return now-(record.get("sentAt") or 0) >= RESEND_AFTER


def send_again(cfg, store, binding, parent, spec, digest, enabled, prepare, send, observe, clock, out=None):
    """Re-drive a reserved creation whose Task never showed on its Requirement; True when the caller reads again.

    The first send can fail after its reservation is journalled, as when GitHub was unreachable: nothing was
    created, and reading back for it finds nothing however long it is repeated. The same request is sent again
    under the same marker, so a late first creation and this one would show as two and be refused. A reservation
    left by a different request is released, and this request reserves its own."""
    import sys
    key = str(parent)
    tip, state = owned_state(cfg, store, binding, enabled)
    record = state.get("pendingTaskCreates", {}).get(key)
    if not record:
        return True
    if observe(binding, parent, record):
        complete_create(cfg, store, binding, parent, enabled, observe)
        return True
    now = int(clock())
    if not overdue(record, now):
        raise Refused("pending Task creation awaits hosted readback")
    say = out or (lambda line: print(line, file=sys.stderr, flush=True))
    if record["digest"] != digest:
        del state["pendingTaskCreates"][key]
        try:
            store.append(tip, state)
        except Conflict:
            return True
        say(f"Requirement #{parent} Task creation: a reservation for a different Task never showed on GitHub and is released")
        return True
    record.update(sentAt=now, sends=record.get("sends", 1)+1)
    try:
        store.append(tip, state)
    except Conflict:
        return True
    _, fields = prepare(binding, parent, spec)
    say(f"Requirement #{parent} Task creation: its Task never showed on GitHub and is sent again (send {record['sends']})")
    send(binding, parent, fields, marked(spec["body"], record["token"]))
    return True


def complete_create(cfg, store, binding, parent, enabled, observe=observed):
    key = str(parent)
    for _ in turns(store, 12):
        tip, state = owned_state(cfg, store, binding, enabled)
        record = state.get("pendingTaskCreates", {}).get(key)
        if not record:
            return
        number = observe(binding, parent, record)
        if not number:
            raise Refused("pending Task creation awaits hosted readback")
        result = dict(number=number, token=record["token"], parent=parent)
        state.setdefault("createdTasks", {})[record["digest"]] = dict(result, author=record["author"])
        del state["pendingTaskCreates"][key]
        try:
            store.append(tip, state)
            return result
        except Conflict:
            continue
    raise Conflict("Task creation readback needs journal reconciliation")


def gap_valid(gap):
    """Whether `gap` is absent or names the acceptance review and criterion a gap Task is filed for."""
    return gap is None or (isinstance(gap, dict) and set(gap) == {"identity", "criterion"}
                           and isinstance(gap["identity"], str) and re.fullmatch("[a-f0-9]{64}", gap["identity"]) is not None
                           and type(gap["criterion"]) is int and gap["criterion"] > 0)


def gap_exempt(state, parent, gap):
    """Whether `gap` is the acceptance step's own finding on this Requirement now: its record holds that identity and names
    the criterion as unsatisfied. Only then is the Task the owner's exception to the agent Task limit."""
    rec = (state.get("acceptance") or {}).get(str(parent)) or {}
    return bool(gap) and rec.get("identity") == gap["identity"] and gap["criterion"] in (rec.get("gaps") or [])


def coverage_exempt(cfg, state, parent, gap):
    """Whether `gap` names the criterion a Task is proposed for by the Requirement's current settled review: the identity is that
    review's receipt and its signed proposals cover the criterion. A criterion nobody owns is a coverage gap, and its Task is
    the owner's exception to the agent Task limit exactly as an acceptance gap's is."""
    if not gap:
        return False
    import json
    from pathlib import Path
    from .plans import read_plan
    action = (state.get("actions") or {}).get(gap["identity"])
    if not action or not still_current(dict(stages=state.get("stages") or {}, actions=state.get("actions") or {},
                                           plannedTaskBatches=state.get("plannedTaskBatches") or {}), parent, gap["identity"] ) or action.get("status") != "settled" or action.get("disposition") != "approved" \
            or action.get("issue") != parent or not action.get("assessment"):
        return False
    report = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".requirement-evidence"), action["assessment"]))
    return any(isinstance(ref, dict) and ref.get("criterion") == gap["criterion"]
               for proposal in report.get("newTasks") or [] if isinstance(proposal, dict) for ref in proposal.get("covers") or [])


def note_gap(store, tip, state, parent, gap, digest, why):
    """Record the exemption for this Task (once) in the journal state about to be written, and say it in one log line."""
    rows = state.setdefault("acceptanceGapTasks", {}).setdefault(str(parent), [])
    if not any(r["digest"] == digest for r in rows):
        rows.append(dict(digest=digest, identity=gap["identity"], criterion=gap["criterion"], cause="acceptance-gap"))
        if why:
            import sys
            print(f"Requirement #{parent}: Task for acceptance gap, criterion {gap['criterion']}, is placed in its iteration although "
                  f"{why}; the Requirement completes in its iteration", file=sys.stderr, flush=True)


def create_task(cfg, store, binding, parent, spec, enabled, *, measure=requirement_size,
                prepare=creation_inputs, send=create_remote, observe=observed, clock=None):
    import time
    clock = clock or time.time
    if (type(parent) != int or parent < 1 or not isinstance(spec, dict)
            or set(spec)-{"expectedIteration","acceptanceGap"} != {"title", "body", "labels", "milestone", "blockers"}
            or not gap_valid(spec.get("acceptanceGap"))
            or any(not isinstance(spec[k], str) or not spec[k].strip() for k in ("title", "body", "milestone"))
            or not isinstance(spec["labels"], list) or not spec["labels"]
            or any(not isinstance(label, str) or not label for label in spec["labels"])
            or not isinstance(spec["blockers"], list)
            or any(type(n) != int or n < 1 or n == parent for n in spec["blockers"])):
        raise Refused("invalid Task creation request")
    key = str(parent)
    identity = dict(spec, labels=sorted(set(spec["labels"])), blockers=sorted(set(spec["blockers"])),
                    body=spec["body"].replace("\r\n", "\n").strip())
    identity.pop("expectedIteration",None)
    gap = spec.get("acceptanceGap")
    raw = json.dumps([binding["slug"], parent, identity], sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    with requirement_lock(cfg, parent):
        for _ in turns(store, 12):
            tip, state = owned_state(cfg, store, binding, enabled)
            released = state.get("createdTasks", {}).get(digest)
            if not released or "expectedIteration" in spec:
                size=measure(binding,parent,adding="new")
                if "expectedIteration" in spec and size["iteration"]!=spec["expectedIteration"]:
                    raise Refused("direct parent iteration changed before native Task placement")
                if gap and not (gap_exempt(state, parent, gap) or coverage_exempt(cfg, state, parent, gap)):
                    raise Refused("the gap is not the one its review recorded for this Requirement (an unsatisfied criterion, or one with no owning Task)")
                if "currentParentCriteria" in size and not gap:
                    verify_current_task(cfg,state,binding["slug"],parent,spec,size["currentParentCriteria"])
            if released:
                if observe(binding, parent, released) != released["number"]:
                    raise Refused("the original Task attachment changed after filing")
                return {key: released[key] for key in ("number", "token", "parent")}
            if key in state.get("pendingTaskCreates", {}):
                send_again(cfg, store, binding, parent, spec, digest, enabled, prepare, send, observe, clock)
                continue
            if key in state.get("pendingTaskLinks", {}):
                raise Refused("reconcile the outstanding Task attachment before creation")
            require_parent_room(cfg,store,state,size)
            if gap:
                # The owner's exception: a gap Task found by the acceptance review is never refused for the Task limit or the
                # iteration's room. It takes its Requirement's iteration, which the Requirement completes in.
                why = ("it holds the most Tasks an agent files" if size["overLimit"] else
                       "its iteration is at its limit" if size.get("ready") is False else "")
                note_gap(store, tip, state, parent, gap, digest, why)
            elif size["overLimit"] or size["otherIteration"]:
                raise Refused(f"split Requirement #{parent} or align its Tasks before creating another Task")
            author, fields = prepare(binding, parent, spec)
            token = secrets.token_hex(24)
            pending = dict(digest=digest, token=token, author=author, sentAt=int(clock()), sends=1)
            state.setdefault("pendingTaskCreates", {})[key] = pending
            try:
                store.append(tip, state)
            except Conflict:
                continue
            _, current = owned_state(cfg, store, binding, enabled)
            if current["epoch"] != state["epoch"] or current["pendingTaskCreates"].get(key) != pending:
                raise Refused("Task creation reservation changed")
            send(binding, parent, fields, marked(spec["body"], token))
            return complete_create(cfg, store, binding, parent, enabled, observe)
    raise Conflict("Task creation needs journal reconciliation")
