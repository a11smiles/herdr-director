"""Keep the broker and Herdr disposable while using existing native provider logins."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time


def send_when_ready(hc, terminal, text, env, *, deadline_seconds=30):
    """Only repeat an explicitly undelivered send while Herdr is starting the terminal."""
    deadline = time.monotonic() + deadline_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Herdr terminal did not become ready within the delivery deadline")
        result = subprocess.run([hc,"send",terminal,text],env=env,capture_output=True,text=True,timeout=remaining)
        if result.returncode != 5:
            return result
        try:
            error = json.loads(result.stderr)["error"]
        except (ValueError,TypeError,KeyError):
            return result
        if (not isinstance(error,dict) or error.get("kind") != "unavailable"
                or error.get("message") != f"{terminal} is still starting: its output has not settled"
                or not str(error.get("hint","")).startswith("nothing was typed;")):
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return result
        time.sleep(min(0.25,remaining))


def stop_private_core(env):
    socket = Path(env["HC_SOCKET"])
    if not socket.is_socket():
        return

    def hc(*args):
        return subprocess.check_output(["hc", *args], env=env, text=True, timeout=30)

    failure = None
    try:
        for terminal in json.loads(hc("ls", "--all", "--json"))["terminals"]:
            address = terminal["address"]
            try:
                subprocess.run(["hc", "kill", address], env=env, capture_output=True, timeout=20)
                hc("rm", address)
            except subprocess.SubprocessError as error:
                if failure is None:
                    failure = error
    finally:
        hc("server", "stop")
    if failure is not None:
        raise failure


def configure_provider(root, env, harness):
    env["PATH"] = os.environ["PATH"]
    # GitHub CLI telemetry can recreate XDG_STATE_HOME after the fixture exits.
    env["GH_TELEMETRY"] = "0"
    if harness == "codex":
        env["CODEX_HOME"] = str(Path(os.environ.get("CODEX_HOME", Path.home()/".codex")).resolve())
        return
    if harness not in {"claude", "copilot"}:
        raise ValueError("unknown hosted harness")
    program = shutil.which(harness)
    if not program:
        raise RuntimeError(f"registered provider {harness} must already be installed")
    binaries = root/"provider-bin"
    binaries.mkdir()
    wrapper = binaries/harness
    guard = []
    if harness == "claude" and shutil.which("sandbox-exec"):
        home = Path.home()
        policy = ('(version 1)(allow default)(deny file-write* (subpath '+json.dumps(str(home))+'))'
                  +'(allow file-write* (subpath '+json.dumps(str(home/".process/vetting"))+'))')
        guard = ["sandbox-exec", "-p", policy]
    wrapper.write_text("#!/bin/sh\nexport HOME="+shlex.quote(str(Path.home()))+
                       "\nexport PATH="+shlex.quote(os.environ["PATH"])+"\nexec "+
                       shlex.join([*guard, str(Path(program).resolve(strict=True))])+' "$@"\n')
    wrapper.chmod(0o755)
    env["PATH"] = str(binaries)+os.pathsep+env["PATH"]
