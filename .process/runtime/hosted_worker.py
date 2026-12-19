"""Connect the authenticated harness to one disconnected worker over Docker exec stdio."""
import fcntl
import hashlib
import json
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
try:
    from .seat_yield import fault
except ImportError:
    # The host supervisor runs this file by its path, outside the package: the same words are made here.
    def fault(error):
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        place = f"{Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}" if frames else "an unknown place"
        missed = " " + " ".join(str(error).split())[:80] if isinstance(error, LookupError) and str(error) else ""
        return f"{type(error).__name__}{missed} at {place}"


# A stored conversation past this size has been compacted several times by its harness; the role starts again from a
# recap written by the process.
CONVERSATION_LIMIT = 48*1024*1024
# A resumed controller that has not acknowledged its assignment by then is replaced by a fresh one.
RESUME_ACK_WAIT = 480
RESUME_FAILED = -75
ASSIGNMENT = "Read /run/process-grant/hosted-brief.txt inside your worker and carry out that assignment."


def conversation_key(project, issue, stage, role, harness, model):
    """One conversation per project, issue, stage, role, harness and model: no other turn can reach it, so a
    reviewer never holds the developer's conversation or another review stage's."""
    return hashlib.sha256(json.dumps([str(project).casefold(),issue,stage,role,harness,model or ""]).encode()).hexdigest()


def describe_conversation(area, root, *, project, issue, stage, role, harness, model, head, turns):
    """Name the conversation this turn continues, in the action's host folder only (never in the worker's mounts).
    A folder holding `disabled` beside the stores turns resumption off for the project."""
    root = Path(root)
    path = Path(area)/"conversation.json"
    path.unlink(missing_ok=True)
    if harness not in ("claude","codex") or type(issue) is not int or (root/"disabled").exists():
        return None
    key = conversation_key(project,issue,stage,role,harness,model)
    record = dict(schema=1,key=key,store=str(root/f"{issue}-{re.sub(r'[^A-Za-z0-9-]','-',stage)}-{key[:16]}"),
                  harness=harness,model=model or "",stage=stage,role=role,issue=issue,head=head,turns=turns[-10:])
    path.write_text(json.dumps(record))
    path.chmod(0o600)
    return key


def conversation_plan(grant, harness, model):
    """The conversation the broker named for this turn, or None: any doubt means a fresh controller."""
    try:
        record = json.loads((Path(grant).parent/"conversation.json").read_text())
        if (record["schema"]!=1 or not re.fullmatch(r"[0-9a-f]{64}",record["key"]) or record["harness"]!=harness
                or record["model"]!=(model or "") or harness not in ("claude","codex")
                or not Path(record["store"]).is_absolute() or not isinstance(record["turns"],list)
                or not isinstance(record["head"],str)):
            return None
    except (OSError,ValueError,KeyError,TypeError):
        return None
    return record


def codex_sessions(env):
    return Path(env.get("CODEX_HOME") or Path(env["HOME"])/".codex").resolve()/"sessions"


def resumable(plan, env):
    """(the stored record, None) when this turn may resume it, else (None, why it starts fresh)."""
    store = Path(plan["store"])
    try:
        meta = json.loads((store/"meta.json").read_text())
    except FileNotFoundError:
        return None,"first turn"
    except (OSError,ValueError):
        return None,"the stored record is unreadable"
    try:
        if (meta["schema"]!=1 or meta["key"]!=plan["key"] or meta["harness"]!=plan["harness"]
                or meta["model"]!=plan["model"]):
            return None,"the stored conversation belongs to another harness or model"
        if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}",meta["session"]):
            return None,"the stored session is not named"
        if plan["harness"]=="codex":
            transcript = Path(meta["rollout"]).resolve(strict=True)
            if transcript.suffix!=".jsonl" or not transcript.is_relative_to(codex_sessions(env)):
                return None,"the stored transcript is outside the session store"
        else:
            transcript = store/"transcript.jsonl"
        size = transcript.stat().st_size
    except (OSError,ValueError,KeyError,TypeError):
        return None,"the stored transcript is unreadable"
    if not size:
        return None,"the stored transcript is empty"
    if size>CONVERSATION_LIMIT:
        return None,"the stored conversation is over the size bound"
    return meta,None


def project_folder(home, cwd):
    """Where Claude keeps the sessions of one working directory."""
    return Path(home)/"projects"/re.sub(r"[^A-Za-z0-9]","-",str(Path(cwd).resolve()))


def restore_conversation(plan, meta, home, cwd):
    """Put the stored Claude transcript where the new private controller looks for it. Codex resumes from the
    operator's own session store by name, so nothing is copied for it."""
    if plan["harness"]!="claude":
        return
    store = Path(plan["store"])
    folder = project_folder(home,cwd)
    folder.mkdir(parents=True,mode=0o700,exist_ok=True)
    shutil.copyfile(store/"transcript.jsonl",folder/(meta["session"]+".jsonl"))
    if (store/"sidecar").is_dir():
        shutil.copytree(store/"sidecar",folder/meta["session"],symlinks=False,dirs_exist_ok=True)


