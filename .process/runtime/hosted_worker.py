"""Connect the authenticated harness to one disconnected worker over Docker exec stdio."""
import json
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time


@contextmanager
def codex_endpoint(docker, container):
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
            try:
                reply = subprocess.run([docker,"exec","-i",container,"node","/run/process-kit/runtime/worker-tool.cjs"],
                                       input=json.dumps(message).encode()+b"\n",capture_output=True,timeout=310,check=True)
            except (OSError, subprocess.SubprocessError):
                self.send_error(503)
                return
            self.send_response(200 if reply.stdout else 202)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(reply.stdout)))
            self.end_headers()
            self.wfile.write(reply.stdout)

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
        return ["claude","--dangerously-skip-permissions",*mode,"--setting-sources","","--settings",
                '{"disableAllHooks":true,"disableClaudeAiConnectors":true,"skipDangerousModePermissionPrompt":true}',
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


def trust_controller_home(harness, env, tmp, cwd, interactive):
    """Copilot and Claude trust only the freshly-created, private controller session folder."""
    if harness=="copilot":
        env["COPILOT_HOME"]=str(Path(tmp)/".copilot")
        if interactive:
            # Only the freshly-created empty controller directory is trusted.
            home=Path(env["COPILOT_HOME"])
            home.mkdir(mode=0o700)
            (home/"config.json").write_text(json.dumps({"trusted_folders":[str(cwd.resolve())]}))
    if harness=="claude":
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


def run_interactive(cmd, harness, director, grant, tmp, cwd, env):
    if harness=="codex":
        state=Path(tmp)/"state"
        state.mkdir(mode=0o700)
        cmd[2:2]=["-c","sqlite_home="+json.dumps(str(state))]
        cmd=restrict_interactive_codex(cmd,cwd,env,director=director)
    if director:
        return subprocess.run(cmd,cwd=cwd,env=env).returncode
    (Path(grant)/"hosted-interactive").touch()
    stopped=threading.Event()
    observer=threading.Thread(target=interactive_metrics,args=(grant,Path(tmp),harness,cwd,env,stopped))
    observer.start()
    try:
        with subprocess.Popen(cmd,cwd=cwd,env=env) as child:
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
    with tempfile.TemporaryDirectory(prefix="process-hosted-") as tmp:
        cwd = Path(tmp)/"session"
        cwd.mkdir(mode=0o700)
        cid = Path(tmp)/"cid"
        # Docker keeps stdin open for cat. Losing the host supervisor closes this pipe.
        holder = subprocess.Popen([docker,"run","--cidfile",str(cid),*options,image,"/bin/cat"],
                                  stdin=subprocess.PIPE,stdout=subprocess.DEVNULL)
        try:
            ident = start_worker(docker,cid,holder)
            env = base_environment(harness)
            with (codex_endpoint(docker,ident) if harness=="codex" else nullcontext((None,None))) as (url,token):
                if token:
                    env.update(CODEX_EXEC_SERVER_URL="none",PROCESS_WORKER_MCP_TOKEN=token)
                director = mode=="director"
                interactive = director or sys.stdin.isatty()
                trust_controller_home(harness,env,tmp,cwd,interactive)
                if director:
                    install_director_instructions(harness,cwd,grant)
                prompt="Read /run/process-grant/hosted-brief.txt inside your worker and carry out that assignment."
                cmd = provider_command(harness,model,prompt,docker,ident,endpoint=url,interactive=interactive,director=director)
                if interactive:
                    return run_interactive(cmd,harness,director,grant,tmp,cwd,env)
                return run_headless(cmd,grant,harness,cwd,env)
        finally:
            release_holder(holder)


if __name__ == "__main__":
    raise SystemExit(supervise(sys.argv[1],sys.argv[2],sys.argv[3],sys.argv[4],sys.argv[5],sys.argv[6:]))
