"""Provision an explicitly registered, loopback-only local inference target for one worker."""
import hashlib
import json
from pathlib import Path
import re
import secrets
import subprocess
import time

from .credentials import WorkerGrant
from .dispatch import Refused
from .worker import inference_worker


def provider_settings(harness, model, token):
    base = "http://127.0.0.1:8000"
    if harness == "claude":
        return {"ANTHROPIC_BASE_URL":base, "ANTHROPIC_API_KEY":token,
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1"}, []
    if harness == "copilot":
        return {"COPILOT_PROVIDER_BASE_URL":base+"/v1", "COPILOT_PROVIDER_TYPE":"openai",
                "COPILOT_PROVIDER_WIRE_API":"responses", "COPILOT_PROVIDER_API_KEY":token,
                "COPILOT_PROVIDER_MODEL_ID":model, "COPILOT_PROVIDER_WIRE_MODEL":model}, []
    if harness == "codex":
        return {"PROCESS_INFERENCE_TOKEN":token}, [
            "-c",'model_provider="process_local"', "-c",'model_providers.process_local.name="Process local"',
            "-c",'model_providers.process_local.base_url="'+base+'/v1"',
            "-c",'model_providers.process_local.env_key="PROCESS_INFERENCE_TOKEN"',
            "-c",'model_providers.process_local.wire_api="responses"']
    raise Refused("unregistered inference harness")


def provision(area, project, action, image, command, spec):
    config = spec["localInference"]
    server_image = config["serverImage"]
    ttl = config["ttlSeconds"]
    model = spec.get("model")
    if (not isinstance(model,str) or not re.fullmatch("[A-Za-z0-9._/-]{1,160}",model)
            or spec["role"] == "governor" or not re.fullmatch("sha256:[0-9a-f]{64}",server_image)
            or type(ttl) is not int or not 1 <= ttl <= 86400):
        raise Refused("invalid local inference registration")
    weights = Path(config["weights"]).resolve(strict=True)
    if not weights.is_file() or any(c in str(weights) for c in [",",'"',"\r","\n"]):
        raise Refused("invalid local model path")
    with weights.open("rb") as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
        if digest.hexdigest() != config["weightsSha256"]:
            raise Refused("model bytes differ from registered digest")
    token = secrets.token_urlsafe(32)
    settings, args = provider_settings(spec["harness"],model,token)
    secrets_dir = area/"inference"
    secrets_dir.mkdir(mode=0o700)
    try:
        return _start_peer(secrets_dir, weights, model, ttl, token, settings, args,
                           project, action, image, command, server_image)
    except Exception:
        release(area, project, action)
        raise


def _start_peer(secrets_dir, weights, model, ttl, token, settings, args,
                project, action, image, command, server_image):
    keys = secrets_dir/"server-key"
    keys.write_text(token+"\n")
    keys.chmod(0o444)
    env_file = secrets_dir/"worker.env"
    env_file.write_text("".join(k+"="+v+"\n" for k,v in settings.items()))
    env_file.chmod(0o600)
    expires = int(time.time()) + ttl
    result = subprocess.run(["docker","run","--detach","--rm","--pull=never","--network=none",
        "--label","process.kit=1","--label","process.project="+project,"--label","process.action="+action,
        "--read-only","--cap-drop=ALL","--security-opt=no-new-privileges","--user=65534:65534",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=64m","--memory=4g","--pids-limit=128","--cpus=4",
        "--mount",f"type=bind,source={weights},target=/model.gguf,readonly",
        "--mount",f"type=bind,source={keys},target=/key,readonly","--entrypoint=/usr/bin/timeout",
        server_image,"--kill-after=5",str(ttl),"/app/llama-server","-m","/model.gguf",
        "--alias",model,"--host","127.0.0.1","--port","8000","--api-key-file","/key",
        "-c","24576","-np","1","--threads","4","--ubatch-size","128","--cache-ram","0"],
        capture_output=True,text=True,check=True,timeout=60)
    peer = result.stdout.strip()
    if not re.fullmatch("[0-9a-f]{64}",peer):
        raise Refused("inference server launch returned no container receipt")
    # Supervisor-only metadata. Workers see their scoped credential through Docker's env file.
    (secrets_dir/"receipt.json").write_text(json.dumps({"container":peer,"expires":expires}))
    try:
        deadline = time.monotonic() + min(ttl,60)
        while time.monotonic() < deadline:
            ready = subprocess.run(["docker","exec",peer,"curl","--max-time","2","-fsS",
                                    "http://127.0.0.1:8000/health"],capture_output=True,timeout=5)
            if ready.returncode == 0:
                break
            time.sleep(.25)
        else:
            raise Refused("local inference target failed its readiness check")
        grant = WorkerGrant(project,action,peer,frozenset({"inference"}),expires)
        argv = inference_worker(image,[command[0],*args,*command[1:]],peer,server_image,grant,
                                project=project,action=action,now=int(time.time()),terminal=True)
        pos = argv.index(image)
        return [*argv[:pos],"--env-file",str(env_file),*argv[pos:]]
    except BaseException:
        subprocess.run(["docker","rm","-f",peer],capture_output=True,timeout=20)
        raise


def release(area, project, action):
    folder = area/"inference"
    receipt = folder/"receipt.json"
    if not receipt.exists():
        for name in ("worker.env", "server-key"):
            (folder/name).unlink(missing_ok=True)
        return
    peer = json.loads(receipt.read_text())["container"]
    if not re.fullmatch("[0-9a-f]{64}",peer):
        raise Refused("invalid inference cleanup receipt")
    def registered():
        return subprocess.check_output(["docker","ps","-aq","--no-trunc","--filter","id="+peer,
            "--filter","label=process.project="+project,"--filter","label=process.action="+action],
            timeout=15,text=True).splitlines()
    ids = registered()
    if ids:
        if ids != [peer]:
            raise Refused("ambiguous inference cleanup receipt")
        removed = subprocess.run(["docker","rm","-f",peer],capture_output=True,timeout=20)
        if removed.returncode and registered():
            raise Refused("inference container cleanup needs retry")
    for name in ("worker.env","server-key","receipt.json"):
        (folder/name).unlink(missing_ok=True)
