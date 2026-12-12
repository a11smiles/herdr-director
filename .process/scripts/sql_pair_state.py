"""Private SQL-pair intent and cleanup evidence; caller holds the actual lease.

Private primitives of sql_pair.py.
No lifecycle, CLI, allocator, capacity ledger, credentials or SQL capabilities.
"""
import contextlib
import copy
import json
import math
import os
import re
import secrets
import stat
import time
from pathlib import Path

SETTINGS = MEMORY = None  # set by configure() from sql_pair_config.settings()
PORTS = ()


def configure(settings):
    """Sets this module's project settings (sql_pair_config.settings()): the pools, the container names, the labels and the
    memory of each kind. This module imports nothing that can run code, so its caller passes them in."""
    global SETTINGS, MEMORY, PORTS
    SETTINGS, MEMORY = settings, settings["memory"]
    PORTS = tuple(kind + "_port" for kind in MEMORY)


def private_path(path, missing=False):
    """Canonical private JSON file in an existing owned 0700 directory."""
    path = Path(path)
    try:
        if not path.is_absolute() or ".." in path.parts or str(path.resolve()) != str(path) or path.suffix != ".json":
            raise ValueError
        parent = path.parent.stat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ValueError
        if missing and not path.exists():
            return path
        found = path.lstat()
        if not stat.S_ISREG(found.st_mode) or found.st_uid != os.getuid() or stat.S_IMODE(found.st_mode) != 0o600:
            raise ValueError
    except (OSError, ValueError, RuntimeError):
        raise ValueError("%r: expected canonical owned 0700 storage and a regular 0600 JSON file" % str(path)) from None
    return path


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Repeated JSON field")
        result[key] = value
    return result


def read_private(path):
    path = private_path(path)
    try:
        before = path.lstat()
        parent = path.parent.stat()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as handle:
            found = os.fstat(handle.fileno())
            if (not stat.S_ISREG(found.st_mode) or found.st_uid != os.getuid()
                    or stat.S_IMODE(found.st_mode) != 0o600
                    or (found.st_dev, found.st_ino) != (before.st_dev, before.st_ino)):
                raise ValueError
            value = json.load(handle, object_pairs_hook=unique_object)
            after = path.lstat()
            folder = path.parent.lstat()
            if ((found.st_dev, found.st_ino) != (after.st_dev, after.st_ino)
                    or (parent.st_dev, parent.st_ino) != (folder.st_dev, folder.st_ino)):
                raise ValueError
            private_path(path)
            return value
    except (OSError, ValueError, RecursionError):
        raise ValueError("%r: invalid private JSON" % str(path)) from None


def read_plan(path):
    value = read_private(path)
    _validate_plan(value, path)
    return value


def _validate_plan(value, path):
    keys = {"pool", "task", "image"} | set(PORTS)
    if (type(value) is not dict or set(value) != keys
            or not isinstance(value["pool"], str) or value["pool"] not in SETTINGS["pools"]
            or not isinstance(value["task"], str) or not re.fullmatch(r"issue-[1-9][0-9]*", value["task"])
            or not isinstance(value["image"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value["image"])
            or any(type(value[k]) is not int or not 1024 <= value[k] <= 65535 for k in PORTS)
            or len({value[k] for k in PORTS}) != len(PORTS)):
        raise ValueError("%r: invalid fixed SQL-pair plan" % str(path))


def identity(live, expected):
    """Return exact ID and one-to-one anonymous-volume provenance."""
    try:
        if (not re.fullmatch(r"[0-9a-f]{64}", live["id"])
                or live["name"] != "/" + expected["name"] or live["image"] != expected["image"]
                or live["labels"].get(SETTINGS["pool_label"]) != expected["pool"]
                or live["labels"].get(SETTINGS["owner_label"]) != expected["nonce"]
                or live["ports"] != {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(expected["port"])}]}
                or type(live["memory"]) is not int or live["memory"] != expected["memory"]
                or live["privileged"] is not False or live["network"] != "bridge"
                or live["binds"] not in (None, []) or live["user_mounts"] not in (None, [])
                or live["auto_remove"] is not False):
            raise ValueError
        declared = expected.get("volumes", [])
        if (type(live["volumes"]) not in (dict, type(None))
                or set(live["volumes"] or {}) != set(declared)
                or type(live["mounts"]) is not list or len(live["mounts"]) != len(declared)):
            raise ValueError
        volumes = []
        for mount in live["mounts"]:
            if (mount["Type"] != "volume" or not re.fullmatch(r"[0-9a-f]{64}", mount["Name"])
                    or mount["Destination"] not in declared or mount["RW"] is not True):
                raise ValueError
            volumes.append(mount["Name"])
        if (len(set(volumes)) != len(volumes)
                or {mount["Destination"] for mount in live["mounts"]} != set(declared)):
            raise ValueError
        by_destination = {mount["Destination"]: mount["Name"] for mount in live["mounts"]}
        return live["id"], [by_destination[destination] for destination in declared]
    except (TypeError, KeyError, ValueError, AttributeError):
        raise ValueError("SQL-pair resource identity/configuration mismatch") from None


