"""A project-local socket for signed broker packets. Only the supervisor selects the endpoint."""
import json
import errno
import fcntl
import os
from pathlib import Path
import socket
import socketserver
import stat
import subprocess

from .dispatch import Refused

MAX_PACKET = 131072


def handle_packet(stream, apply):
    raw = stream.readline(MAX_PACKET + 2)
    if not raw.endswith(b"\n") or len(raw) > MAX_PACKET + 1:
        raise Refused("invalid packet length")
    packet = json.loads(raw)
    if not isinstance(packet, dict) or set(packet) != {"request", "signature"}:
        raise Refused("invalid signed packet")
    request = packet["request"]
    if not isinstance(request, dict) or request.get("operation") not in {"start", "resume", "dispatch", "ack", "settle"}:
        raise Refused("operation unavailable on agent channel")
    return apply(request, packet["signature"])


class AgentChannel(socketserver.UnixStreamServer):
    def __init__(self, path, apply, *, poll=None):
        path = Path(path)
        directory = path.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077):
            raise Refused("broker socket requires a private supervisor directory")
        self.apply = apply
        self.poll = poll
        fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self.lock = os.fdopen(fd, "r+")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if path.exists() or path.is_symlink():
                info = path.lstat()
                # A restart of the machine can give the volume another device number, so the socket this broker left
                # is known by its inode: the recorded device is not required to match.
                if not stat.S_ISSOCK(info.st_mode) or self.lock.read().rpartition("/")[2] != str(info.st_ino):
                    raise Refused("agent socket path is already occupied")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(1)
                    if probe.connect_ex(str(path)) != errno.ECONNREFUSED:
                        raise Refused("previous agent channel is still reachable")
                path.unlink()
            super().__init__(str(path), AgentRequest)
            self.identity = path.lstat()
            self.lock.seek(0)
            self.lock.truncate()
            self.lock.write(f"{self.identity.st_dev}/{self.identity.st_ino}")
            self.lock.flush()
            os.fsync(fd)
        except BaseException:
            self.lock.close()
            raise

    def service_actions(self):
        if self.poll is not None:
            self.poll()

    def server_close(self):
        super().server_close()
        path = Path(self.server_address)
        if hasattr(self, "identity") and path.exists() and os.path.samestat(self.identity, path.lstat()):
            path.unlink()
        self.lock.close()


class AgentRequest(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        try:
            result = {"accepted": True, "result": handle_packet(self.rfile, self.server.apply)}
        except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            result = {"accepted": False}
        try:
            self.wfile.write(json.dumps(result).encode() + b"\n")
        except OSError:
            pass  # The committed reservation retains the outcome after a caller disconnects.


def submit(path, packet):
    raw = json.dumps(packet, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_PACKET:
        raise Refused("request too large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(60)
        client.connect(str(path))
        client.sendall(raw + b"\n")
        with client.makefile("rb") as source:
            response = source.readline(MAX_PACKET + 2)
    if len(response) > MAX_PACKET + 1 or not response.endswith(b"\n"):
        raise Refused("broker reply incomplete")
    result = json.loads(response)
    if result.get("accepted") is not True:
        raise Refused("broker refused signed request")
    return result["result"]
