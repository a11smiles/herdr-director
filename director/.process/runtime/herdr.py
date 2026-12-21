"""Argument-level Herdr integration. Only the trusted broker applies these effect plans."""

from .journal import turns
import json
import hashlib
import os
from pathlib import Path
import re
import subprocess
import time

from .dispatch import Refused, Unreadable
from .launch_argv import argv_for


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9_-]{1,32}", value):
        raise Refused("invalid Herdr label")
    return value


def address(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[A-Za-z0-9_.-]+/)?t[0-9a-z]+", value
    ):
        raise Refused("invalid terminal address")
    return value


def parsed(stdout, what, *, rows=False, key="address"):
    """The JSON a Herdr command printed, checked once for its shape: an object, and for a listing its `terminals` as a
    list of objects. Anything else is Unreadable (an empty or truncated answer, an HTML or error body)."""
    try:
        data = json.loads(stdout)
    except (TypeError, ValueError):
        raise Unreadable("Herdr returned an unreadable %s" % what) from None
    if not isinstance(data, dict):
        raise Unreadable("Herdr returned an unreadable %s" % what)
    if rows and (not isinstance(data.get("terminals"), list) or not all(isinstance(row, dict) and isinstance(row.get("address"), str) for row in data["terminals"])):
        raise Unreadable("Herdr returned an incomplete %s" % what)
    if not rows and key and not isinstance(data.get(key), str):
        raise Unreadable("Herdr returned an incomplete %s" % what)
    return data


def ran(run, argv):
    """One read of Herdr. A command that fails, times out or raises is Unreadable: the read failing says nothing about
    the Task it was made for."""
    try:
        return run(argv, capture_output=True, text=True, timeout=15, check=True)
    except Refused:
        raise
    except Exception:
        raise Unreadable("Herdr could not be read with hc %s" % " ".join(str(part) for part in argv[1:2])) from None


def start_director(installed_home, cwd, name, worker, *, receipt=None):
    if not worker:
        raise Refused("worker argv required")
    if receipt is not None and not re.fullmatch(r"[0-9a-f]{64}", receipt):
        raise Refused("invalid Director launch receipt")
    return [
        *argv_for(str(Path(installed_home) / "director/bin/director-session")),
        "--cwd",
        str(cwd),
        "--name",
        label(name),
        *(["--receipt", receipt] if receipt else []),
        "--",
        *worker,
    ]


def helper(parent, name, cwd, action_id, worker, *, project, issue, role, kind=None):
    if not re.fullmatch(r"[0-9a-f]{64}", action_id) or not worker:
        raise Refused("invalid worker request")
    project_id=hashlib.sha256(project.casefold().encode()).hexdigest()[:32]
    if issue is not None and (type(issue) is not int or issue<1):
        raise Refused("invalid Herdr issue")
    agent=label(role)
    for prefix in ("codex-","claude-","copilot-"):
        agent=agent.removeprefix(prefix)
    group=f"issue-{project_id}-{issue}" if issue else "worker-"+action_id
    # A second session of one role in the same issue session names its kind, so no two tabs share a name.
    agent=agent+"-"+label(kind) if kind else agent
    tab=f"agent-{agent}-{issue}-{action_id}" if issue else "worker-"+action_id
    return [
        "hc",
        "run",
        "--bg",
        "--parent",
        address(parent),
        "--name",
        label(name),
        "--cwd",
        str(cwd),
        "--label",
        "process.action=" + action_id,
        "--label",
        "process.project=" + project,
        "--label",
        "herdr.space=" + group,
        "--label",
        "herdr.tab=" + tab,
        "--",
        *worker,
    ]


def name_desktop_worker(argv, terminal, *,run=subprocess.run):
    """Name a worker pane only after the desktop attaches its actual terminal."""
    if "--" not in argv:
        return
    options = argv[:argv.index("--")]
    labels = dict(options[i+1].split("=",1) for i,option in enumerate(options) if option=="--label")
    space = labels.get("herdr.space","")
    if not space.startswith("issue-"):
        return
    tab = labels["herdr.tab"]
    from .tab_names import owns_session_title,space_name as session_name,tab_name
    name = tab_name(tab) or tab.removeprefix("agent-").rsplit("-",1)[0]
    # The title is whatever an earlier pass already read; the regular pass adds it once it is known.
    space_name = session_name(labels["process.project"],space.rsplit("-",1)[1])
    machine,separator,_ = terminal.rpartition("/")
    space = machine+separator+space
    tab = machine+separator+tab
    try:
        for attempt in range(4):
            reply = run(["herdr-app","ls"],capture_output=True,text=True,check=True,timeout=2)
            spaces = json.loads(reply.stdout)["spaces"]
            group = next((s for s in spaces if s["id"]==space),{})
            pane = next((t for t in group.get("tabs",[]) if t["id"]==tab
                         and any(p["terminal"]==terminal for p in t["terminals"])),None)
            if pane:
                titled = owns_session_title()
                for command, item, title in (("space.rename",group,space_name),("tab.rename",pane,name)):
                    if item["name"]!=title and (titled or command!="space.rename"):
                        run(["herdr-app","do",command,"--id",item["id"],"--name",title],
                            capture_output=True,text=True,check=True,timeout=2)
                return
            if attempt<3:
                time.sleep(.2)
    except (OSError,subprocess.SubprocessError,KeyError,ValueError):
        # Headless launches retain their IDs. Desktop automation reconciles names on attachment.
        return