def save_conversation(plan, tmp, cwd, env):
    """Keep this turn's conversation for the role's next turn on the issue. Returns the stored record, or None when
    the controller left none. The record is replaced last, so an interrupted save leaves the previous one usable."""
    store = Path(plan["store"])
    store.mkdir(parents=True,mode=0o700,exist_ok=True)
    rollout = None
    if plan["harness"]=="claude":
        files = sorted(project_folder(claude_home(tmp,env),cwd).glob("*.jsonl"),key=lambda file:file.stat().st_mtime)
        if not files or files[-1].is_symlink():
            return None
        source = files[-1]
        session = source.stem
        fresh = store/"transcript.jsonl.new"
        shutil.copyfile(source,fresh)
        shutil.rmtree(store/"sidecar",ignore_errors=True)
        if source.with_suffix("").is_dir():
            shutil.copytree(source.with_suffix(""),store/"sidecar",symlinks=False)
        fresh.replace(store/"transcript.jsonl")
        transcript = store/"transcript.jsonl"
    else:
        databases = list((Path(tmp)/"state").glob("state_*.sqlite"))
        if len(databases)!=1:
            return None
        with sqlite3.connect(databases[0].as_uri()+"?mode=ro",uri=True) as db:
            row = db.execute("select id,rollout_path from threads where cwd in (?,?) order by updated_at desc limit 1",
                             (str(cwd),str(Path(cwd).resolve()))).fetchone()
        if not row:
            return None
        session,rollout = row
        transcript = Path(rollout).resolve(strict=True)
        if transcript.suffix!=".jsonl" or not transcript.is_relative_to(codex_sessions(env)):
            return None
        rollout = str(transcript)
    digest = hashlib.sha256()
    with open(transcript,"rb") as handle:
        for block in iter(lambda:handle.read(1<<20),b""):
            digest.update(block)
    try:
        turns = json.loads((store/"meta.json").read_text())["turns"]+1
    except (OSError,ValueError,KeyError,TypeError):
        turns = 1
    meta = dict(schema=1,key=plan["key"],harness=plan["harness"],model=plan["model"],session=session,rollout=rollout,
                head=plan["head"],turns=turns,bytes=transcript.stat().st_size,sha256=digest.hexdigest())
    fresh = store/"meta.json.new"
    fresh.write_text(json.dumps(meta))
    fresh.chmod(0o600)
    fresh.replace(store/"meta.json")
    return meta


def turn_prompt(plan, meta):
    """The first message of a turn. A resumed controller is told at once that its worker and checkout are new; a
    fresh one that follows earlier turns of its role gets the process's recap of them."""
    if meta:
        moved = (f"; your previous turn was given commit {meta['head']}, so compare the two before you rely on what "
                 "you remember" if meta.get("head") and meta["head"]!=plan["head"] else
                 ", the same commit your previous turn was given")
        return ("This conversation continues in a new turn of your role on the same issue. Your previous worker and its "
                f"checkout are gone: the workspace tool now reaches a new worker whose checkout is at commit {plan['head']}"
                f"{moved}. Read a file again before you rely on your memory of it. /run/process-grant now holds this "
                "turn's files only, and hosted-brief.txt there is new. "+ASSIGNMENT)
    rows = [f"turn {row.get('ordinal')} on commit {str(row.get('head'))[:12]} ended {row.get('disposition')}"
            for row in plan["turns"] if isinstance(row,dict)] if plan else []
    if not rows:
        return ASSIGNMENT
    return (ASSIGNMENT+" Earlier turns of your role on this issue, recorded by the process: "+"; ".join(rows)
            +". Their conversation is not available, so read what you need again.")


def conversation_arguments(cmd, harness, session, resume):
    """The controller command with its session named: a new session to keep, or the stored one to resume. Codex
    takes its resume words after its other MCP servers are disabled (see run_interactive)."""
    if harness!="claude":
        return cmd
    end = cmd.index("--")
    return [*cmd[:end],*(["--resume",session] if resume else ["--session-id",session]),*cmd[end:]]


def await_resumed_ack(child, area, limit=RESUME_ACK_WAIT):
    """True once the resumed controller has acknowledged its assignment. A controller that ends first, or has not
    acknowledged within the limit, is ended and reported False so a fresh one takes the turn."""
    deadline = time.monotonic()+limit
    while not (Path(area)/"received-ack").is_file():
        if child.poll() is not None:
            return False
        if time.monotonic()>=deadline:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            return False
        time.sleep(1)
    return True


TOOL_RETRY_SECONDS = 180
BUSY = ("The worker could not start this command: it is at its process limit, usually because commands started "
        "earlier are still running. Nothing was run. Wait for them to end or stop them, then call again; run one "
        "command at a time.")
SLOW = ("The command ran past five minutes and its result was not collected. It may still be running. Start long "
        "commands in the background with their output in a file, and read the file in a later call.")


def forward_tool(docker, container, message, *, run=None, clock=time.monotonic, sleep=time.sleep,
                 limit=None):
    """One MCP message to the worker's tool and its reply. A worker that cannot start the tool is tried again for a
    few minutes, since nothing ran. Returns (reply bytes, None) or (None, the reason told to the controller)."""
    payload = json.dumps(message).encode()+b"\n"
    deadline, wait = clock()+(TOOL_RETRY_SECONDS if limit is None else limit), 1
    while True:
        try:
            reply = (run or subprocess.run)([docker,"exec","-i",container,"node","/run/process-kit/runtime/worker-tool.cjs"],
                        input=payload,capture_output=True,timeout=310)
        except subprocess.TimeoutExpired:
            return None, SLOW
        except (OSError, subprocess.SubprocessError):
            reply = None
        if reply is not None and (reply.returncode == 0 or reply.stdout):
            return reply.stdout, None
        if clock()+wait > deadline:
            return None, BUSY
        sleep(wait)
        wait = min(wait*2, 15)


