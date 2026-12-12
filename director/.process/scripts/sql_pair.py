"""Protected task-owned SQL pair; no caller-supplied commands, SQL or resource options."""
import contextlib
import json
import os
import re
import runpy
import secrets
import signal
import socket
import stat
import subprocess
import sys
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
try:
    SETTINGS = runpy.run_path(str(HERE / "sql_pair_config.py"))["settings"]()  # sqlPools of project.json
    capacity = runpy.run_path(str(HERE / "sql_pair_capacity.py"))
    state_api = runpy.run_path(str(HERE / "sql_pair_state.py"))
    capacity["configure"](SETTINGS)
    state_api["configure"](SETTINGS)
except ValueError as error:  # project.json sqlPools.pair is missing or unusable (sql_pair_config.py): refuse before docker
    if __name__ == "__main__":
        print("sql-pair: %s" % error, file=sys.stderr)
        raise SystemExit(2)
    raise
STOP = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
DOCKER = SETTINGS["docker"]
SQLCMD = SETTINGS["sqlcmd"]
QUERY = "SET NOCOUNT ON; SELECT 1;"
LIFETIME = 600
CLEANUP_RESERVE = 240
MEMORY = SETTINGS["memory"]
INSPECT = ('{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
           '"labels":{{json .Config.Labels}},"ports":{{json .HostConfig.PortBindings}},'
           '"memory":{{json .HostConfig.Memory}},"privileged":{{json .HostConfig.Privileged}},'
           '"network":{{json .HostConfig.NetworkMode}},"binds":{{json .HostConfig.Binds}},'
           '"mounts":{{json .Mounts}},"volumes":{{json .Config.Volumes}},'
           '"user_mounts":{{json .HostConfig.Mounts}},"auto_remove":{{json .HostConfig.AutoRemove}}}')


def allocator():
    return runpy.run_path(str(HERE / "sql-lease.py"))  # the shared kit's allocator, beside this script


def private_file(path):
    """`path` when it is an owned regular 0600 file with no link in it or above it; else a ValueError."""
    path = Path(os.path.abspath(path))
    if any(item.is_symlink() for item in (path, *path.parents)):
        raise ValueError("Symlink paths are not allowed")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
        raise ValueError("Private input must be an owned regular 0600 file")
    return path


def private_path(path, missing=False):
    """Canonical private JSON file in an existing owned 0700 directory; no traversal or links."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or str(path.resolve()) != str(path) or path.suffix != ".json":
        raise ValueError("%s: expected a canonical absolute JSON path" % path)
    try:
        parent = path.parent.stat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ValueError("%s: parent must be owned 0700 storage" % path)
        if missing and not path.exists():
            return path
        private_file(path)
    except (OSError, ValueError):
        raise ValueError("%s: expected an owned regular 0600 file" % path) from None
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
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as handle:
            found = os.fstat(handle.fileno())
            if not stat.S_ISREG(found.st_mode) or found.st_uid != os.getuid() or stat.S_IMODE(found.st_mode) != 0o600:
                raise ValueError("private file changed")
            return json.load(handle, object_pairs_hook=unique_object)
    except (OSError, ValueError, RecursionError):
        raise ValueError("%s: invalid private JSON" % path) from None


def read_plan(path):
    value = read_private(path)
    keys = {"pool", "task", "image"} | {kind + "_port" for kind in MEMORY}
    if (type(value) is not dict or set(value) != keys
            or not isinstance(value["pool"], str) or value["pool"] not in SETTINGS["pools"]
            or not isinstance(value["task"], str) or not re.fullmatch(r"issue-[1-9][0-9]*", value["task"])
            or not isinstance(value["image"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value["image"])
            or any(type(value[kind + "_port"]) is not int or not 1024 <= value[kind + "_port"] <= 65535 for kind in MEMORY)
            or len({value[kind + "_port"] for kind in MEMORY}) != len(MEMORY)):
        raise ValueError("%s: invalid fixed SQL-pair plan" % path)
    return value


def remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("SQL-pair deadline reached; recovery may remain pending")
    return left


def bounded_clock(deadline):
    def sleep(seconds):
        time.sleep(min(seconds, remaining(deadline)))
        remaining(deadline)
    return types.SimpleNamespace(monotonic=time.monotonic, sleep=sleep)


@contextlib.contextmanager
def leased(plan, deadline):
    """Reuse the complete allocator policy and hold its actual files through the caller's cleanup."""
    api = allocator()
    env = dict(os.environ)
    pools, settings = api["load"](env)
    if not pools or env.get(pools["variable"], plan["pool"]) != plan["pool"]:
        raise ValueError("Assigned and inherited SQL pool differ")
    paths, admission_path = api["lease_paths"](pools, settings, env)
    full_plan = api["current"](env)
    if plan["pool"] not in full_plan[0]:
        raise ValueError("Assigned SQL pool is not currently leasable")
    held, folders = [], []
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP)
    try:
        folders = api["open_folders"](paths)
        with api["open_admission"](admission_path) as admission:
            pool, held, _ = api["acquire"](folders, admission, full_plan, remaining(deadline), lambda line: None,
                                           lambda: api["current"](env), clock=bounded_clock(deadline))
        if pool != plan["pool"]:
            raise ValueError("Acquired SQL pool differs from assignment")
        api["record"](held, plan["task"])
        remaining(deadline)
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        yield held
    finally:
        signal.pthread_sigmask(signal.SIG_BLOCK, STOP)
        try:
            api["release_all"](held, True)
        finally:
            try:
                for handle in held:
                    with contextlib.suppress(OSError):
                        handle.close()
            finally:
                try:
                    api["close_folders"](folders)
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def identity(live, expected):
    """Return an exact verified ID and anonymous-volume provenance, never a name deletion target."""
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
        if set(live["volumes"] or {}) != set(declared) or len(live["mounts"]) != len(declared):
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
        return live["id"], volumes
    except (TypeError, KeyError, ValueError, AttributeError):
        raise ValueError("SQL-pair resource identity/configuration mismatch") from None