def ask(installed_home, parent, qid, title, question, options, *, receipt=None, cwd=None, log=None):
    name = label("ask-" + qid)
    if not title or not question or not all(isinstance(s, str) and s for s in options):
        raise Refused("invalid question")
    if receipt is not None and (not re.fullmatch("[a-f0-9]{64}",receipt) or not cwd or not log):
        raise Refused("invalid correlated Alert")
    return [
        "hc",
        "run",
        "--bg",
        "--outlive-parent",
        *(["--json","--cwd",str(cwd),"--label","process.action="+receipt] if receipt else []),
        "--parent",
        address(parent),
        "--name",
        name,
        "--",
        *argv_for(str(Path(installed_home) / "director/bin/director-ask")),
        *(["--log",str(log)] if receipt else []),
        qid,
        # Herdr drops a question whose title or text spans lines; it then never shows in the Alerts view.
        " ".join(title.split()),
        " ".join(question.split()),
        *options,
    ]


def launched(stdout):
    return address(json.loads(stdout)["address"])


class ProjectTerminals(set):
    """Observed local addresses and launch receipts verified during discovery."""

    def __init__(self, addresses):
        super().__init__(addresses)
        self.pending_by_receipt = {}


def live_terminals(project, run=subprocess.run, *, state=None):
    result = ran(run, ["hc", "ls", "--json", "--label", "process.project=" + project])
    rows = parsed(result.stdout, "terminal listing", rows=True)["terminals"]
    terminals = {address(row.get("address")) for row in rows}
    local = ProjectTerminals(terminal for terminal in terminals if "/" not in terminal)
    actions = (state or {}).get("actions", {})
    unregistered = local.difference(action.get("terminal") for action in actions.values())
    if unregistered:
        for receipt, action in actions.items():
            if (action.get("transport") != "send-claimed" or action.get("terminal")
                    or action.get("status") != "reserved" or action.get("epoch") != state.get("epoch")
                    or type(action.get("issue")) is not int):
                continue
            listing = ran(run, ["hc", "ls", "--json", "--label", "process.action=" + receipt])
            matches = parsed(listing.stdout, "terminal listing", rows=True)["terminals"]
            if len(matches) == 1 and address(matches[0].get("address")) in unregistered:
                local.pending_by_receipt[receipt] = matches[0]["address"]
    legacy={row["terminal"]:key for key,row in (state or {}).get("actions",{}).items()
            if row.get("terminal") and "/" not in row["terminal"] and row["terminal"] not in local}
    if legacy:
        listing=ran(run, ["hc","ls","--json"])
        for row in parsed(listing.stdout, "terminal listing", rows=True)["terminals"]:
            terminal=address(row.get("address"))
            if terminal in legacy:
                detail=ran(run, ["hc","get","--json",terminal])
                if (parsed(detail.stdout, "terminal", key=None).get("labels") or {}).get("process.action")==legacy[terminal]:
                    local.add(terminal)
    return local


def director_checkout(cwd, checkout):
    folder, root = Path(cwd).resolve(), Path(checkout).resolve()
    if folder == root:
        return True
    if root not in folder.parents:
        return False
    result = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"],
                            env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")},
                            capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and Path(result.stdout.rstrip("\n")).resolve() == root


def verify_director_session(terminal, checkout, run=subprocess.run):
    terminal = address(terminal)
    reply = ran(run, ["hc","get","--json",terminal])
    info = parsed(reply.stdout, "terminal", key=None)
    labels = info.get("labels") or {}
    if not isinstance(labels, dict) or not isinstance(info.get("address"), str):
        raise Unreadable("Herdr returned an incomplete terminal")
    if (info.get("address") != terminal or info.get("state") != "live"
            or not labels.get("herdr.space") or not labels.get("herdr.tab")
            or not isinstance(info.get("cwd"), str) or not director_checkout(info["cwd"], checkout)):
        raise Refused("terminal is not a live Herdr project session for this checkout")
    return info


