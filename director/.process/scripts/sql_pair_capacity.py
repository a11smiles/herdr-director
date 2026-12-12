"""Private VM capacity authority. Only B's protected operator may integrate this module.

No CLI, resource effects, environment selectors or automatic stale-owner reclamation.
Transport is the protected operator's fixed read-only capacity/inspection adapter.
"""
import contextlib
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import time

_SETTINGS = _AUTHORITY = _LEASE_DIRECTORY = _MEMORY = _PORTS = None  # set by configure() from sql_pair_config.settings()
_OVERHEAD = 2 * 1024 ** 3
_STOP = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
_PLAN_KEYS = None


def configure(settings):
    """Sets this module's project settings (sql_pair_config.settings()): the pools, the container names, the memory of
    each kind, the capacity ledger folder and the project lease folder. This module imports nothing that can run code, so
    its caller passes them in."""
    global _SETTINGS, _AUTHORITY, _LEASE_DIRECTORY, _MEMORY, _PORTS, _PLAN_KEYS
    _SETTINGS = settings
    _AUTHORITY, _LEASE_DIRECTORY, _MEMORY = settings["authority"], settings["lease_directory"], settings["memory"]
    _PORTS = tuple(kind + "_port" for kind in _MEMORY)
    _PLAN_KEYS = {"pool", "task", "nonce", "image"} | set(_PORTS)


def _remaining(deadline):
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise ValueError("Invalid absolute capacity deadline")
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("Capacity deadline reached; reservation may remain pending")
    return left


def _matches(pattern, value):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _plan(value):
    if (type(value) is not dict or set(value) != _PLAN_KEYS
            or value["pool"] not in _SETTINGS["pools"]
            or not _matches(r"issue-[1-9][0-9]*", value["task"])
            or not _matches(r"[0-9a-f]{64}", value["nonce"])
            or not _matches(r"sha256:[0-9a-f]{64}", value["image"])
            or any(type(value[key]) is not int or not 1024 <= value[key] <= 65535
                   for key in _PORTS)
            or len({value[key] for key in _PORTS}) != len(_PORTS)):
        raise ValueError("Invalid fixed capacity plan")


def _private(found, mode, directory=False):
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(found.st_mode) or found.st_uid != os.getuid()
            or stat.S_IMODE(found.st_mode) != mode or (not directory and found.st_nlink != 1)):
        raise ValueError("Capacity storage must be private and owned")


