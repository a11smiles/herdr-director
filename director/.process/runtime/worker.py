"""Construct a disconnected worker for evidence-only operations from a trusted, preloaded image."""

import re
import json
import subprocess
from .credentials import accept_inference_grant
from .dispatch import Refused


# The most a project's declared tools may raise a worker's limits to. A worker holds a team seat beside others on
# one machine, so a project asks within this and the image build refuses more.
PIDS_FLOOR, PIDS_CEILING = 256, 4096
MEMORY_CEILING_MB = 8192
_LIMITS = {}


def image_limits(image, run=subprocess.run):
    """The limits the worker image was built to need, from its labels: {"pids": n, "memoryMb": n}, each optional.

    scripts/worker-image.py writes them from the project's declared tools after its preflight. An image without
    them, or one that cannot be read, asks for nothing."""
    if image in _LIMITS:
        return _LIMITS[image]
    found = {}
    try:
        seen = run(["docker", "image", "inspect", "--format",
                    '{{index .Config.Labels "process.worker-pids"}} {{index .Config.Labels "process.worker-memory-mb"}}',
                    image], capture_output=True, text=True, timeout=20)
        words = seen.stdout.split() if seen.returncode == 0 and isinstance(seen.stdout, str) else []
        for key, word in zip(("pids", "memoryMb"), words):
            if word.isdigit() and int(word) > 0:
                found[key] = int(word)
        if seen.returncode == 0 and isinstance(seen.stdout, str):
            _LIMITS[image] = found
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        pass
    return found


def resource_flags(image, *, browser=False, matrix=False, limits=image_limits):
    """A worker's process and memory limits: the usual ones, raised to what its image asks within the ceiling."""
    asked = limits(image)
    pids = max(PIDS_FLOOR, min(asked.get("pids", 0), PIDS_CEILING))
    usual = 3072 if matrix else (2048 if browser else 1024)
    memory = max(usual, min(asked.get("memoryMb", 0), MEMORY_CEILING_MB))
    return [f"--pids-limit={pids}",
            f"--memory={memory}m" if memory != usual else ("--memory=3g" if matrix else ("--memory=2g" if browser else "--memory=1g"))]


def worker_argv(image, command, *, terminal=False, browser=False, matrix=False):
    if not isinstance(image, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("an immutable local worker image ID is required")
    if (
        not isinstance(command, (tuple, list))
        or not command
        or not all(isinstance(arg, str) and arg and "\0" not in arg for arg in command)
    ):
        raise ValueError("invalid worker argument list")
    return [
        "docker",
        "run",
        "--rm",
        # Names the container as this kit's, so one that outlives its run is recognised and removed.
        "--label=process.kit=1",
        *(["--init"] if matrix else []),
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        # A package install or a test runner starts many processes at once. A worker at its limit cannot even
        # start the command that would report on them.
        *resource_flags(image, browser=browser, matrix=matrix),
        "--cpus=1",
        "--env=HOME=/tmp",
        ("--tmpfs=/tmp:rw,exec,nosuid,nodev,size=512m" if command[0] == "copilot"
         else "--tmpfs=/tmp:rw,nosuid,nodev,size=512m"),
        "--interactive",
        *(["--tty"] if terminal else []),
        image,
        *command,
    ]


def inference_worker(image, command, peer_id, server_image, grant, *, project, action, now, terminal=False, run=subprocess.run):
    """Join only the private loopback namespace of this action's registered inference container."""
    if not re.fullmatch(r"[0-9a-f]{64}", peer_id) or not re.fullmatch(r"sha256:[0-9a-f]{64}", server_image):
        raise Refused("immutable inference container and image required")
    accept_inference_grant(grant,project=project,action=action,destination=peer_id,now=now)
    reply = run(["docker","inspect","--type","container",peer_id],capture_output=True,text=True,timeout=15,check=True)
    peer, = json.loads(reply.stdout)
    labels = peer["Config"].get("Labels") or {}
    host = peer["HostConfig"]
    if (peer["Id"] != peer_id or peer["Image"] != server_image or not peer["State"]["Running"]
            or labels.get("process.project") != project or labels.get("process.action") != action
            or host["NetworkMode"] != "none" or host["Privileged"] or not host["ReadonlyRootfs"]
            or host.get("PortBindings") or host.get("CapAdd") or host.get("Devices")
            or "ALL" not in (host.get("CapDrop") or [])
            or not any(s.split("=",1)[0]=="no-new-privileges" for s in (host.get("SecurityOpt") or []))):
        raise Refused("inference destination is outside the isolated action")
    argv = worker_argv(image,command,terminal=terminal)
    argv[argv.index("--network=none")] = "--network=container:" + peer_id
    return argv