def find_director(receipt, checkout, run=subprocess.run):
    if not re.fullmatch(r"[0-9a-f]{64}", receipt):
        raise Refused("invalid Director launch receipt")
    listing = parsed(ran(run, ["hc","ls","--all","--json","--label","process.director="+receipt]).stdout, "terminal listing", rows=True)
    rows = listing["terminals"]
    if len(rows)>1 or listing.get("hidden_finished",0):
        raise Refused("Director launch has ambiguous receipts")
    if not rows:
        return None
    terminal = address(rows[0].get("address"))
    info = verify_director_session(terminal,checkout,run)
    if info["labels"].get("process.director") != receipt:
        raise Refused("Director terminal no longer holds the requested launch receipt")
    return terminal


def find_launch(action, owner, cwd, run=subprocess.run):
    info=launch_info(action,owner,cwd,run)
    return info["address"] if info else None


def worker_launch_parent(state,receipt):
    return state.get("workerLaunchParents",{}).get(receipt,state["owner"]["terminal"])


def terminal_identity(state,receipt):
    request=state["actions"].get(receipt,{}).get("architectRequest",{})
    identity=request["lead"] if request.get("selfStage") else receipt
    return identity,worker_launch_parent(state,identity)


def owned_session(cfg,state,owner,receipt,run=subprocess.run):
    """Return a bounded observation of one worker owned by the live project Director."""
    action=state["actions"].get(receipt)
    if (state.get("project")!=cfg["project"] or state.get("owner")!=owner
            or owner["machine"]!=cfg["machine"] or state.get("retirement") or not action
            or action["epoch"]!=state["epoch"]):
        raise Refused("worker observation requires a current project receipt")
    observed=launch_info(*terminal_identity(state,receipt),cfg["worktree"],run)
    terminal=observed["address"] if observed else None
    if terminal and action.get("terminal") not in (None,terminal):
        raise Refused("worker terminal differs from its delivery receipt")
    return dict(project=state["project"],issue=action["issue"],stage=action["stage"],receipt=receipt,
                delivery=action["status"],terminal=terminal,herdr=observed["state"] if observed else "absent")


def archive_session(cfg,store,owner,receipt,run=subprocess.run):
    """Archive a finished worker terminal after the owning broker has settled its action."""
    from .journal import Conflict
    for _ in turns(store, 8):
        tip,state=store.read()
        if state["actions"].get(receipt,{}).get("architectRequest",{}).get("selfStage"):
            raise Refused("this stage shares the architect's active issue terminal")
        row=owned_session(cfg,state,owner,receipt,run)
        if row["delivery"]!="settled" or row["herdr"] not in {"finished","absent"}:
            raise Refused("archiving requires a settled action and a finished terminal")
        archives=state.setdefault("archivedWorkers",{})
        prior=archives.get(receipt)
        if prior and prior["state"]=="archived":
            if row["terminal"] is not None:
                raise Refused("archived receipt still identifies a terminal")
            return prior
        if prior is None:
            if not row["terminal"]:
                raise Refused("no finished worker terminal to archive")
            archives[receipt]=dict(state="pending",terminal=row["terminal"],epoch=state["epoch"])
        elif row["terminal"] is None:
            archives[receipt]=dict(prior,state="archived")
        elif prior["terminal"]==row["terminal"] and prior["epoch"]==state["epoch"]:
            removed=run(["hc","rm",row["terminal"],"--json"],capture_output=True,text=True,timeout=15)
            if removed.returncode:
                raise Refused("could not archive the recorded finished terminal")
            # An interrupted caller resumes by measuring the same receipt again.
            if owned_session(cfg,state,owner,receipt,run)["terminal"] is not None:
                raise Refused("Herdr has not confirmed removal of the finished terminal")
            archives[receipt]=dict(prior,state="archived")
        else:
            raise Refused("archive intent belongs to another terminal or epoch")
        try:
            store.append(tip,state)
        except Conflict:
            continue
        if archives[receipt]["state"]=="archived":
            return archives[receipt]
    raise Conflict("worker archive journal changed during delivery")


def launch_info(action, owner, cwd, run=subprocess.run):
    if not re.fullmatch(r"[0-9a-f]{64}", action):
        raise Refused("invalid action receipt")
    def read(args, rows):
        reply = ran(run, ["hc", *args])
        return parsed(reply.stdout, "terminal listing" if rows else "terminal", rows=rows, key=None if rows else "address")
    listing = read(["ls", "--all", "--json", "--label", "process.action=" + action], True)
    rows = listing["terminals"]
    if listing.get("hidden_finished", 0):
        raise Refused("incomplete Herdr delivery readback")
    if not rows:
        return None
    if len(rows) != 1:
        raise Refused("multiple Herdr receipts for one action")
    terminal = address(rows[0].get("address"))
    info = read(["get", "--json", terminal], False)
    if (info["address"] != terminal or info.get("parent") != address(owner)
            or (info.get("labels") or {}).get("process.action") != action
            or not isinstance(info.get("cwd"), str) or Path(info["cwd"]).resolve() != Path(cwd).resolve()):
        raise Refused("Herdr receipt does not match owning session and checkout")
    return info
