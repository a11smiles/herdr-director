"""Keep the broker and Herdr disposable while using existing native provider logins."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess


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
