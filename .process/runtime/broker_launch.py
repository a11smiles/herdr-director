"""Start the broker by naming its interpreter, and correct an installed broker that was started by exec'ing a `#!` file.

On macOS the kernel leaks 1 KiB (zone data.kalloc.1024) every time a `#!` file is exec'd by a process that has a
`#!`-started process in its own history, and the taint is inherited through binaries and a re-exec. A broker that
launchd starts as `~/.process/bin/process-broker serve ...` (a `#!/usr/bin/env python3` file) is such a process, and so
is everything below it. The job's ProgramArguments must name the interpreter: `[python, -B, process-broker, serve, ...]`.

launchd reads a job's ProgramArguments only when the job is bootstrapped, so correcting an installed broker takes the
job out and back in. The broker cannot do that to itself (booting out kills the process that asks), so at its start,
before it serves anything, `ensure` writes the corrected plist (the original kept beside it), hands a one-shot launchd
job of its own (/bin/sh, no `#!` file) the work, and exits with the restart code. The one-shot job waits for the broker's
process to be gone, boots the broker's job out, bootstraps the corrected plist (the original again when that fails)
and removes itself. The broker has started nothing yet, so no step is in flight; a broker that was started by a
release restart has already waited for the steps the old one had in flight. A broker that is already explicit does
nothing. A correction is tried at most ATTEMPTS times an hour: after that the broker serves on, `LAUNCH` says it was not
started explicitly, and machine_health tells the owner."""
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .launch_argv import argv_for

PREFIX = "local.herdr.process-broker."
ATTEMPTS = 3
WINDOW = 3600
RELOAD_EXIT = 75
# What the broker found about its own launch: {"explicit": True|False|None, "first": argument 0, "label": job label}.
# None: not started by launchd, or launchd could not be read. Set by `ensure` at the broker's start.
LAUNCH = {}

# Runs as a launchd job of its own (/bin/sh -c SCRIPT relaunch DOMAIN LABEL PLIST ORIGINAL SELF SELFPLIST).
SCRIPT = r'''domain=$1; label=$2; plist=$3; orig=$4; me=$5; mine=$6
i=0
while [ "$i" -lt 90 ] && launchctl print "$domain/$label" 2>/dev/null | grep -q '^[[:space:]]*pid = '; do sleep 1; i=$((i+1)); done
launchctl bootout "$domain/$label" 2>/dev/null
j=0
while [ "$j" -lt 30 ] && launchctl print "$domain/$label" >/dev/null 2>&1; do sleep 1; j=$((j+1)); done
if ! launchctl bootstrap "$domain" "$plist"; then
  cp "$orig" "$plist" && launchctl bootstrap "$domain" "$plist"
fi
rm -f "$mine"
launchctl bootout "$domain/$me"
'''


def is_explicit(arguments):
    """Whether a job that runs `arguments` starts a program rather than exec'ing a `#!` file (None: no arguments)."""
    if not arguments:
        return None
    return len(argv_for(arguments[0])) == 1