@contextlib.contextmanager
def _file(folder, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=folder)
    try:
        found = os.fstat(fd)
        _private(found, 0o600)
        if not os.path.samestat(found, os.stat(name, dir_fd=folder, follow_symlinks=False)):
            raise ValueError("Capacity file identity changed")
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def _authority(deadline):
    _remaining(deadline)
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, _STOP)
    folder = None
    try:
        created = False
        try:
            _AUTHORITY.mkdir(mode=0o700)
            created = True
        except FileExistsError:
            # Reuse the shared authority only after the ownership checks below.
            pass
        if _AUTHORITY.resolve() != _AUTHORITY:
            raise ValueError("Capacity authority cannot be a link")
        folder = os.open(_AUTHORITY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private(os.fstat(folder), 0o700, True)
        # Lock the atomically created directory itself. Concurrent O_CREAT opens of
        # a new lock file can fail on APFS; no second lock inode is necessary.
        while True:
            _remaining(deadline)
            try:
                fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(min(0.01, _remaining(deadline)))
        if not os.path.samestat(os.fstat(folder), os.stat(_AUTHORITY, follow_symlinks=False)):
            raise ValueError("Capacity authority directory changed")
        parent = os.open(_AUTHORITY.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        if created:
            _save(folder, {}, deadline)
        yield folder
    finally:
        try:
            if folder is not None:
                os.close(folder)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _lease(held, pool):
    """Verify B's actual open-file description owns the fixed project pool flock.

    B remains responsible for its complete allocator admission and other lease files.
    First prove exclusion using a different open description, then prove the supplied
    description owns that lock. Never acquire an unlocked file as authentication.
    """
    if type(held) not in (tuple, list) or not held:
        raise ValueError("Actual allocator handles required")
    if _LEASE_DIRECTORY.resolve() != _LEASE_DIRECTORY:
        raise ValueError("Assigned lease directory cannot be a link")
    folder = os.open(_LEASE_DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _private(os.fstat(folder), 0o700, True)
        with _file(folder, pool, os.O_RDWR) as probe:
            expected = os.fstat(probe)
            matching = []
            for handle in held:
                if not hasattr(handle, "fileno"):
                    raise ValueError("Actual allocator handles required")
                if os.path.samestat(os.fstat(handle.fileno()), expected):
                    matching.append(handle)
            if len(matching) != 1:
                raise ValueError("Assigned pool handle missing")
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fcntl.flock(matching[0], fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                raise ValueError("Assigned pool lock is not already held")
    finally:
        os.close(folder)


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Repeated capacity ledger field")
        result[key] = value
    return result


def _binding(value):
    if type(value) is not dict or set(value) != _PLAN_KEYS | {"state_path"}:
        raise ValueError("Invalid capacity binding")
    _plan({key: value[key] for key in _PLAN_KEYS})
    path = value["state_path"]
    if type(path) is not str or not Path(path).is_absolute() or str(Path(path).resolve()) != path:
        raise ValueError("Invalid capacity state path")


def _observed(value):
    if (type(value) is not dict or set(value) != {"id", "volumes"}
            or not _matches(r"[0-9a-f]{64}", value["id"])
            or type(value["volumes"]) is not list
            or any(not _matches(r"[0-9a-f]{64}", item) for item in value["volumes"])
            or len(set(value["volumes"])) != len(value["volumes"])):
        raise ValueError("Invalid observed capacity identity")


def _load(folder):
    try:
        with _file(folder, "ledger.json", os.O_RDONLY) as fd:
            data = os.read(fd, 1048577)
            if len(data) > 1048576:
                raise ValueError("Capacity ledger exceeds bounded size")
            ledger = json.loads(data, object_pairs_hook=_unique)
    except FileNotFoundError:
        raise ValueError("Capacity ledger missing; uncertain reservations cannot be discarded") from None
    if type(ledger) is not dict:
        raise ValueError("Invalid capacity ledger")
    for nonce, record in ledger.items():
        if type(record) is not dict or set(record) != {"binding", "observed", "released"}:
            raise ValueError("Invalid capacity reservation")
        _binding(record["binding"])
        if nonce != record["binding"]["nonce"] or type(record["released"]) is not bool:
            raise ValueError("Invalid capacity reservation identity")
        observed = record["observed"]
        if type(observed) is not dict or not set(observed) <= set(_MEMORY):
            raise ValueError("Invalid capacity observations")
        for entry in observed.values():
            _observed(entry)
        if record["released"] and set(observed) != set(_MEMORY):
            raise ValueError("Released reservation lacks exact identities")
    return ledger


def _save(folder, ledger, deadline):
    data = json.dumps(ledger, sort_keys=True, separators=(",", ":")).encode()
    if len(data) > 1048576:
        raise ValueError("Capacity ledger exceeds bounded size")
    name = "pending-" + secrets.token_hex(16)
    try:
        with _file(folder, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL) as fd:
            offset = 0
            while offset < len(data):
                _remaining(deadline)
                written = os.write(fd, data[offset:])
                if written <= 0:
                    raise OSError("Capacity write made no progress")
                offset += written
            os.fsync(fd)
        _remaining(deadline)
        os.replace(name, "ledger.json", src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
        _remaining(deadline)
    finally:
        try:
            os.unlink(name, dir_fd=folder)
        except FileNotFoundError:
            # A successful atomic replace already consumed the temporary name.
            pass


def reserve_pair(plan, state_path, absolute_deadline, transport, *, lease):
    """Persist charge before returning an immutable JSON binding authorizing B's effects."""
    _plan(plan)
    binding = dict(plan, state_path=str(state_path))
    _binding(binding)
    with _authority(absolute_deadline) as folder:
        _lease(lease, plan["pool"])
        ledger = _load(folder)
        if plan["nonce"] in ledger:
            raise ValueError("Capacity nonce already used; reconcile existing reservation")
        usage = transport.capacity(absolute_deadline)
        _remaining(absolute_deadline)
        if (type(usage) is not dict or set(usage) != {"total", "allocated"}
                or any(type(usage[key]) is not int or usage[key] < 0 for key in usage)):
            raise ValueError("Invalid VM capacity observation")
        charged = sum(not record["released"] for record in ledger.values()) * sum(_MEMORY.values())
        if usage["total"] < usage["allocated"] + charged + sum(_MEMORY.values()) + _OVERHEAD:
            raise ValueError("Docker VM lacks fixed-pair capacity and overhead")
        ledger[plan["nonce"]] = {"binding": binding, "observed": {}, "released": False}
        _save(folder, ledger, absolute_deadline)
        _lease(lease, plan["pool"])
        return json.dumps(binding, sort_keys=True)


def reconcile_reservation(handle, cleanup_disposition, absolute_deadline, transport, *, lease):
    """Independently reconcile exact owned identity. Disposition never grants release.

    Unknown IDs cannot be discharged by absence alone: a lost create may still finish.
    Observe/persist both exact identities while present before cleanup, then inspect
    their names, IDs and volume names for absence under a fresh actual pool lease.
    """
    binding = json.loads(handle, object_pairs_hook=_unique)
    _binding(binding)
    with _authority(absolute_deadline) as folder:
        _lease(lease, binding["pool"])
        ledger = _load(folder)
        record = ledger.get(binding["nonce"])
        if record is None or record["binding"] != binding:
            raise ValueError("Reservation handle does not match durable binding")
        if record["released"]:
            return "released"
        snapshot = transport.inspect_pair(json.loads(json.dumps(record)), absolute_deadline)
        _remaining(absolute_deadline)
        if (type(snapshot) is not dict or set(snapshot) != {"entries", "absent_ids", "absent_volumes"}
                or type(snapshot["entries"]) is not dict or set(snapshot["entries"]) != set(_MEMORY)
                or any(type(snapshot[key]) is not list
                       or any(not _matches(r"[0-9a-f]{64}", item) for item in snapshot[key])
                       for key in ("absent_ids", "absent_volumes"))):
            raise ValueError("Invalid independent capacity reconciliation")
        for kind, memory in _MEMORY.items():
            live = snapshot["entries"][kind]
            if live is None:
                continue
            if (type(live) is not dict
                    or set(live) != {"id", "name", "nonce", "pool", "image", "port", "memory", "volumes"}
                    or live["name"] != _SETTINGS["container"](binding["pool"], kind)
                    or any(live[key] != binding[key] for key in ("nonce", "pool", "image"))
                    or type(live["port"]) is not int or live["port"] != binding[kind + "_port"]
                    or type(live["memory"]) is not int or live["memory"] != memory):
                raise ValueError("Ambiguous or foreign SQL-pair identity; capacity stays charged")
            identity = {"id": live["id"], "volumes": live["volumes"]}
            _observed(identity)
            if kind in record["observed"] and record["observed"][kind] != identity:
                raise ValueError("Observed SQL-pair identity changed; capacity stays charged")
            record["observed"][kind] = identity
        observed = record["observed"]
        safe = (set(observed) == set(_MEMORY) and all(item is None for item in snapshot["entries"].values())
                and all(entry["id"] in snapshot["absent_ids"]
                        and all(volume in snapshot["absent_volumes"] for volume in entry["volumes"])
                        for entry in observed.values()))
        _lease(lease, binding["pool"])
        record["released"] = safe
        _save(folder, ledger, absolute_deadline)
        return "released" if safe else "pending"
