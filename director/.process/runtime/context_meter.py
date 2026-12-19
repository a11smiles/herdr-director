"""Tell the Herdr control panel how full each process-launched Claude session's context window is.

An ordinary Claude session tells the panel from its status line, but a hosted worker's Claude runs with every hook
and user setting off, so nothing reports a lead, developer, reviewer or filing architect. This reads each hosted
Claude's own session log on this computer and writes `<terminal>.json` ({"pct", "at", "source", ...}) with the
status line's arithmetic: the last assistant turn's input, cache-read and cache-creation tokens over the model's
window. The file goes to `herdr-context` in the user's private temp folder, which the panel reads. Until the
running panel shows that it reads that folder, by stamping it each time it lists it, the same file is written to
Herdr's own `director/context` too; those copies are removed while the stamp is fresh. Codex workers need nothing
here: the panel's own helper finds their host process and session log."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time


WRAPPER="/worker-kit/runtime/hosted_worker.py"
TAIL=400_000
SMALL,LARGE=200_000,1_000_000
TEMP_NAME="herdr-context"
ACK=".panel-reads"
ACK_FRESH=180
FAILURES=(OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)


def herdr_home(env=None):
    env=os.environ if env is None else env
    return Path(env.get("HERDR_APP_HOME") or os.path.expanduser("~/.config/herdr-app"))


def panel_folder(env=None):
    """Herdr's own context folder, or None when Herdr's Director is not installed on this computer."""
    folder=herdr_home(env)/"director"/"context"
    return folder if folder.is_dir() else None


def panel_reads_temp(folder,now=time.time):
    """Whether a running panel is reading the temp folder: each time it lists the folder it stamps this file there.

    A panel file that names the folder proves nothing, since Herdr may still be running the copy it loaded earlier.
    Only the stamp does, so the copies in Herdr's own folder end when the panel in use really reads this one and
    come back whenever it stops."""
    try:
        found=os.lstat(folder/ACK)
    except OSError:
        return False
    return stat.S_ISREG(found.st_mode) and found.st_uid==os.getuid() and 0<=now()-found.st_mtime<ACK_FRESH


def temp_folder(run=subprocess.run,platform=None):
    """The folder the panel and every broker agree on: the user's own temp directory, whatever TMPDIR a launcher set."""
    base=None
    if (platform or sys.platform)=="darwin":
        try:
            base=run(["getconf","DARWIN_USER_TEMP_DIR"],capture_output=True,text=True,timeout=5).stdout.strip() or None
        except FAILURES:
            base=None
    return Path(base or tempfile.gettempdir())/TEMP_NAME


def private_folder(folder):
    """Make the folder for its owner alone if it is missing; True only for a real folder that is ours and that no
    one else can write."""
    try:
        try:
            os.mkdir(folder,0o700)
        except FileExistsError:
            pass
        found=os.lstat(folder)
    except OSError:
        return False
    return stat.S_ISDIR(found.st_mode) and found.st_uid==os.getuid() and not found.st_mode&0o022


def remove_interim(folder):
    """Remove from Herdr's folder the files this meter wrote there; a status line's own file is left."""
    removed=0
    for path in folder.glob("*.json"):
        try:
            if json.loads(path.read_text()).get("by")=="process":
                path.unlink()
                removed+=1
        except (OSError,ValueError,AttributeError):
            continue
    return removed


def hosted_sessions(run=subprocess.run):
    """[(terminal, the hosted Claude's private config folder)] for each hosted worker's Claude running here."""
    table=run(["ps","-axww","-o","pid=,ppid=,command="],capture_output=True,text=True,timeout=5).stdout
    rows=[match.groups() for match in (re.match(r"\s*(\d+)\s+(\d+)\s+(.*)",line) for line in table.splitlines()) if match]
    wrappers={pid for pid,_,command in rows if WRAPPER in command}
    found=[]
    for pid,parent,command in rows:
        if parent not in wrappers or not re.match(r"(\S*/)?claude(\s|$)",command):
            continue
        shown=run(["ps","eww","-o","command=","-p",pid],capture_output=True,text=True,timeout=5).stdout
        terminal=re.search(r"(?:^|\s)HC_TERMINAL_ID=(\S+)",shown)
        home=re.search(r"(?:^|\s)CLAUDE_CONFIG_DIR=(\S+)",shown)
        shared=re.search(r"(?:^|\s)PROCESS_HOSTED_SESSIONS=(\S+)",shown)
        if terminal and shared and re.search(r"/projects/-[^/]*-(?:process-hosted-claude|hosted-slots)-slot-\d+-session$",shared.group(1)):
            # A worker of a selected account keeps its session log in that account's folder, under its own name.
            found.append((terminal.group(1),Path(shared.group(1))))
        # Otherwise only the private folder the worker supervisor made: an ordinary session keeps its own status line.
        elif terminal and home and re.search(r"/process-hosted-[^/]+/\.claude$",home.group(1)):
            found.append((terminal.group(1),Path(home.group(1))))
    return found