def loaded_arguments(label, uid, run=subprocess.run):
    """(ProgramArguments, plist path) of the job as launchd has it loaded, from `launchctl print`; None when it can't be read."""
    try:
        done = run(["launchctl", "print", f"gui/{uid}/{label}"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:
        return None
    lines, found, path, inside = str(done.stdout).splitlines(), [], None, False
    for line in lines:
        text = line.strip()
        if inside:
            if text == "}":
                break
            found.append(text)
        elif text == "arguments = {":
            inside = True
        elif path is None and text.startswith("path = "):
            path = text[len("path = "):]
    return (found, path) if found else None


def write_plist(path, data):
    """Atomically replace `path` with the property list `data`, keeping its mode."""
    path = Path(path)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as out:
        try:
            plistlib.dump(data, out)
            out.flush()
            os.chmod(out.name, mode)
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def attempts_left(state_file, now):
    """The attempts this hour still allows; records one when it returns a positive number."""
    try:
        recent = [at for at in json.loads(Path(state_file).read_text()) if now - at < WINDOW]
    except (OSError, ValueError, TypeError):
        recent = []
    if len(recent) >= ATTEMPTS:
        return 0
    Path(state_file).parent.mkdir(parents=True, exist_ok=True)
    Path(state_file).write_text(json.dumps(recent + [now]))
    return ATTEMPTS - len(recent)


def ensure(*, env=None, platform=sys.platform, uid=None, run=subprocess.run, home=None, clock=time.time, leave=sys.exit,
           say=lambda text: print(text, file=sys.stderr, flush=True)):
    """Called first in `process-broker serve`. Records in LAUNCH whether launchd started this broker with an interpreter;
    when it did not, corrects the job (see the module) and leaves with RELOAD_EXIT. Never raises."""
    LAUNCH.clear()
    env = os.environ if env is None else env
    label = env.get("XPC_SERVICE_NAME", "")
    if platform != "darwin" or not label.startswith(PREFIX):
        return LAUNCH
    try:
        uid = os.getuid() if uid is None else uid
        home = Path(home or Path.home())
        loaded = loaded_arguments(label, uid, run)
        if loaded is None:
            LAUNCH.update(explicit=None, first="", label=label)
            return LAUNCH
        arguments, loaded_path = loaded
        explicit = is_explicit(arguments)
        LAUNCH.update(explicit=explicit, first=arguments[0], label=label)
        if explicit:
            return LAUNCH
        state = home/".process"/"state"/"broker-launch"
        if not attempts_left(state/(label+".attempts"), clock()):
            say(f"Broker launch: {label} was started by exec'ing {arguments[0]}, a `#!` file, which leaks kernel memory on "
                f"every `#!` script it starts; the correction was tried {ATTEMPTS} times in the last hour and is not tried again until it has passed")
            return LAUNCH
        plist = Path(loaded_path or home/"Library"/"LaunchAgents"/(label+".plist"))
        with plist.open("rb") as stream:
            data = plistlib.load(stream)
        current = [str(word) for word in data.get("ProgramArguments", [])]
        corrected = is_explicit(current)
        original = state/(label+".original.plist")
        state.mkdir(parents=True, exist_ok=True)
        if not corrected:
            original.write_bytes(plist.read_bytes())
            data["ProgramArguments"] = [*argv_for(current[0]), *current[1:]]
            write_plist(plist, data)
        elif not original.exists():
            original.write_bytes(plist.read_bytes())
        job = label+".relaunch"
        job_plist = state/(job+".plist")
        write_plist(job_plist, {"Label": job, "RunAtLoad": True, "ProgramArguments": [
            "/bin/sh", "-c", SCRIPT, "relaunch", f"gui/{uid}", label, str(plist), str(original), job, str(job_plist)],
            "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}})
        done = run(["launchctl", "bootstrap", f"gui/{uid}", str(job_plist)], capture_output=True, text=True, timeout=30)
        if done.returncode:
            say(f"Broker launch: {label} could not be corrected ({' '.join(str(done.stderr).split())[:160]}); it serves on")
            return LAUNCH
        say(f"Broker launch: {label} was started by exec'ing {arguments[0]}, a `#!` file; it now starts as "
            f"{' '.join(argv_for(current[0]))}. Restarting once so launchd loads it")
        leave(RELOAD_EXIT)
    except SystemExit:
        raise
    except Exception as error:
        say(f"Broker launch could not be checked: {' '.join(str(error).split())[:160]}")
    return LAUNCH


def fault():
    """The one line machine_health says when this broker was started by exec'ing a `#!` file, or None."""
    if LAUNCH.get("explicit") is False:
        return (f"{LAUNCH.get('label')} was started by exec'ing {LAUNCH.get('first')}, a `#!` file: every `#!` script it starts "
                "leaks 1 KiB of kernel memory on this macOS")
    return None