def unavailable_reply(message, reason):
    """What the controller is told in place of a reply the worker never gave; None for a notification."""
    if message.get("id") is None:
        return None
    if message.get("method") == "tools/call":
        body = dict(result=dict(isError=True,content=[dict(type="text",text=json.dumps(dict(exit=None,error="UNAVAILABLE",
                                                                                           stderr=reason)))]))
    else:
        body = dict(error=dict(code=-32000,message=reason))
    return json.dumps(dict(jsonrpc="2.0",id=message["id"],**body)).encode()+b"\n"


def note_outage(path, reason, *, clock=time.time):
    """Record beside the grant that the tool failed, so a turn lost to it is not counted against its stage."""
    if not path:
        return
    try:
        Path(path).write_text(json.dumps(dict(at=int(clock()),reason=reason)))
    except OSError:
        pass


@contextmanager
def codex_endpoint(docker, container, outage=None):
    """Codex without a local executor accepts HTTP MCP. Forward to this worker's stdio only."""
    if not Path(docker).is_absolute() or not re.fullmatch(r"[a-f0-9]{64}", container):
        raise ValueError("worker endpoint requires an immutable container ID")
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/mcp" or not secrets.compare_digest(self.headers.get("Authorization",""),"Bearer "+token):
                self.send_error(403)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 262144:
                    raise ValueError()
                message = json.loads(self.rfile.read(size))
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise ValueError()
            except (ValueError, TypeError):
                self.send_error(400)
                return
            body, reason = forward_tool(docker,container,message)
            if reason:
                # The controller gets an answer it can act on. A transport error only makes it give up.
                note_outage(outage,reason)
                body = unavailable_reply(message,reason) or b""
            self.send_response(200 if body else 202)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.send_error(405)

    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield ("http://127.0.0.1:"+str(server.server_port)+"/mcp",token)
        finally:
            server.shutdown()
            thread.join()


def claude_binary(env=None, *, run=subprocess.run):
    """The user's own Claude, by absolute path: the first file `type -a claude` names in the user's login shell, as a
    terminal Herdr opens would find it; else ~/.local/bin/claude. The supervisor's inherited PATH never chooses it."""
    env = os.environ if env is None else env
    try:
        shell = env.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
        found = run([shell,"-lic","type -a claude"],capture_output=True,text=True,timeout=20,stdin=subprocess.DEVNULL)
        for line in found.stdout.splitlines():
            # "claude is /path/to/claude"; an alias or a function names no file and is passed by.
            path = line.strip().rsplit(" ",1)[-1]
            if Path(path).is_absolute() and os.access(path,os.X_OK) and Path(path).name=="claude":
                return path
    except (OSError,subprocess.SubprocessError,KeyError,TypeError):
        pass
    own = Path(env.get("HOME") or Path.home())/".local/bin/claude"
    if own.is_file() and os.access(own,os.X_OK):
        return str(own)
    return "claude"