def save_state(path, state):
    path = private_path(path, missing=True)
    temporary = path.parent / (".sql-pair-" + secrets.token_hex(16))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def reconcile(entry, state, path, docker):
    target = entry["id"] or entry["expected"]["name"]
    live = json.loads(docker(["inspect", "--type", "container", "--format", INSPECT, target]))
    verified, volumes = identity(live, entry["expected"])
    if entry["id"] is not None and verified != entry["id"]:
        raise ValueError("SQL-pair recorded ID was substituted")
    entry.update(id=verified, volumes=volumes, status="pending-remove")
    save_state(path, state)
    docker(["rm", "--force", "--volumes", verified])
    entry["status"] = "removed"
    save_state(path, state)


def check_docker():
    found = os.stat(DOCKER)
    if (os.path.realpath(DOCKER) != DOCKER or not stat.S_ISREG(found.st_mode)
            or found.st_uid not in (0, os.getuid()) or found.st_mode & 0o022 or not os.access(DOCKER, os.X_OK)):
        raise ValueError("Pinned local Docker executable is unavailable")


def docker(args, deadline, folder):
    """Local pinned CLI only, bounded and captured. Never expose Docker diagnostics or use caller context."""
    check_docker()
    timeout = min(30, remaining(deadline))
    try:
        result = subprocess.run([DOCKER, "--host", "unix:///var/run/docker.sock", "--config", str(folder)] + args,
                                env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise TimeoutError("Docker operation timed out; recovery may remain pending") from None
    except OSError:
        raise RuntimeError("Docker operation failed; diagnostics suppressed") from None
    if result.returncode:
        raise RuntimeError("Docker operation failed; diagnostics suppressed")
    return result.stdout.strip()


def image_volumes(plan, call):
    image = json.loads(call(["image", "inspect", "--format", '{"id":{{json .Id}},"volumes":{{json .Config.Volumes}}}',
                            plan["image"]]))
    if image["id"] != plan["image"] or type(image["volumes"]) not in (dict, type(None)):
        raise ValueError("Verified already-local immutable SQL image is required")
    return sorted(image["volumes"] or {})


class PairTransport:
    """Fixed module adapters over the operator's pinned, bounded Docker transport."""
    def __init__(self, folder):
        self.folder = folder

    def capacity(self, deadline):
        total = json.loads(docker(["info", "--format", "{{json .MemTotal}}"], deadline, self.folder))
        rows = docker(["container", "ls", "--all", "--no-trunc", "--format",
                       '{"id":{{json .ID}},"names":{{json .Names}}}'], deadline, self.folder)
        allocated = 0
        for line in rows.splitlines():
            row = json.loads(line)
            if not re.fullmatch(r"[0-9a-f]{64}", row["id"]):
                raise ValueError("Cannot verify Docker capacity")
            usage = json.loads(docker(["inspect", "--type", "container", "--format",
                                      '{"running":{{json .State.Running}},"memory":{{json .HostConfig.Memory}}}',
                                      row["id"]], deadline, self.folder))
            if type(usage["running"]) is not bool:
                raise ValueError("Cannot verify Docker capacity")
            if usage["running"]:
                if type(usage["memory"]) is not int or usage["memory"] <= 0:
                    raise ValueError("Cannot reserve beside an unlimited container")
                allocated += usage["memory"]
        return {"total": total, "allocated": allocated}

    def containers(self, deadline):
        rows = docker(["container", "ls", "--all", "--no-trunc", "--format",
                       '{"id":{{json .ID}},"names":{{json .Names}}}'], deadline, self.folder)
        found = {}
        for line in rows.splitlines():
            row = json.loads(line)
            if (type(row) is not dict or set(row) != {"id", "names"}
                    or type(row["id"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", row["id"])
                    or type(row["names"]) is not str or not row["names"] or row["names"] in found
                    or row["id"] in found.values()):
                raise ValueError("Cannot verify exact container inventory")
            found[row["names"]] = row["id"]
        return found

    def inspect_container(self, target, deadline):
        fixed = {SETTINGS["container"](pool, kind) for pool in SETTINGS["pools"] for kind in MEMORY}
        if type(target) is not str or not (re.fullmatch(r"[0-9a-f]{64}", target) or target in fixed):
            raise ValueError("Invalid fixed SQL-pair inspection target")
        return json.loads(docker(["inspect", "--type", "container", "--format", INSPECT, target],
                                 deadline, self.folder))

    def remove_container(self, verified_id, deadline):
        if type(verified_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", verified_id):
            raise ValueError("Removal requires an exact verified container ID")
        acknowledgement = docker(["rm", "--force", "--volumes", verified_id], deadline, self.folder)
        if acknowledgement != verified_id:
            raise ValueError("SQL-pair removal was not acknowledged")

    def observed_entry(self, config, entry, cid, deadline):
        live = self.inspect_container(cid, deadline)
        verified, volumes = state_api["identity"](live, config)
        if (verified != cid or entry is not None and
                (entry["id"] is not None and entry["id"] != verified
                 or entry["volumes"] and entry["volumes"] != volumes)):
            raise ValueError("SQL-pair journal identity was substituted")
        return dict(config, id=verified, volumes=volumes)

    def absent_volumes(self, observed, deadline):
        rows = docker(["volume", "ls", "--format", "{{json .Name}}"], deadline, self.folder)
        names = [json.loads(line) for line in rows.splitlines()]
        if any(type(name) is not str or not name for name in names) or len(set(names)) != len(names):
            raise ValueError("Cannot verify exact volume inventory")
        return [volume for entry in observed.values() for volume in entry["volumes"] if volume not in names]

    def inspect_pair(self, record, deadline):
        binding = record["binding"]
        path = Path(binding["state_path"])
        if path.parent != self.folder:
            raise ValueError("Capacity journal directory differs")
        plan = {key: value for key, value in binding.items() if key not in ("nonce", "state_path")}
        volumes = image_volumes(plan, lambda args: docker(args, deadline, self.folder))
        state = state_api["read_recovery_state"](plan, path, volumes)
        if state["nonce"] != binding["nonce"]:
            raise ValueError("Capacity journal nonce differs")
        inventory = self.containers(deadline)
        entries = {}
        for index, kind in enumerate(MEMORY):
            config = expected(plan, binding["nonce"], kind, volumes)
            entry = state["entries"][index] if index < len(state["entries"]) else None
            cid = inventory.get(config["name"])
            entries[kind] = self.observed_entry(config, entry, cid, deadline) if cid else None
        absent_ids = [entry["id"] for entry in record["observed"].values()
                      if entry["id"] not in inventory.values()]
        return {"entries": entries, "absent_ids": absent_ids,
                "absent_volumes": self.absent_volumes(record["observed"], deadline)}


def preflight(plan, call):
    """Reserve fixed limits plus VM overhead; reject existing names and occupied loopback ports."""
    capability = call(["exec", "--help"])
    if not re.search(r"(?m)^\s+--env-file\s", capability):
        raise ValueError("Pinned Docker lacks the required private readiness env-file capability")
    volumes = image_volumes(plan, call)
    total = json.loads(call(["info", "--format", "{{json .MemTotal}}"] ))
    rows = call(["container", "ls", "--all", "--no-trunc", "--format", '{"id":{{json .ID}},"names":{{json .Names}}}'])
    allocated = 0
    for line in rows.splitlines():
        row = json.loads(line)
        if row["names"] in [SETTINGS["container"](plan["pool"], kind) for kind in MEMORY]:
            raise ValueError("SQL-pair name already exists; no resource is adopted")
        if not re.fullmatch(r"[0-9a-f]{64}", row["id"]):
            raise ValueError("Cannot verify Docker capacity")
        usage = json.loads(call(["inspect", "--type", "container", "--format",
                                 '{"running":{{json .State.Running}},"memory":{{json .HostConfig.Memory}}}', row["id"]]))
        if usage["running"]:
            if type(usage["memory"]) is not int or usage["memory"] <= 0:
                raise ValueError("Cannot reserve capacity beside an unlimited container")
            allocated += usage["memory"]
    if type(total) is not int or total < allocated + sum(MEMORY.values()) + 2 * 1024 ** 3:
        raise ValueError("Docker VM lacks fixed-pair capacity and overhead")
    for kind in MEMORY:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", plan[kind + "_port"]))
            except OSError:
                raise ValueError("Assigned loopback SQL port is unavailable") from None
    return volumes


def credentials(folder):
    password = secrets.token_urlsafe(36) + "aA1!"
    values = {"create.env": "ACCEPT_EULA=Y\nMSSQL_SA_PASSWORD=" + password + "\n",
              "readiness.env": "SQLCMDPASSWORD=" + password + "\n"}
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        found = os.fstat(directory)
        if found.st_uid != os.getuid() or stat.S_IMODE(found.st_mode) != 0o700:
            raise ValueError("Credential storage must be owned 0700")
        for name, value in values.items():
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            with os.fdopen(fd, "w") as handle:
                handle.write(value)
                handle.flush()
                os.fsync(handle.fileno())
    finally:
        os.close(directory)


def expected(plan, nonce, kind, volumes):
    return {"name": SETTINGS["container"](plan["pool"], kind), "pool": plan["pool"], "nonce": nonce,
            "image": plan["image"], "port": plan[kind + "_port"], "memory": MEMORY[kind], "volumes": volumes}


def create_pair(plan, state, path, volumes, call, work_deadline):
    metadata = {}
    for kind in MEMORY:
        remaining(work_deadline)
        config = expected(plan, state["nonce"], kind, volumes)
        entry = {"expected": config, "id": None, "volumes": [], "status": "pending-create"}
        state["entries"].append(entry)
        state_api["save_state"](path, state)  # durable unpredictable nonce intent precedes daemon acceptance
        cid = call(["create", "--pull=never", "--name", config["name"],
                    "--label", SETTINGS["pool_label"] + "=" + plan["pool"], "--label", SETTINGS["owner_label"] + "=" + state["nonce"],
                    "--memory", str(config["memory"]), "--publish", "127.0.0.1:%d:1433" % config["port"],
                    "--env-file", str(path.parent / "create.env"), plan["image"]])
        if not re.fullmatch(r"[0-9a-f]{64}", cid):
            raise ValueError("Create returned no exact container ID; recovery remains pending")
        entry["id"] = cid
        state_api["save_state"](path, state)
        live = json.loads(call(["inspect", "--type", "container", "--format", INSPECT, cid]))
        verified, entry["volumes"] = state_api["identity"](live, config)
        if verified != cid:
            raise ValueError("Created container ID was substituted")
        state_api["save_state"](path, state)
        call(["start", cid])
        try:
            call(["container", "exec", cid, SQLCMD, "-?"])
        except RuntimeError:
            raise ValueError("Pinned SQL readiness executable is unavailable") from None
        while True:
            remaining(work_deadline)
            try:
                reply = call(["exec", "--env-file", str(path.parent / "readiness.env"), cid, SQLCMD,
                              "-S", "localhost", "-U", "sa", "-C", "-b", "-h", "-1", "-W", "-Q", QUERY])
            except RuntimeError:
                reply = ""  # SQL may still be starting; the same fixed command shares the work deadline.
            if reply.strip() == "1":
                break
            bounded_clock(work_deadline).sleep(1)
        live = json.loads(call(["inspect", "--type", "container", "--format", INSPECT, cid]))
        verified, entry["volumes"] = state_api["identity"](live, config)
        if verified != cid:
            raise ValueError("Created container ID was substituted")
        entry["status"] = "ready"
        state_api["save_state"](path, state)
        metadata[kind] = {"container": config["name"], "port": config["port"], "memory_bytes": config["memory"]}
    return metadata


def cleanup(state, path, call):
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP)
    try:
        for entry in reversed(state["entries"]):
            if entry["status"] == "removed":
                continue
            try:
                reconcile(entry, state, path, call)
            except (ValueError, RuntimeError, TimeoutError, OSError):
                # Keep exact intended name and unknown-ID state when reconciliation cannot establish identity.
                continue
        state["cleanup"] = "complete" if all(entry["status"] == "removed" for entry in state["entries"]) else "pending"
        save_state(path, state)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


@contextlib.contextmanager
def handling_signals():
    """The in-process owner unwinds cleanup on ordinary stop; cleanup itself masks repeated stops."""
    previous = {}
    def stopped(number, frame):
        raise InterruptedError("SQL-pair interrupted; inspect private recovery state")
    try:
        for number in STOP:
            previous[number] = signal.signal(number, stopped)
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


@contextlib.contextmanager
def owned_pair(plan, state_path):
    """Fixed driver library context: the real lease remains owned through yield and bounded cleanup."""
    plan = dict(plan)
    end = time.monotonic() + LIFETIME
    work_deadline = end - CLEANUP_RESERVE
    path = private_path(state_path, missing=True)
    if path.exists():
        raise ValueError("%s: lifecycle requires a new state; use recover for existing intent" % path)
    with handling_signals(), leased(plan, work_deadline) as held:
        call = lambda args: docker(args, work_deadline, path.parent)
        volumes = preflight(plan, call)
        credentials(path.parent)
        state = {"plan": plan, "nonce": secrets.token_hex(32), "entries": [], "cleanup": "pending"}
        state_api["save_state"](path, state)
        transport = PairTransport(path.parent)
        reservation = capacity["reserve_pair"](dict(plan, nonce=state["nonce"]), path,
                                                 work_deadline, transport, lease=held)
        try:
            yield create_pair(plan, state, path, volumes, call, work_deadline)
        finally:
            dispose(state, path, reservation, transport, held, end)
        if state["cleanup"] != "complete":
            raise RuntimeError("SQL-pair cleanup pending; use the fixed recover form")


def dispose(state, path, reservation, transport, held, deadline):
    """Retain the actual allocator lease and signal boundary through module disposition."""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP)
    try:
        capacity["reconcile_reservation"](reservation, None, deadline, transport, lease=held)
        disposition = state_api["cleanup_owned"](state, path, transport, deadline)
        state["cleanup"] = "pending"
        state_api["save_state"](path, state)
        result = capacity["reconcile_reservation"](reservation, disposition, deadline, transport, lease=held)
        if result == "released":
            state["cleanup"] = disposition["cleanup"]
            state_api["save_state"](path, state)
        return result
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def recover(plan, state_path):
    plan = dict(plan)
    end = time.monotonic() + LIFETIME
    path = private_path(state_path)
    state = state_api["read_private"](path)
    if (type(state) is not dict or set(state) != {"plan", "nonce", "entries", "cleanup"}
            or state["plan"] != plan or not isinstance(state["nonce"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", state["nonce"]) or type(state["entries"]) is not list
            or len(state["entries"]) > 2 or state["cleanup"] not in ("pending", "complete")):
        raise ValueError("%s: invalid SQL-pair recovery journal" % path)
    with handling_signals(), leased(plan, end - CLEANUP_RESERVE) as held:
        call = lambda args: docker(args, end, path.parent)
        volumes = image_volumes(plan, call)
        state = state_api["read_recovery_state"](plan, path, volumes)
        reservation = json.dumps(dict(plan, nonce=state["nonce"], state_path=str(path)), sort_keys=True)
        dispose(state, path, reservation, PairTransport(path.parent), held, end)
        if state["cleanup"] != "complete":
            raise RuntimeError("SQL-pair cleanup pending; exact intent remains in private state")


def main(args):
    if len(args) != 5 or args[0] not in ("lifecycle", "recover") or args[1] != "--plan" or args[3] != "--state":
        print("sql-pair: use lifecycle|recover --plan <private absolute JSON> --state <private absolute JSON>", file=sys.stderr)
        return 2
    previous = {}
    try:
        plan = read_plan(args[2])
        if Path(args[2]).parent != Path(args[4]).parent or args[2] == args[4]:
            raise ValueError("Plan and state must be distinct private siblings")
        def stopped(number, frame):
            raise InterruptedError("SQL-pair interrupted; inspect private recovery state")
        for number in STOP:
            previous[number] = signal.signal(number, stopped)
        if args[0] == "recover":
            recover(plan, args[4])
        else:
            with owned_pair(plan, args[4]):
                pass
        print("sql-pair: owned cleanup complete")
        return 0
    except (ValueError, RuntimeError, TimeoutError, OSError, KeyError, TypeError):
        print("sql-pair: operation refused or incomplete; preserve plan %r and state %r for recovery"
              % (args[2], args[4]), file=sys.stderr)
        return 2
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