def save_state(path, state):
    path = private_path(path, missing=True)
    try:
        volumes = state["entries"][0]["expected"]["volumes"] if state["entries"] else []
        _validate_state(state, state["plan"], volumes, path)
    except (KeyError, TypeError, IndexError, ValueError):
        raise ValueError("%r: invalid SQL-pair intent" % str(path)) from None
    if path.exists():
        previous = read_recovery_state(state["plan"], path, volumes)
        if (state["plan"] != previous["plan"] or state["nonce"] != previous["nonce"]
                or len(state["entries"]) < len(previous["entries"])
                or any(old["expected"] != new["expected"]
                       or old["id"] is not None and old["id"] != new["id"]
                       or old["volumes"] and old["volumes"] != new["volumes"]
                       for old, new in zip(previous["entries"], state["entries"]))):
            raise ValueError("%r: immutable SQL-pair intent changed" % str(path))
    parent = path.parent.lstat()
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = ".sql-pair-" + secrets.token_hex(16)
    created = False
    try:
        opened = os.fstat(folder)
        if ((opened.st_dev, opened.st_ino) != (parent.st_dev, parent.st_ino)
                or opened.st_uid != os.getuid() or stat.S_IMODE(opened.st_mode) != 0o700):
            raise ValueError("%r: private directory changed" % str(path))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        created = True
        with os.fdopen(fd, "w") as handle:
            found = os.fstat(handle.fileno())
            if not stat.S_ISREG(found.st_mode) or found.st_uid != os.getuid() or stat.S_IMODE(found.st_mode) != 0o600:
                raise ValueError("%r: temporary intent is not private" % str(path))
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        current = path.parent.lstat()
        if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError("%r: private directory changed" % str(path))
        private_path(path, missing=True)
        os.replace(temporary, path.name, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        try:
            if created:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=folder)
        finally:
            os.close(folder)


def expected(plan, nonce, kind, volumes):
    return {"name": SETTINGS["container"](plan["pool"], kind), "pool": plan["pool"], "nonce": nonce,
            "image": plan["image"], "port": plan[kind + "_port"], "memory": MEMORY[kind], "volumes": volumes}


def read_recovery_state(plan, state_path, expected_volumes):
    value = read_private(state_path)
    _validate_state(value, plan, expected_volumes, state_path)
    return value