def last_turn(folder):
    """(tokens in context after the newest session's last assistant turn, its model, the session) or None."""
    logs=sorted([*folder.glob("projects/*/*.jsonl"),*folder.glob("*.jsonl")],key=lambda path:path.stat().st_mtime)
    if not logs:
        return None
    used=model=None
    with open(logs[-1],"rb") as handle:
        handle.seek(0,2)
        handle.seek(max(0,handle.tell()-TAIL))
        lines=handle.read().decode("utf-8","replace").splitlines()
    for line in lines:
        try:
            message=json.loads(line).get("message") or {}
        except ValueError:
            continue
        usage=message.get("usage") if isinstance(message,dict) else None
        if usage and message.get("role")=="assistant":
            used=sum(usage.get(key) or 0 for key in ("input_tokens","cache_read_input_tokens","cache_creation_input_tokens"))
            model=message.get("model") or model
    return None if used is None else (used,model or "",logs[-1].stem)


def learned_windows(folder,seen,*,homes=None,now=time.time):
    """{model: window} as Claude Code itself reported it for ordinary sessions on this computer in the last day.

    A status line records the window but not the model, so each of its files is paired once with its session log.
    `seen` keeps {session: (model, window)} between sweeps."""
    homes=sorted(Path.home().glob(".claude*")) if homes is None else homes
    for path in folder.glob("*.json"):
        try:
            if now()-path.stat().st_mtime>86400:
                continue
            record=json.loads(path.read_text())
            session,window=record.get("session"),record.get("window")
            if record.get("source")!="claude-code" or record.get("by") or not session or type(window) is not int or session in seen:
                continue
            seen[session]=None
            log=next((log for home in homes for log in home.glob(f"projects/*/{session}.jsonl")),None)
            if log is None:
                continue
            with open(log,"rb") as handle:
                handle.seek(0,2)
                handle.seek(max(0,handle.tell()-TAIL))
                models=re.findall(r'"model":\s*"([^"]+)"',handle.read().decode("utf-8","replace"))
            if models:
                seen[session]=(models[-1],window)
        except FAILURES:
            continue
    return dict(value for value in seen.values() if value)


def documented_window(model):
    """The model's window from Anthropic's model table (Claude API models overview, as of 2026-11): every Claude
    model from 4.6 on has a 1M window, which is also its default; Haiku 4.5 and earlier models have 200K, or 1M
    where Claude Code names the long-context variant with "[1m]". None for a name that is not a Claude model id."""
    if "[1m]" in model.lower():
        return LARGE
    version=re.fullmatch(r"claude-(?:[a-z]+-)?(\d+)(?:-(\d{1,2}))?(?:-\d{8})?(?:-[a-z]+)?",model.lower().split("[")[0])
    if not version:
        return None
    return LARGE if (int(version.group(1)),int(version.group(2) or 0))>=(4,6) else SMALL


def window_of(model,used,learned):
    """The model's window: what Claude Code reported for it here, else the documented one, else the status line's
    fallback; never smaller than what the session already holds."""
    window=learned.get(model) or documented_window(model) or SMALL
    return LARGE if used>window else window


def write(folder,terminal,record):
    """Replace the terminal's context file in one step, private to its owner."""
    target=folder/(terminal.replace("/","__")+".json")
    handle=tempfile.NamedTemporaryFile(mode="w",dir=folder,delete=False)
    try:
        with handle:
            json.dump(record,handle)
        os.chmod(handle.name,0o600)
        os.replace(handle.name,target)
    finally:
        Path(handle.name).unlink(missing_ok=True)


def sweep(seen,*,env=None,run=subprocess.run,now=time.time,sessions=hosted_sessions,temp=temp_folder):
    """Write the context file of every hosted Claude running here; returns {terminal: percent written}.

    `seen` is this meter's memory between sweeps: the windows it learned, and whether the interim copies are gone."""
    folder=temp(run)
    private=private_folder(folder)
    folders=[folder] if private else []
    panel=panel_folder(env)
    if panel is not None and private and panel_reads_temp(folder,now):
        if not seen.get("interim-removed"):
            remove_interim(panel)
            seen["interim-removed"]=True
    elif panel is not None:
        folders.append(panel)
        seen["interim-removed"]=False
    if not folders:
        return {}
    written={}
    learned=None
    for terminal,home in sessions(run):
        try:
            if not re.fullmatch(r"[A-Za-z0-9_.\-/]+",terminal) or ".." in terminal:
                continue
            turn=last_turn(home)
            if turn is None:
                continue
            used,model,session=turn
            if learned is None:
                learned=learned_windows(panel,seen.setdefault("sessions",{}),now=now) if panel is not None else {}
            window=window_of(model,used,learned)
            record=dict(pct=round(min(100.0,used/window*100),1),at=int(now()*1000),source="claude-code",tokens=used,
                        window=window,session=session,by="process")
            for target in folders:
                write(target,terminal,record)
            written[terminal]=record["pct"]
        except FAILURES:
            continue
    return written


class ContextMeter:
    """Sweep on its own thread every `interval` seconds, so the serving loop never waits and never sees a failure."""

    def __init__(self,*,interval=20,clock=time.monotonic,work=sweep):
        self.interval,self.clock,self.work=interval,clock,work
        self.seen={}
        self.due=clock()
        self.thread=None

    def run(self):
        try:
            self.work(self.seen)
        except Exception:  # the panel's meters are a courtesy: nothing here may reach the broker
            pass

    def poll(self):
        if self.clock()<self.due or (self.thread is not None and self.thread.is_alive()):
            return
        self.due=self.clock()+self.interval
        self.thread=threading.Thread(target=self.run,name="context-meter",daemon=True)
        self.thread.start()
