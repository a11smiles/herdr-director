"""Keep each issue session and each worker tab in the Herdr window named for what it is.

A session is named `[#<issue>] <issue title>` and a tab `<role>-<issue>` (`<role>-<kind>-<issue>` for a second
session of the same role, such as backlog filing). The names come from the IDs the launch gave the space and the
tab, so a pass needs only the window's own listing. A tab the desktop attaches late keeps its terminal's name until
the next pass here corrects it."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
try:
    from .seat_yield import fault
except ImportError:
    # This file is also loaded by its path, outside the package: the same words are made here.
    def fault(error):
        import traceback
        from pathlib import Path
        frames = traceback.extract_tb(error.__traceback__)
        place = f"{Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}" if frames else "an unknown place"
        missed = " " + " ".join(str(error).split())[:80] if isinstance(error, LookupError) and str(error) else ""
        return f"{type(error).__name__}{missed} at {place}"


SPACE=re.compile(r"issue-([0-9a-f]{32})-([0-9]+)")
TAB=re.compile(r"agent-(.+)-([0-9]+)-[0-9a-f]{64}")
LIMIT=60
INTERVAL=15
TITLES={}
FAILURES=(OSError,subprocess.SubprocessError,KeyError,ValueError,TypeError,AttributeError)


def live_names(*,run=subprocess.run):
    """The names of the terminals that are live now; none when Herdr cannot be read."""
    try:
        rows=json.loads(run(["hc","ls","--json"],capture_output=True,text=True,check=True,timeout=5).stdout)["terminals"]
        return {row.get("name") for row in rows if row.get("state")=="live" and row.get("name")}
    except FAILURES:
        return set()


def worker_name(role,issue,action_id,fallback,kind=None,*,names=None):
    """The terminal name of an issue's worker: `<role>-<issue>`, or `<role>-<kind>-<issue>` for a second session of
    that role. The control panel shows this name on the worker's tab. A name must be unique among live terminals
    and at most 32 characters, so the role is cut to fit and a name still live takes the action's first characters.
    A worker with no issue keeps `fallback`."""
    if not issue or not isinstance(role,str) or not role:
        return fallback
    agent=role
    for prefix in ("codex-","claude-","copilot-"):
        agent=agent.removeprefix(prefix)
    tail=(f"-{kind}" if kind else "")+f"-{issue}"
    plain=agent[:32-len(tail)].rstrip("-_")+tail
    if plain not in (names or live_names)():
        return plain
    tail+="-"+action_id[:4]
    return agent[:32-len(tail)].rstrip("-_")+tail


MARKER='SESSION_TITLE_OWNER = "process"'
SWITCH=Path.home()/".process"/"state"/"session-title-interim"


def owns_session_title(*,env=None,switch=None):
    """Whether this process names issue sessions now. The installed Director automation helper used to rename every
    issue session "<repo> #<n>" on its own tick, so two writers made the title flicker. A helper carrying MARKER
    leaves the title to the process, and so does a machine with no helper. Until then the machine-local file
    `~/.process/state/session-title-interim` decides: `off` leaves the title to the helper (steady "<repo> #<n>"),
    anything else, or no file, keeps naming (the title flickers until the helper is updated)."""
    env=os.environ if env is None else env
    helper=Path(env.get("HERDR_APP_HOME") or Path.home()/".config/herdr-app")/"director/bin/director-automation"
    try:
        if MARKER in helper.read_text(errors="replace"):
            return True
    except FileNotFoundError:
        return True
    except OSError:
        pass
    try:
        return (SWITCH if switch is None else Path(switch)).read_text().strip().lower()!="off"
    except OSError:
        return True


def project_id(project):
    return hashlib.sha256(project.casefold().encode()).hexdigest()[:32]


def tab_name(tab):
    """The name of a worker tab from its ID, or None for a tab the process did not make."""
    found=TAB.fullmatch(tab.rpartition("/")[2])
    return f"{found[1]}-{found[2]}" if found else None


def space_name(project,issue):
    """`[#<issue>] <title>` on one line, the title cut at LIMIT characters; `[#<issue>]` until the title is known."""
    title=" ".join(str(TITLES.get((project.casefold(),int(issue))) or "").split())
    if len(title)>LIMIT:
        title=title[:LIMIT-1].rstrip()+"…"
    return f"[#{issue}] {title}" if title else f"[#{issue}]"


def learn_title(project,issue,*,run=subprocess.run):
    """Read an issue's title once; a failed read leaves it unknown for the next pass."""
    key=(project.casefold(),int(issue))
    if key in TITLES:
        return
    try:
        reply=run(["gh","api",f"repos/{project}/issues/{int(issue)}","--jq",".title"],capture_output=True,text=True,
                  check=True,timeout=10)
        if reply.stdout.strip():
            TITLES[key]=reply.stdout.strip()
    except FAILURES:
        return


def reconcile(project,*,run=subprocess.run,learn=learn_title,owns=owns_session_title):
    """Rename this project's issue sessions and worker tabs that carry another name; the renames made. A session is
    renamed only while this process owns its title (owns_session_title); a tab always."""
    made=[]
    titled=owns()
    try:
        spaces=json.loads(run(["herdr-app","ls"],capture_output=True,text=True,check=True,timeout=2).stdout)["spaces"]
    except FAILURES:
        return made
    for space in spaces:
        try:
            found=SPACE.fullmatch(space["id"].rpartition("/")[2])
            if not found or found[1]!=project_id(project):
                continue
            wanted=[]
            if titled:
                learn(project,found[2])
                wanted=[("space.rename",space,space_name(project,found[2]))]
            wanted+=[("tab.rename",tab,tab_name(tab["id"])) for tab in space.get("tabs",[])]
            for command,item,name in wanted:
                if name and item["name"]!=name:
                    run(["herdr-app","do",command,"--id",item["id"],"--name",name],capture_output=True,text=True,
                        check=True,timeout=2)
                    made.append((item["id"],name))
        except FAILURES:
            continue
    return made


class TabNames:
    """One pass at most every INTERVAL seconds on its own thread, so the serving loop never waits for the window."""

    def __init__(self,cfg,*,clock=time.monotonic,work=reconcile):
        self.project,self.clock,self.work=cfg["project"],clock,work
        self.due,self.thread=0,None

    def poll(self):
        if self.clock()<self.due or (self.thread and self.thread.is_alive()):
            return
        self.due=self.clock()+INTERVAL
        self.thread=threading.Thread(target=self.sweep,name="tab-names",daemon=True)
        self.thread.start()

    def sweep(self):
        try:
            self.work(self.project)
        except Exception as error:
            print("Tab names pending",fault(error),file=sys.stderr,flush=True)