def _validate_state(value, plan, volumes, path):
    try:
        _validate_plan(plan, path)
        if (type(volumes) is not list or any(type(v) is not str or not v.startswith("/")
                                          or ".." in v.split("/") or "\x00" in v or "\n" in v for v in volumes)
                or len(set(volumes)) != len(volumes)):
            raise ValueError
        if (type(value) is not dict or set(value) != {"plan", "nonce", "entries", "cleanup"}
                or value["plan"] != plan or type(value["nonce"]) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", value["nonce"])
                or type(value["entries"]) is not list or len(value["entries"]) > 2
                or value["cleanup"] not in ("pending", "complete")):
            raise ValueError
        _validate_plan(value["plan"], path)
        for kind, entry in zip(MEMORY, value["entries"]):
            if (type(entry) is not dict or set(entry) != {"expected", "id", "volumes", "status"}
                    or type(entry["expected"]["port"]) is not int
                    or type(entry["expected"]["memory"]) is not int
                    or entry["expected"] != expected(plan, value["nonce"], kind, volumes)
                    or entry["status"] not in ("pending-create", "pending-remove", "ready", "removed")
                    or entry["id"] is not None and (type(entry["id"]) is not str
                                                   or not re.fullmatch(r"[0-9a-f]{64}", entry["id"]))
                    or type(entry["volumes"]) is not list
                    or any(type(v) is not str or not re.fullmatch(r"[0-9a-f]{64}", v) for v in entry["volumes"])
                    or len(set(entry["volumes"])) != len(entry["volumes"])):
                raise ValueError
            if entry["status"] == "pending-create":
                if ((entry["id"] is None and entry["volumes"])
                        or len(entry["volumes"]) not in (0, len(volumes))):
                    raise ValueError
            elif entry["id"] is None or len(entry["volumes"]) != len(volumes):
                raise ValueError
        if value["cleanup"] == "complete" and any(e["status"] != "removed" for e in value["entries"]):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("%r: invalid SQL-pair recovery journal" % str(path)) from None


def _remaining(absolute_deadline):
    if type(absolute_deadline) not in (int, float) or not math.isfinite(absolute_deadline):
        raise ValueError("SQL-pair cleanup requires a finite absolute deadline")
    if time.monotonic() >= absolute_deadline:
        raise TimeoutError("SQL-pair cleanup deadline reached")


def reconcile(entry, state, path, transport, absolute_deadline):
    _remaining(absolute_deadline)
    target = entry["id"] or entry["expected"]["name"]
    live = transport.inspect_container(target, absolute_deadline)
    verified, volumes = identity(live, entry["expected"])
    if entry["id"] is not None and verified != entry["id"]:
        raise ValueError("SQL-pair recorded ID was substituted")
    if entry["volumes"] and entry["volumes"] != volumes:
        raise ValueError("SQL-pair recorded anonymous volumes were substituted")
    _remaining(absolute_deadline)
    old = copy.deepcopy(entry)
    entry.update(id=verified, volumes=volumes, status="pending-remove")
    try:
        save_state(path, state)
    except (OSError, ValueError):
        entry.clear()
        entry.update(old)
        raise
    _remaining(absolute_deadline)
    if transport.remove_container(verified, absolute_deadline) is not None:
        raise ValueError("SQL-pair removal was not acknowledged")
    _remaining(absolute_deadline)
    entry["status"] = "removed"
    try:
        save_state(path, state)
    except (OSError, ValueError):
        entry["status"] = "pending-remove"
        raise


def cleanup_owned(state, state_path, transport, absolute_deadline):
    """Cleanup only; B retains the actual lease and signal/deadline boundary."""
    try:
        volumes = state["entries"][0]["expected"]["volumes"] if state["entries"] else []
        durable = read_recovery_state(state["plan"], state_path, volumes)
        if durable != state:
            raise ValueError
    except (ValueError, TypeError, KeyError, IndexError):
        raise ValueError("%r: cleanup requires the exact private recovery journal" % str(state_path)) from None
    for entry in reversed(state["entries"]):
        if entry["status"] == "removed":
            continue
        try:
            reconcile(entry, state, state_path, transport, absolute_deadline)
        except (ValueError, RuntimeError, TimeoutError, OSError):
            continue
    state["cleanup"] = "pending"
    try:
        _remaining(absolute_deadline)
        if all(entry["status"] == "removed" for entry in state["entries"]):
            state["cleanup"] = "complete"
    except (ValueError, TimeoutError):
        # Invalid or expired deadlines leave cleanup pending for recovery.
        pass
    try:
        save_state(state_path, state)
        _remaining(absolute_deadline)
        found = Path(state_path).stat()
        journal = {"path": str(state_path), "device": found.st_dev, "inode": found.st_ino}
    except (OSError, ValueError):
        state["cleanup"] = "pending"
        journal = {"path": str(state_path), "device": None, "inode": None}
    return dict(version=1, journal=journal,
                **copy.deepcopy(state))
