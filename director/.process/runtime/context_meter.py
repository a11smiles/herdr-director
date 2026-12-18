"""Tell the Herdr control panel how full each process-launched Claude session's context window is.

The panel reads `<Herdr home>/director/context/<terminal>.json` ({"pct", "at", "source", ...}). An ordinary Claude
session writes that file from its status line, but a hosted worker's Claude runs with every hook and user setting
off, so nothing writes one for a lead, developer, reviewer or filing architect. This reads each hosted Claude's own
session log on this computer and writes the same file. The arithmetic is the status line's: the last assistant
turn's input, cache-read and cache-creation tokens over the model's window. Codex workers need nothing here: the
panel's own helper finds their host process and session log."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time


WRAPPER="/worker-kit/runtime/hosted_worker.py"
TAIL=400_000
SMALL,LARGE=200_000,1_000_000
FAILURES=(OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)


def panel_folder(env=None):
    """Where the panel reads context files, or None when Herdr's Director is not installed on this computer."""
    env=os.environ if env is None else env
    home=env.get("HERDR_APP_HOME") or os.path.expanduser("~/.config/herdr-app")
    folder=Path(home)/"director"/"context"
    return folder if folder.is_dir() else None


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
        # Only the private folder the worker supervisor made: an ordinary session keeps its own status line.
        if terminal and home and re.search(r"/process-hosted-[^/]+/\.claude$",home.group(1)):
            found.append((terminal.group(1),Path(home.group(1))))
    return found


def last_turn(folder):
    """(tokens in context after the newest session's last assistant turn, its model, the session) or None."""
    logs=sorted(folder.glob("projects/*/*.jsonl"),key=lambda path:path.stat().st_mtime)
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


def window_of(model,used,learned):
    """The model's window: what Claude Code reported for it here, else the status line's own fallback."""
    if model in learned:
        return max(learned[model],LARGE if used>learned[model] else 0)
    return LARGE if "1m" in model.lower() or used>SMALL else SMALL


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


def sweep(seen,*,env=None,run=subprocess.run,now=time.time,sessions=hosted_sessions):
    """Write the context file of every hosted Claude running here; returns {terminal: percent written}."""
    folder=panel_folder(env)
    if folder is None:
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
                learned=learned_windows(folder,seen,now=now)
            window=window_of(model,used,learned)
            record=dict(pct=round(min(100.0,used/window*100),1),at=int(now()*1000),source="claude-code",tokens=used,
                        window=window,session=session,by="process")
            write(folder,terminal,record)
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