def provider_command(harness, model, brief, docker, container, *, endpoint=None, interactive=False, director=False):
    if not Path(docker).is_absolute() or not re.fullmatch(r"[a-f0-9]{64}",container):
        raise ValueError("an absolute Docker executable and immutable container ID are required")
    args = ["exec","-i",container,"node","/run/process-kit/runtime/worker-tool.cjs"]
    server = {"command":str(docker),"args":args}
    prompt = "start" if director else (brief+"\nUse the workspace tool for every project action. It starts each command "
              "in the assigned checkout. The action grant and project guidance are inside that worker.")
    selection = ["--model",model] if model else []
    if harness == "claude":
        config = json.dumps({"mcpServers":{"worker":server}})
        mode = [] if interactive else ["-p","--no-session-persistence","--output-format","stream-json","--verbose"]
        settings = {"disableAllHooks":True,"disableClaudeAiConnectors":True,"skipDangerousModePermissionPrompt":True}
        if interactive and identity_folder(harness,os.environ) is not None:
            # With the account's own folder Claude starts fast enough to send its first message before the worker
            # tool has connected, and a first message without the tool ends the turn. This one start-up step, the
            # only hook a worker has, makes the same connection itself and so outlasts Claude's own.
            listing = shlex.quote(json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/list"}))
            wait = (f"printf '%s\\n' {listing} | {shlex.join([str(docker),*args])} >/dev/null 2>&1; sleep 1")
            settings = {**settings,"disableAllHooks":False,
                        "hooks":{"SessionStart":[{"hooks":[{"type":"command","command":wait,"timeout":30}]}]}}
        return [claude_binary(),"--dangerously-skip-permissions",*mode,"--setting-sources","","--settings",
                json.dumps(settings,separators=(",",":")),"--no-chrome",
                "--strict-mcp-config","--mcp-config",config,"--tools","","--allowedTools","mcp__worker__workspace",
                *(["--disable-slash-commands"] if not interactive else []),*selection,"--",prompt]
    if harness == "copilot":
        config = json.dumps({"mcpServers":{"worker":{**server,"type":"stdio","tools":["workspace"]}}})
        return ["copilot","--no-auto-update","--disable-builtin-mcps","--no-custom-instructions","--no-ask-user",
                "--additional-mcp-config",config,"--available-tools","worker-workspace","--allow-tool","worker(workspace)",
                *selection,*(["--interactive"] if interactive else ["--output-format","json","-p"]),prompt]
    if harness == "codex":
        if not endpoint or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/mcp",endpoint):
            raise ValueError("Codex requires the assigned loopback worker endpoint")
        mode = [] if interactive else ["exec","--ignore-user-config","--ephemeral","--skip-git-repo-check","--json"]
        return ["codex","--no-daemon",*mode,
                "--dangerously-bypass-approvals-and-sandbox","--disable","shell_tool","--disable","unified_exec","--disable","apps",
                "--disable","plugins","--disable","multi_agent","--disable","multi_agent_v2","--disable","hooks",
                "--disable","computer_use","--disable","browser_use","--disable","in_app_browser",
                "--enable","skip_host_skill_discovery","--disable","skill_mcp_dependency_install","-c",'web_search="disabled"',
                "-c","mcp_servers.worker.url="+json.dumps(endpoint),
                "-c",'mcp_servers.worker.bearer_token_env_var="PROCESS_WORKER_MCP_TOKEN"',
                "-c","mcp_servers.worker.required=true",
                "-c",'mcp_servers.worker.enabled_tools=["workspace"]',
                "-c",'mcp_servers.worker.default_tools_approval_mode="approve"',
                *selection,"--",prompt]
    raise ValueError("unknown hosted worker harness")


def restrict_interactive_codex(command,cwd,env,run=subprocess.run,*,director=False):
    # The native TUI lacks exec's ignore-user-config flag. Disable every other registered MCP.
    # Inspect only names and enabled states; server configuration can contain private settings.
    end = command.index("--")
    project_trust="projects={"+json.dumps(str(cwd))+'={trust_level="trusted"}}'
    flags=[*command[:end],"-c",project_trust,
           "-c","project_doc_max_bytes=0","-c","notify=[]"]
    if director:
        flags.extend(["-c","developer_instructions="+json.dumps((Path(cwd)/"AGENTS.md").read_text())])
    def active(args):
        reply=run([*args,"mcp","list","--json"],cwd=cwd,env=env,capture_output=True,text=True,check=True,timeout=20)
        return {row["name"] for row in json.loads(reply.stdout) if row["enabled"]}
    for name in sorted(active(flags)-{"worker"}):
        if not re.fullmatch(r"[A-Za-z0-9_-]+",name):
            raise RuntimeError("cannot safely disable a configured MCP server")
        flags.extend(["-c","mcp_servers."+name+".enabled=false"])
    if active(flags)!={"worker"}:
        raise RuntimeError("interactive controller must expose only the assigned worker")
    return [*flags,*command[end:]]


def governed_command(spec, worker, image, grant, *, director=False):
    """Keep the project's dynamic brief inside the grant mounted in the worker."""
    if not spec.get("hostedWorker") or "localInference" in spec:
        return worker
    pos = worker.index(image)
    if worker[:2] != ["docker","run"] or "--network=none" not in worker[:pos] or worker[pos+1]!=spec["harness"]:
        raise ValueError("expected a disconnected registered worker")
    mounts = [worker[i+1] for i in range(2,pos-1) if worker[i]=="--mount"]
    kits = [match[1] for mount in mounts
            if (match:=re.fullmatch(r"type=bind,source=(/[^,]+),target=/run/process-kit,readonly",mount))]
    if len(kits)!=1:
        raise ValueError("expected one read-only process kit for the hosted supervisor")
    supervisor = (Path(kits[0])/"runtime/hosted_worker.py").resolve(strict=True)
    brief = grant/"hosted-brief.txt"
    brief.write_text(worker[-1])
    brief.chmod(0o444)
    options = [arg for arg in worker[2:pos] if arg!="--tty"]
    host_env=[]
    if spec["harness"]=="codex" and os.environ.get("CODEX_HOME"):
        # Herdr can discard caller environment variables when it creates the terminal.
        # Only the host supervisor needs this path for login and session metrics.
        host_env=["/usr/bin/env","CODEX_HOME="+str(Path(os.environ["CODEX_HOME"]).resolve())]
    from .worker_identity import supervisor_variables
    # The project's selected Claude account reaches the supervisor the same way, whatever the terminal inherits.
    account=supervisor_variables(spec["harness"])
    if account:
        host_env=["/usr/bin/env",*account]
    return [*host_env,sys.executable,"-IB",str(supervisor),"director" if director else "worker",spec["harness"],spec.get("model",""),
            str(grant.resolve()),image,*options]


def interactive_metrics(grant,home,harness,cwd,env,stopped):
    """Serve only this action's two signed snapshot requests while the terminal accepts input."""
    grant=Path(grant)
    monitor=Path(__file__).resolve().parents[1]/"scripts/coaching-events.js"
    for operation in ("ack","settle"):
        request=grant.parent/"outbox"/("coaching-request-"+operation)
        while not request.exists():
            if stopped.wait(.2):
                return
        record={"harness":harness,"unread":1,"sessions":[]}
        try:
            if harness=="codex":
                # Index only this controller's database. Link only its own native session into
                # the temporary metrics directory; the worker cannot read the transcript.
                logs=home/".codex/sessions"
                logs.mkdir(parents=True,exist_ok=True)
                original=Path(env.get("CODEX_HOME",Path(env["HOME"])/".codex")).resolve()/"sessions"
                databases=list((home/"state").glob("state_*.sqlite"))
                if len(databases)!=1:
                    raise ValueError("missing private Codex session index")
                with sqlite3.connect(databases[0].as_uri()+"?mode=ro",uri=True) as db:
                    paths=db.execute("select rollout_path from threads where cwd in (?,?)",
                                     (str(cwd),str(cwd.resolve()))).fetchall()
                if not paths:
                    raise ValueError("no native session for this controller")
                for (source,) in paths:
                    file=Path(source).resolve(strict=True)
                    if file.suffix!=".jsonl" or not file.is_relative_to(original):
                        raise ValueError("native transcript is outside the assigned session store")
                    shutil.copyfile(file,logs/file.name)
            if harness=="claude" and claude_home(home,env)!=home/".claude":
                # The session log is in the account's folder. Only this controller's own is copied to be measured.
                logs=project_folder(home/".claude",cwd)
                logs.mkdir(parents=True,exist_ok=True)
                for file in project_folder(claude_home(home,env),cwd).glob("*.jsonl"):
                    if not file.is_symlink():
                        shutil.copyfile(file,logs/file.name)
            script="require(process.argv[1]).collect(process.argv[2],process.argv[3]).then(r=>console.log(JSON.stringify(r)))"
            run=subprocess.run(["node","-e",script,monitor,home,harness],capture_output=True,timeout=20,check=True)
            record=json.loads(run.stdout)
        except (ValueError,OSError,subprocess.SubprocessError,sqlite3.Error):
            pass
        path=grant/("hosted-coaching-"+operation+".json")
        tmp=path.with_suffix(".new")
        tmp.write_text(json.dumps(record))
        tmp.chmod(0o444)
        tmp.replace(path)


def await_worker_tool(docker, ident, holder, deadline):
    request=json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/list"})+"\n"
    args=[docker,"exec","-i",ident,"node","/run/process-kit/runtime/worker-tool.cjs"]
    while holder.poll() is None:
        remaining=deadline-time.monotonic()
        if remaining<=0:
            break
        result=subprocess.run(args,input=request,text=True,capture_output=True,timeout=remaining)
        if result.returncode==0:
            reply=json.loads(result.stdout)
            tools=reply.get("result",{}).get("tools",[])
            if reply.get("id")==1 and [tool.get("name") for tool in tools]==["workspace"]:
                return
            raise RuntimeError("assigned executor did not advertise its workspace tool")
        if "not running" not in result.stderr.lower():
            raise RuntimeError("assigned workspace tool failed its startup check")
        time.sleep(.05)
    raise RuntimeError("assigned workspace tool did not become ready")


def wait_for_assignment(child, area):
    """Release the interactive provider once the broker has retained its result and reports."""
    while not ((area / "received-settle").is_file() and (area / "received-reports").is_file()):
        try:
            return child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            continue
    child.terminate()
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
    return 0


def start_worker(docker, cid, holder):
    """Wait for the holder's container id and for its workspace tool; return the container id."""
    deadline = time.monotonic()+20
    while time.monotonic()<deadline:
        ident = cid.read_text().strip() if cid.exists() else ""
        if re.fullmatch(r"[0-9a-f]{64}",ident):
            break
        if holder.poll() is not None:
            raise RuntimeError("assigned worker exited during startup")
        time.sleep(0.05)
    else:
        raise RuntimeError("assigned worker did not start")
    await_worker_tool(docker,ident,holder,deadline)
    return ident


def base_environment(harness):
    env = dict(os.environ)
    owner=pwd.getpwuid(os.getuid())
    env.setdefault("USER",owner.pw_name)
    env.setdefault("SHELL",owner.pw_shell)
    if harness=="claude":
        env["DISABLE_AUTOUPDATER"]="1"
        env["DISABLE_INSTALLATION_CHECKS"]="1"
    return env


SLOTS = "process-hosted-claude"  # the session folders' parent while they lived in the temporary folder
HELD = "hosted-slots"  # the same beneath the installed state folder
HOLDER = ".holder"
SLOT_SESSIONS = r"-(?:process-hosted-claude|hosted-slots)-slot-\d+-session$"  # Claude's own name for a slot's sessions


def state_home():
    """The installed process home's state folder when this supervisor runs from a kit beneath it, else None. The
    system empties the temporary folder of files nothing has read for a few days whoever still holds them, so an
    installed worker keeps its folders here; a run from a checkout or from the tests keeps to the temporary folder."""
    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()/".process"/"state"
    return home if home in Path(__file__).resolve().parents else None


def private_folder(folder):
    folder.mkdir(mode=0o700,exist_ok=True)
    found = os.lstat(folder)
    if not stat.S_ISDIR(found.st_mode) or found.st_uid!=os.getuid() or found.st_mode&0o022:
        raise RuntimeError(f"the hosted worker folder {folder.name} is not this user's private folder")
    return folder


def hosted_folder(home=None):
    """Where a turn's own folder is made: beneath the installed state folder, else None for the temporary folder."""
    home = state_home() if home is None else home
    return None if home is None else private_folder(Path(home)/"hosted")


def claude_home(tmp, env):
    """The config folder this turn's Claude runs with: the selected account's own, else the private one in `tmp`."""
    return Path(env.get("CLAUDE_CONFIG_DIR") or Path(tmp)/".claude")


def identity_folder(harness, env):
    """The selected account's Claude config folder the supervisor was started with, or None for the default account."""
    folder = env.get("CLAUDE_SECURESTORAGE_CONFIG_DIR") if harness=="claude" else None
    return Path(folder) if folder and Path(folder).is_absolute() and Path(folder).is_dir() else None


def slots_folder(home=None):
    """The one folder every hosted Claude of a selected account works beneath. Claude records trust by folder and a
    trusted folder covers what is under it, so this one entry serves every worker. A worker started before the
    folders moved keeps the one it holds in the temporary folder; the two never meet."""
    home = state_home() if home is None else home
    try:
        return private_folder(Path(tempfile.gettempdir()).resolve()/SLOTS if home is None else Path(home)/HELD)
    except RuntimeError:
        raise RuntimeError("the hosted Claude session folder is not this user's private folder") from None


TURNS = "hosted-turns"  # beneath the installed state folder: one day file of turn records per UTC day


def turn_records(home=None):
    """The folder the turns of hosted workers are recorded in for the ledger, or None when this supervisor does not run
    from an installed kit (a checkout or a test keeps no record, and none is ever kept in the temporary folder)."""
    home = state_home() if home is None else home
    return None if home is None else Path(home)/TURNS


def note_turn(folder, turn, event, **fields):
    """Append one line about a hosted turn to the folder's file of the day, for agent-ledger to join a session to its
    project. A line is one write to a file opened for appending, so no reader sees half of one. Nothing here can
    stop the turn: a record that cannot be written is only reported."""
    if folder is None or turn is None:
        return
    try:
        at = time.time()
        line = json.dumps(dict(fields,schema=1,event=event,turn=turn,at=at),separators=(",",":"))+"\n"
        descriptor = os.open(private_folder(Path(folder))/(time.strftime("%Y-%m-%d",time.gmtime(at))+".jsonl"),
                             os.O_WRONLY|os.O_APPEND|os.O_CREAT|getattr(os,"O_NOFOLLOW",0),0o600)
        try:
            os.write(descriptor,line.encode())
        finally:
            os.close(descriptor)
    except Exception as error:
        print("Hosted turn not recorded: "+fault(error),file=sys.stderr,flush=True)


def begin_turn(folder, grant, options, harness, cwd):
    """Record, when a hosted worker turn starts, the project, Task, stage and role it works for and the folder it
    runs in. Returns the turn's name, or None when nothing is recorded (no folder, or a grant that names no project)."""
    if folder is None:
        return None
    try:
        assignment = json.loads((Path(grant)/"assignment.json").read_text())
        project,issue = assignment["project"],assignment.get("issue")
        if not isinstance(project,str) or not re.fullmatch(r"[^/\s]+/[^/\s]+",project):
            return None
        stage = assignment.get("stage") if isinstance(assignment.get("stage"),str) else None
        role = next((item.split("=",2)[2] for item in options if item.startswith("--env=PROCESS_ROLE=")),None)
        turn = uuid.uuid4().hex
        note_turn(folder,turn,"start",project=project,issue=issue if type(issue) is int else None,stage=stage,role=role or None,
                  harness=harness,cwd=os.path.realpath(cwd),action=assignment.get("cause") if isinstance(assignment.get("cause"),str) else None)
        return turn
    except Exception as error:  # the record is only ever for the ledger
        print("Hosted turn not recorded: "+fault(error),file=sys.stderr,flush=True)
        return None


def process_started(pid, *, run=subprocess.run):
    """When the process started, as ps prints it, or None when it is gone."""
    try:
        reply = run(["ps","-o","lstart=","-p",str(pid)],capture_output=True,text=True,timeout=15,env=dict(os.environ,LC_ALL="C"))
    except (OSError,subprocess.SubprocessError):
        return None
    return " ".join(reply.stdout.split()) or None


def slot_holder(slot, *, started=process_started):
    """The other live process recorded as holding the slot, or None. The record names a process and when it started,
    so the number of one that ended, given to a new process, holds nothing."""
    try:
        record = json.loads((Path(slot)/HOLDER).read_text())
        pid,begun = int(record["pid"]),record["started"]
    except (OSError,ValueError,KeyError,TypeError):
        return None
    if pid==os.getpid() or not begun or started(pid)!=begun:
        return None
    return pid


@contextmanager
def session_slot(parent):
    """A working folder no other running worker holds, reused once it is free: Claude keeps a record for every
    folder it runs in, so a new folder for each turn would grow the account's own configuration without end. A slot
    is held twice over: by a lock on its lock file, and by a record of the live process that took it. A lock file
    that was removed under its holder is made again unlocked, and the record alone still keeps the slot."""
    for number in range(1,1000):
        slot = Path(parent)/f"slot-{number}"
        slot.mkdir(mode=0o700,parents=True,exist_ok=True)
        handle = open(slot/".lock","a")
        try:
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            handle.close()
            continue
        if slot_holder(slot) is not None:
            handle.close()
            continue
        record = slot/HOLDER
        try:
            fresh = slot/f"{HOLDER}.{os.getpid()}"
            fresh.write_text(json.dumps(dict(pid=os.getpid(),started=process_started(os.getpid()))))
            fresh.replace(record)
            cwd = slot/"session"
            shutil.rmtree(cwd,ignore_errors=True)
            cwd.mkdir(mode=0o700)
            yield cwd
        finally:
            shutil.rmtree(slot/"session",ignore_errors=True)
            record.unlink(missing_ok=True)
            handle.close()
        return
    raise RuntimeError("no hosted Claude session folder is free")


def trust_slots(home, parent):
    """Record once, in the account's own .claude.json, that the session folder is trusted. Claude has no flag for it:
    a worker in an unrecorded folder stops at the trust question. Nothing else in the file is changed, the entry is
    only ever added, and the file is replaced whole only if it has not changed since it was read."""
    path, key = Path(home)/".claude.json", str(parent)
    for _ in range(5):
        before = path.stat()
        data = json.loads(path.read_text())
        if not isinstance(data,dict) or not isinstance(data.setdefault("projects",{}),dict):
            raise ValueError("the account's Claude configuration is not in the expected shape")
        entry = data["projects"].setdefault(key,{})
        if not isinstance(entry,dict):
            raise ValueError("the account's Claude configuration is not in the expected shape")
        if entry.get("hasTrustDialogAccepted") is True:
            return False
        entry["hasTrustDialogAccepted"] = True
        fresh = path.with_name(f".claude.json.process-{os.getpid()}")
        try:
            fresh.write_text(json.dumps(data,indent=2))
            fresh.chmod(stat.S_IMODE(before.st_mode))
            after = path.stat()
            if (after.st_mtime_ns,after.st_size,after.st_ino)==(before.st_mtime_ns,before.st_size,before.st_ino):
                fresh.replace(path)
                return True
        finally:
            fresh.unlink(missing_ok=True)
        time.sleep(.2)
    raise RuntimeError("the account's Claude configuration kept changing; the session folder could not be trusted")


def forget_sessions(home, cwd):
    """Remove what this turn's Claude left in the account's folder for its session folder: the transcripts, which the
    process keeps in its own store, and their per-session folders."""
    folder = project_folder(home,cwd)
    if folder.is_symlink() or not folder.is_dir() or not re.search(SLOT_SESSIONS,folder.name):
        return
    for log in folder.glob("*.jsonl"):
        for name in ("session-env","file-history","todos"):
            shutil.rmtree(Path(home)/name/log.stem,ignore_errors=True)
    shutil.rmtree(folder,ignore_errors=True)


def trust_controller_home(harness, env, tmp, cwd, interactive, *, director=False):
    """Copilot trusts only the freshly-created, private controller session folder. Claude runs with the selected
    account's own config folder, as the Director Herdr starts does; the default account keeps a private one."""
    if harness=="copilot":
        env["COPILOT_HOME"]=str(Path(tmp)/".copilot")
        if interactive:
            # Only the freshly-created empty controller directory is trusted.
            home=Path(env["COPILOT_HOME"])
            home.mkdir(mode=0o700)
            (home/"config.json").write_text(json.dumps({"trusted_folders":[str(cwd.resolve())]}))
    if harness=="claude":
        account=identity_folder(harness,env)
        if account is not None:
            # The account's own folder is what signs the session in and what its usage is counted against. The
            # owner's settings, hooks, connectors, memory files and auto-memory there stay out of a worker.
            env["CLAUDE_CONFIG_DIR"]=str(account)
            env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"]="1"
            if not director:
                env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"]="1"
            env["PROCESS_HOSTED_SESSIONS"]=str(project_folder(account,cwd))
            trust_slots(account,cwd.resolve().parents[1])
            forget_sessions(account,cwd)
            return
        # Keep native credential lookup in the operator's existing scope. Trust and
        # onboarding belong to the private controller home, never the user's settings.
        env.setdefault("CLAUDE_SECURESTORAGE_CONFIG_DIR",env.get("CLAUDE_CONFIG_DIR",""))
        home=Path(tmp)/".claude"
        home.mkdir(mode=0o700)
        env["CLAUDE_CONFIG_DIR"]=str(home)
        (home/".claude.json").write_text(json.dumps({"hasCompletedOnboarding":True,
            "projects":{str(cwd.resolve()):{"hasTrustDialogAccepted":True}}}))


def install_director_instructions(harness, cwd, grant):
    instructions={"codex":"AGENTS.md","claude":"CLAUDE.md","copilot":".github/copilot-instructions.md"}
    target=cwd/instructions[harness]
    target.parent.mkdir(exist_ok=True)
    shutil.copyfile(Path(grant)/"director.md",target)


def run_interactive(cmd, harness, director, grant, tmp, cwd, env, *, resume=None):
    if harness=="codex":
        state=Path(tmp)/"state"
        state.mkdir(mode=0o700,exist_ok=True)
        cmd[2:2]=["-c","sqlite_home="+json.dumps(str(state))]
        cmd=restrict_interactive_codex(cmd,cwd,env,director=director)
        if resume:
            end=cmd.index("--")
            cmd=[*cmd[:end],"resume",resume,*cmd[end:]]
    if director:
        return subprocess.run(cmd,cwd=cwd,env=env).returncode
    (Path(grant)/"hosted-interactive").touch()
    stopped=threading.Event()
    observer=threading.Thread(target=interactive_metrics,args=(grant,Path(tmp),harness,cwd,env,stopped))
    observer.start()
    try:
        with subprocess.Popen(cmd,cwd=cwd,env=env) as child:
            if resume and not await_resumed_ack(child, Path(grant).parent):
                return RESUME_FAILED
            return wait_for_assignment(child, Path(grant).parent)
    finally:
        stopped.set()
        observer.join()


def run_headless(cmd, grant, harness, cwd, env):
    monitor=Path(__file__).resolve().parents[1]/"scripts/coaching-events.js"
    with subprocess.Popen(["node",monitor,grant,harness],stdin=subprocess.PIPE) as metrics:
        status=subprocess.run(cmd,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=metrics.stdin).returncode
        metrics.stdin.close()
        return status or metrics.wait()


def converse(plan, harness, model, docker, ident, url, grant, tmp, cwd, env, *, log=None, on_session=None):
    """Run one interactive worker turn inside its role's conversation for the issue: resume the stored one when it
    can be, start a new one otherwise, and keep what the controller leaves for the next turn. Nothing here can stop
    the turn: every failure to resume or to keep ends in an ordinary fresh controller."""
    def say(text):
        print("Worker conversation: "+text,file=log or sys.stderr,flush=True)
    result = dict(key=plan["key"],resumed=False,reason=None,session=None,sha256=None)
    named = on_session or (lambda session:None)
    try:
        meta,reason = resumable(plan,env)
    except Exception as error:  # the stored conversation is only ever an optimisation
        meta,reason = None,"the stored conversation could not be read ("+fault(error)+")"
    if harness=="codex":
        # Codex records the directory a session ran in; one stable private directory per conversation keeps a
        # resumed session in the place it expects.
        try:
            cwd = Path(plan["store"])/"session"
            cwd.mkdir(parents=True,mode=0o700,exist_ok=True)
        except OSError:
            cwd,meta,reason = Path(tmp)/"session",None,"the conversation folder could not be made"
    if meta:
        try:
            restore_conversation(plan,meta,claude_home(tmp,env),cwd)
        except (OSError,ValueError,KeyError,TypeError) as error:
            meta,reason = None,"the stored conversation could not be restored ("+fault(error)+")"
    status = None
    if meta:
        named(meta["session"])
        say(f"resuming {meta['session']} for {plan['role']} on issue {plan['issue']}")
        cmd = provider_command(harness,model,turn_prompt(plan,meta),docker,ident,endpoint=url,interactive=True)
        status = run_interactive(conversation_arguments(cmd,harness,meta["session"],True),harness,False,grant,tmp,cwd,env,
                                 resume=meta["session"])
        if status==RESUME_FAILED:
            reason,status = "the resumed controller did not take the assignment",None
        else:
            result.update(resumed=True)
    if status is None:
        if reason!="first turn":
            say(f"starting fresh for {plan['role']} on issue {plan['issue']}: {reason}")
        result.update(reason=reason)
        cmd = provider_command(harness,model,turn_prompt(plan,None),docker,ident,endpoint=url,interactive=True)
        fresh = str(uuid.uuid4())
        named(fresh)
        status = run_interactive(conversation_arguments(cmd,harness,fresh,False),harness,False,grant,tmp,cwd,env)
    try:
        kept = save_conversation(plan,tmp,cwd,env)
        if kept:
            result.update(session=kept["session"],sha256=kept["sha256"],bytes=kept["bytes"],turns=kept["turns"])
            named(kept["session"])  # a Codex session is named only once it has run
    except Exception as error:
        say(f"not kept for {plan['role']} on issue {plan['issue']}: {fault(error)}")
    try:
        record = Path(grant).parent/"conversation-result.json"
        record.write_text(json.dumps(result))
        record.chmod(0o600)
    except OSError:
        pass
    return status


def release_holder(holder):
    holder.stdin.close()
    try:
        holder.wait(timeout=10)
    except subprocess.TimeoutExpired:
        holder.terminate()
        holder.wait(timeout=10)


def supervise(mode, harness, model, grant, image, options):
    docker = shutil.which("docker")
    if not docker or not re.fullmatch(r"sha256:[a-f0-9]{64}",image):
        raise ValueError("an installed Docker executable and registered worker image are required")
    import runpy
    cleanup = runpy.run_path(str(Path(__file__).with_name("temp_cleanup.py")))
    account = identity_folder(harness,os.environ)
    # A closed terminal or a stop request leaves through the same exit as a finished turn: the worker container is
    # released and this folder is removed.
    with tempfile.TemporaryDirectory(prefix="process-hosted-",dir=hosted_folder()) as tmp, cleanup["ending_on_signals"](), \
            (session_slot(slots_folder()) if account is not None else nullcontext(Path(tmp)/"session")) as cwd:
        cleanup["claim"](tmp)
        cwd.mkdir(mode=0o700,exist_ok=True)
        turns = turn_records()
        turn = begin_turn(turns,grant,options,harness,cwd) if mode!="director" else None
        cid = Path(tmp)/"cid"
        # Docker keeps stdin open for cat. Losing the host supervisor closes this pipe.
        holder = subprocess.Popen([docker,"run","--cidfile",str(cid),*options,image,"/bin/cat"],
                                  stdin=subprocess.PIPE,stdout=subprocess.DEVNULL)
        try:
            ident = start_worker(docker,cid,holder)
            env = base_environment(harness)
            with (codex_endpoint(docker,ident,Path(grant).parent/"tool-outage.json") if harness=="codex"
                  else nullcontext((None,None))) as (url,token):
                if token:
                    env.update(CODEX_EXEC_SERVER_URL="none",PROCESS_WORKER_MCP_TOKEN=token)
                director = mode=="director"
                interactive = director or sys.stdin.isatty()
                trust_controller_home(harness,env,tmp,cwd,interactive,director=director)
                if director:
                    install_director_instructions(harness,cwd,grant)
                plan = conversation_plan(grant,harness,model) if interactive and not director else None
                if plan:
                    return converse(plan,harness,model,docker,ident,url,grant,tmp,cwd,env,
                                    on_session=lambda session:note_turn(turns,turn,"session",session=session))
                cmd = provider_command(harness,model,ASSIGNMENT,docker,ident,endpoint=url,interactive=interactive,director=director)
                if interactive:
                    return run_interactive(cmd,harness,director,grant,tmp,cwd,env)
                return run_headless(cmd,grant,harness,cwd,env)
        except SystemExit:
            # Stopped before the turn ended: its transcript leaves the temporary home before the home is removed.
            try:
                cleanup["keep_conversations"](tmp,Path(grant).parent/"recovered-conversations")
            except Exception:
                pass
            raise
        finally:
            note_turn(turns,turn,"end")
            release_holder(holder)
            if account is not None:
                forget_sessions(account,cwd)


if __name__ == "__main__":
    raise SystemExit(supervise(sys.argv[1],sys.argv[2],sys.argv[3],sys.argv[4],sys.argv[5],sys.argv[6:]))
