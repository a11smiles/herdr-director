"""Lease one of the project's SQL pools for one task, exclusively, while a command runs. Run through sql-lease:
sql-lease run [--wait <seconds>] [--task <label>] <argument>...
sql-lease free

The pools are a fixed set, sqlPools.pools of the project's project.json (beside this script's folder), leased in
turn: a lease takes the first free pool of the first poolCount pools, never the reviewer's pool (reviewerPool, which
is reserved for the separate reviewer harness and never leased to a task). project.json's sqlPools may set each
key's default (poolCount, reviewerPool, leaseDir; "<uid>" in leaseDir is this user's numeric ID); with neither file
setting it, leaseDir is LEASE_DIR: the system temporary folder (tempfile.gettempdir(), TMPDIR when set) joined with
sql-lease-<uid>. The
machine's settings are SETTINGS_FILE in the Director's settings folder, outside the repository: the folder the
SETTINGS_FOLDER_VARIABLE environment variable names, else SETTINGS_FOLDER in the home folder; the folder must be an
absolute path. The file is optional and may override poolCount, reviewerPool and leaseDir. Both files are read again
at every call, and at every try while a lease waits, so a changed setting takes effect at once, with no restart. A
project.json with no sqlPools, or no sqlPools.pools, has no pools: run runs the command as given with no lease and
no added output (SIGINT, SIGTERM or SIGHUP still kill its whole group, as below), and free reports that no pools are
configured, exiting 0.

run leases a pool, then runs the arguments with sqlPools.variable set to the pool's name, in its own process group,
and releases the lease when the command exits, fails or is interrupted (SIGINT, SIGTERM or SIGHUP kill the
command's whole group first). The command inherits the open lease files, so the pool stays held while the command
runs even when this process is killed. With no pool free it prints one line on stderr and waits, trying again every
RETRY seconds, for up to the wait (default 0); when the wait runs out it refuses, naming each holder.

free prints "free: <n> of <count> pools" and exits 0 when at least one pool can be leased now; otherwise it exits 3
naming each holder. It takes no lease, so the Director's launch check reads the same leases a task takes.

The pool set is at most 5 task pools (MAX_TASK_POOLS): a poolCount over 5, or more than 5 pools left to lease (the first
poolCount pools, every pool with no poolCount, less reviewerPool) in the two files together, exits 2 naming the rule.
The live limit is that count of pools to lease: every pool held counts against it, whichever pool of
sqlPools.pools it is (one outside the first poolCount pools too, held in any of the three folders), so lowering
poolCount below the number held leases nothing more; a holder that is gone doesn't count. A lease counts and claims
under one exclusive lock (ADMISSION_FILE in ADMISSION_FOLDER, beside LOCK_FOLDER), so leases at once never pass the
limit; free counts the same way. A --wait is 1 to 10 digits (SECONDS); a record's process ID is 1 to MAX_PID.

A pool is held in three lease folders, so no leaseDir, in the settings or in any worktree's project.json, lets two
tasks in worktrees of one repository share a pool (two separate clones each have their own git folder, so they share
a pool's lock only while their leaseDir settings name one folder): the lease folder (leaseDir of the settings, else of project.json, else LEASE_DIR), the project's
own folder (leaseDir of project.json, else LEASE_DIR) and LOCK_FOLDER in the repository's common git folder, which
every worktree of the repository shares and no setting moves; folders that are the same one count once. A lease
takes its pool's flock in each, and writes the same record to each; a pool held in any is held. A stale record is
reclaimed and reported once per folder: a lease names the first one it finds, and a record left in another folder
is named by the lease that next finds it there. A checkout whose git folder can't be found is refused (exit 2).

The lease folder holds one file per pool, named for the pool, opened with O_NOFOLLOW in the folder's open
descriptor, mode 0600; a lease file that isn't an ordinary file, or that group or others can write (any bit of 0022;
read bits alone are accepted), is refused (exit 2) before its record is read or its flock taken. Each folder is made
(mode 0700) when missing, and refused when it is a link, isn't a folder, isn't this user's or is open to other users;
a refusal that comes from a folder another user owns or this user can't write names that folder, its owner (account name and uid, else
the uid) and its mode, and no other folder is ever used. A holder holds
an exclusive fcntl.flock on its pool's file and writes its record there: its process ID and task label, never the
command, its arguments or its environment, so no password or metadata path is ever written or printed. It empties
the record when it releases the pool. The kernel drops the flock when the holder ends by any means, SIGKILL
included; a pool taken with a record still in it was left by a holder that is gone, and is reclaimed with one line
on stderr naming that stale holder. The pool's metadata file is the holder's: it builds it in its own scratch folder,
mode 0600, and this script never reads, prints or logs it.

When sqlPools.server is set, run creates the pool's containers once it holds the lease and before the command
starts (#2303: the product owner ruled that a missing pool is created, not reported): for each of sqlPools.kinds, the
container sqlPools.containerPattern names is created from server.image when missing (labels server.poolLabel=<pool>
and server.kindLabel=<kind>, one port binding of a free local port to 1433/tcp on 127.0.0.1, server.memory, and
the database engine capped at server.sqlMemoryLimitMb), started when stopped, and left alone when running; then run waits up
to server.readySeconds for each to answer SQL, asking with the container's SQL client: server.sqlcmd when set, else sqlcmd on
its PATH, else the newest /opt/mssql-tools*/bin/sqlcmd. Each container created gets a fresh random SA password, passed to
docker only through its environment (`-e MSSQL_SA_PASSWORD`), never on a command line, and never written, printed
or logged by the lease; docker keeps it in the container's own settings, where the fixtures read it. A container of the pool's name that doesn't carry the pool's
labels and one local binding is refused and left as it is; nothing is ever removed, and no other pool's container
(the reviewer pool's included) is touched. Docker not running, a container that can't be created or started, or one
that never answers refuses the run (exit 2, one line) and releases the lease, running nothing.

Exit codes: run, the command's own (128 + N when signal N ends it or this process, 127 when it can't be started);
2, leasing nothing, with one line on stderr: bad arguments (USAGE), settings or a project.json that can't be used, a
lease folder or lease file that can't be used, or a pool whose servers can't be made ready; 3, leasing nothing,
every pool held (when the wait ran out), with one line naming each holder.
"""
import contextlib
import fcntl
import json
import os
import pwd
import re
import secrets
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

RETRY = 0.05  # seconds between tries while waiting
LEASE_DIR = os.path.join(tempfile.gettempdir(), "sql-lease-<uid>")
SETTINGS_FOLDER_VARIABLE = "DIRECTOR_SETTINGS_DIR"
SETTINGS_FOLDER = os.path.join("~", ".config", "director")
SETTINGS_FILE = "sql-lease.json"
SETTINGS_KEYS = ("poolCount", "reviewerPool", "leaseDir")
SECONDS = re.compile(r"[0-9]{1,10}")  # at most 10 digits: int() of a longer run fails on newer Pythons
MAX_TASK_POOLS = 5  # the most task pools that can be leased at once, besides the one reserved for the reviewer
MAX_PID = 2 ** 31 - 1  # the largest process ID a lease record may name
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
USAGE = "usage: sql-lease run [--wait <seconds>] [--task <label>] <argument>... | sql-lease free"
LEASE_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT = os.path.join(os.path.dirname(HERE), "project.json")
ROOT = os.path.dirname(os.path.dirname(HERE))  # the checkout: .process/scripts is two folders below it
LOCK_FOLDER = "sql-pool-locks"  # in the repository's common git folder, which every worktree of it shares
ADMISSION_FOLDER = "sql-pool-admission"  # beside LOCK_FOLDER: holds ADMISSION_FILE, the lock a lease takes to count and claim
ADMISSION_FILE = "lock"
ADMISSION_RETRY = 0.005  # seconds between tries for the admission lock
SERVER_KEYS = ("image", "memory", "sqlMemoryLimitMb", "readySeconds", "poolLabel", "kindLabel")
OPTIONAL_SERVER_KEYS = ("sqlcmd",)  # the SQL client's path or name inside the container; found when absent
PASSWORD_VARIABLE = "MSSQL_SA_PASSWORD"  # the image's SA password variable; only its name is ever an argument
SQL_PORT = "1433/tcp"
LOCAL = "127.0.0.1"
INSPECT = ('{"id":{{json .Id}},"labels":{{json .Config.Labels}},"ports":{{json .HostConfig.PortBindings}},'
           '"running":{{json .State.Running}},"memory":{{json .HostConfig.Memory}}}')
# The container's SQL client when server.sqlcmd names none: sqlcmd on its PATH, else the newest /opt/mssql-tools*/bin one.
SQLCMD_SEARCH = "$(command -v sqlcmd || ls -d /opt/mssql-tools*/bin/sqlcmd 2>/dev/null | tail -n 1)"
SQLCMD_NAME = re.compile(r"[A-Za-z0-9_./+-]+")


def ready_probe(server=None):
    """The shell command run inside a container to ask whether SQL answers: server.sqlcmd when set, else the client
    SQLCMD_SEARCH finds. The password is only ever the variable's name."""
    tool = (server or {}).get("sqlcmd") or SQLCMD_SEARCH
    return 'SQLCMDPASSWORD="$%s" %s -S localhost -U sa -C -b -Q "SELECT 1"' % (PASSWORD_VARIABLE, tool)


READY_PROBE = ready_probe()
DOCKER_TIMEOUT = 60  # seconds for a docker call
CREATE_TIMEOUT = 900  # seconds for docker run, which may pull the image first
READY_RETRY = 1  # seconds between SQL probes
MEMORY = re.compile(r"[1-9][0-9]{0,5}[kmg]")


class Failure(Exception):
    """Settings, project.json, the lease folder or a lease file can't be used; the message names it."""


def project_path():
    if os.path.basename(os.path.dirname(HERE)) == ".process" and not os.path.isfile(os.path.join(HERE, "..", "release-manifest.json")):
        return PROJECT
    sys.path.insert(0, HERE)
    try:
        from train_project import project_file
        return project_file(HERE)
    except ValueError as error:
        raise Failure(str(error)) from error
    finally:
        sys.path.pop(0)


class DockerUnavailable(Failure):
    """Docker can't be run, doesn't answer in time or isn't running."""


class ContainerFailed(Failure):
    """A pool container can't be created or started; `container` names it."""

    def __init__(self, message, container=None):
        super().__init__(message)
        self.container = container


class NotReady(Failure):
    """A pool container is up but didn't answer SQL within `seconds`; `container` names it."""

    def __init__(self, message, container=None, seconds=None):
        super().__init__(message)
        self.container, self.seconds = container, seconds


class NotPools(Failure):
    """A container with a pool container's name isn't the pool's; `container` names it."""

    def __init__(self, message, container=None):
        super().__init__(message)
        self.container = container


class Refused(Exception):
    """Every pool is held; the message names each holder."""


def read_json(path, what):
    """The JSON object in the file `path`; a Failure naming `what` when it can't be read, isn't an ordinary file (a
    FIFO, a device or a folder is never read) or isn't one. The descriptor is closed on every path."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as error:
        raise Failure("%s %s can't be read: %s" % (what, path, error.strerror))
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise Failure("%s %s is not an ordinary file" % (what, path))
    with os.fdopen(descriptor, encoding="utf-8") as f:
        try:
            found = json.load(f)
        except OSError as error:
            raise Failure("%s %s can't be read: %s" % (what, path, error.strerror))
        except (ValueError, RecursionError):  # a number of 4301 digits or more, or nesting too deep, isn't JSON here
            raise Failure("%s %s is not JSON" % (what, path))
    if not isinstance(found, dict):
        raise Failure("%s %s is not a JSON object" % (what, path))
    return found


def whole(value, least):
    """Whether `value` is a whole number (never a bool) of at least `least`."""
    return type(value) is int and value >= least


def load_pools(path=None):
    """(sqlPools of project.json `path`, default PROJECT, or {} when it has no pools); a Failure when project.json
    can't be read or sqlPools breaks the rules."""
    path = path or project_path()
    pools = read_json(path, "project.json").get("sqlPools", {})
    if not isinstance(pools, dict):
        raise Failure("project.json %s: sqlPools must be an object" % path)
    if "pools" not in pools:
        return {}
    try:
        pattern = re.compile(pools.get("namePattern", ""))
    except (re.error, TypeError, OverflowError, RecursionError):
        raise Failure("project.json %s: sqlPools.namePattern must be a regular expression" % path)
    names = pools["pools"]
    if not isinstance(names, list) or not names or len(set(map(repr, names))) != len(names) or not all(
            isinstance(name, str) and pattern.fullmatch(name) and "/" not in name and "\0" not in name
            and name not in (".", "..") for name in names):
        raise Failure("project.json %s: sqlPools.pools must be a list of distinct names matching "
                      "sqlPools.namePattern" % path)
    variable = pools.get("variable")
    if not (isinstance(variable, str) and variable and "=" not in variable and "\0" not in variable):
        raise Failure("project.json %s: sqlPools.variable must be an environment variable name" % path)
    reason = check_tuning(pools, pools) or check_server(pools)
    if reason:
        raise Failure("project.json %s: sqlPools.%s" % (path, reason))
    return pools


def check_server(pools):
    """The reason sqlPools.server (optional) of `pools` breaks the rules, else None."""
    if "server" not in pools:
        return None
    server, kinds = pools["server"], pools.get("kinds")
    if not (isinstance(server, dict) and set(SERVER_KEYS) <= set(server) <= set(SERVER_KEYS + OPTIONAL_SERVER_KEYS)):
        return "server must be an object with the keys %s (and optionally %s)" % (
            ", ".join(SERVER_KEYS), ", ".join(OPTIONAL_SERVER_KEYS))
    if "sqlcmd" in server and not (isinstance(server["sqlcmd"], str) and SQLCMD_NAME.fullmatch(server["sqlcmd"])
                                   and not server["sqlcmd"].startswith("-")):
        return "server.sqlcmd must be a path or command name without spaces or shell characters"
    if not (isinstance(pools.get("containerPattern"), str) and "<pool>" in pools["containerPattern"]
            and isinstance(kinds, list) and kinds and all(isinstance(k, str) and LABEL.fullmatch(k) for k in kinds)):
        return "server needs containerPattern (with <pool>) and kinds (a list of names)"
    texts = (server["image"], server["poolLabel"], server["kindLabel"])
    if not (all(isinstance(t, str) and t and not t.startswith("-") and t.isprintable() and " " not in t for t in texts)
            and isinstance(server["memory"], str) and MEMORY.fullmatch(server["memory"])
            and whole(server["sqlMemoryLimitMb"], 1) and whole(server["readySeconds"], 1)):
        return ("server: image, poolLabel and kindLabel must be names, memory a docker size such as 8g, and "
                "sqlMemoryLimitMb and readySeconds whole numbers of at least 1")
    return None


def docker(args, environ, timeout=DOCKER_TIMEOUT, password=None):
    """The completed `docker args` call, its output captured and never printed; a Failure when docker can't be run or
    doesn't finish within `timeout` seconds (a DockerUnavailable). Its environment is `environ` without the caller's
    MSSQL_SA_PASSWORD, plus `password` as that variable when one is given: the one place the password variable
    reaches docker, so no call but the one that creates a container carries it."""
    environ = {key: value for key, value in environ.items() if key != PASSWORD_VARIABLE}
    if password is not None:
        environ[PASSWORD_VARIABLE] = password
    try:
        return subprocess.run(["docker"] + args, env=environ, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, check=False)
    except OSError as error:
        raise DockerUnavailable("docker can't be run: %s" % error.strerror)
    except subprocess.TimeoutExpired:
        raise DockerUnavailable("docker %s did not finish within %d s" % (args[0], timeout))


def require_docker(environ, message):
    """Returns when docker answers `docker version`; otherwise a DockerUnavailable saying `message` (the one check that
    tells a daemon that is down from a container that is slow or missing)."""
    if docker(["version", "--format", "{{.Server.Version}}"], environ).returncode:
        raise DockerUnavailable(message)


def inspected(name, environ):
    """What docker shows of the container `name` ({labels, ports, running, memory}), or None when it doesn't exist; a
    DockerUnavailable when the inspect fails and docker doesn't answer (a daemon that is down is not a missing
    container)."""
    found = docker(["inspect", "--type", "container", "--format", INSPECT, name], environ)
    if found.returncode:
        require_docker(environ, "docker stopped answering while %s was looked for" % name)
        return None
    try:
        live = json.loads(found.stdout)
        return live if isinstance(live, dict) else {}
    except ValueError:
        return {}


def is_pools(live, server, pool, kind):
    """Whether the container docker shows as `live` is pool `pool`'s `kind` server: its two labels, one binding of
    SQL_PORT on LOCAL to a port number, a positive memory limit, and the container's ID (what a removal names)."""
    labels, ports = live.get("labels") or {}, live.get("ports") or {}
    bindings = ports.get(SQL_PORT) if isinstance(ports, dict) and list(ports) == [SQL_PORT] else None
    return (isinstance(live.get("id"), str) and live["id"] != ""
            and isinstance(labels, dict) and labels.get(server["poolLabel"]) == pool
            and labels.get(server["kindLabel"]) == kind and isinstance(bindings, list) and len(bindings) == 1
            and isinstance(bindings[0], dict) and bindings[0].get("HostIp") == LOCAL
            and re.fullmatch(r"[1-9][0-9]{0,4}", str(bindings[0].get("HostPort", "")))
            and type(live.get("memory")) is int and live["memory"] > 0)


def free_port():
    """A local TCP port no process listens on now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((LOCAL, 0))
        return probe.getsockname()[1]


def container_name(pools, pool, kind):
    """The name of pool `pool`'s `kind` container by sqlPools.containerPattern of `pools`."""
    return pools["containerPattern"].replace("<pool>", pool).replace("<kind>", kind)


def note(changed, name):
    """Adds `name` to the list `changed` (None keeps no record): called before docker is asked to make or start the
    container, so one that docker makes and then fails, or is cut off while making, is still on the list."""
    if changed is not None:
        changed.append(name)


def create(name, server, pool, kind, environ, changed=None):
    """Creates and starts the container `name`, pool `pool`'s `kind` server, with a fresh SA password that reaches
    docker only through its environment. `name` joins `changed` before docker runs."""
    note(changed, name)
    password = "Aa1!" + secrets.token_urlsafe(24)  # the engine's rule: upper, lower, digit and symbol
    made = docker(["run", "-d", "--name", name, "--memory", server["memory"],
                   "--label", "%s=%s" % (server["poolLabel"], pool), "--label", "%s=%s" % (server["kindLabel"], kind),
                   "-p", "%s:%d:%s" % (LOCAL, free_port(), SQL_PORT), "-e", "ACCEPT_EULA=Y", "-e", "MSSQL_PID=Developer",
                   "-e", "MSSQL_MEMORY_LIMIT_MB=%d" % server["sqlMemoryLimitMb"], "-e", PASSWORD_VARIABLE,
                   server["image"]], environ, CREATE_TIMEOUT, password)
    if made.returncode:
        require_docker(environ, "docker stopped answering while %s was being created" % name)
        raise ContainerFailed("docker could not create %s (exit %d)" % (name, made.returncode), name)


def start_container(name, server, pool, kind, environ, changed=None, recreate=False):
    """Starts the stopped container `name`; `name` joins `changed` before docker is asked. When docker can't start it:
    a ContainerFailed, or with `recreate` the container is removed and created again once. Returns whether it was
    created again."""
    note(changed, name)
    if not docker(["start", name], environ).returncode:
        return False
    require_docker(environ, "docker stopped answering while %s was being started" % name)
    if not recreate:
        raise ContainerFailed("docker could not start %s" % name, name)
    replace(name, server, pool, kind, environ, changed)
    return True


def replace(name, server, pool, kind, environ, changed=None):
    """Removes the container `name` and creates it again. It looks at the container first and removes it by the ID that
    look returned, never by name: one that isn't pool `pool`'s `kind` server (a foreign container that took the name
    meanwhile) is a NotPools and is left alone. A DockerUnavailable, with no create, when the removal fails and docker
    doesn't answer."""
    live = inspected(name, environ)
    if live is not None:
        if not is_pools(live, server, pool, kind):
            raise NotPools("%s exists but isn't pool %s's %s server (its labels or port binding differ); it is left "
                           "as it is" % (name, pool, kind), name)
        if docker(["rm", "-f", live["id"]], environ).returncode:
            require_docker(environ, "docker stopped answering while %s was being removed" % name)
    create(name, server, pool, kind, environ, changed)


def wait_ready(name, seconds, environ, clock=time, answered=None, probe=READY_PROBE):
    """Returns once the container `name` answers SQL, adding it to the list `answered`; a NotReady naming it after
    `seconds` seconds, or a DockerUnavailable as soon as an unsuccessful probe, raised or nonzero, is followed by a
    docker that doesn't answer `docker version`."""
    end = clock.monotonic() + seconds
    while True:
        try:
            if not docker(["exec", name, "bash", "-c", probe], environ).returncode:
                if answered is not None:
                    answered.append(name)
                return
        except DockerUnavailable:
            pass  # a probe that doesn't finish counts as not ready, like one that exits nonzero
        # Docker that doesn't answer is not a slow container: the DockerUnavailable of this check ends the wait. While
        # it answers, the deadline below ends it.
        require_docker(environ, "docker stopped answering while %s was awaited" % name)
        if clock.monotonic() >= end:
            raise NotReady("%s did not answer SQL within %d s" % (name, seconds), name, seconds)
        clock.sleep(READY_RETRY)


def remove_unanswered(pools, pool, environ, owed):
    """Removes each container named in `owed` that is pool `pool`'s server (is_pools), by the ID its inspect returned,
    never by name: a container with the name that isn't the pool's is never touched. Returns the names it left: one
    whose removal failed and is still there, one that isn't the pool's, and every one it could not check or remove
    because docker doesn't answer (the rest of the cleanup goes on only while docker answers)."""
    left = []
    server = pools.get("server")
    if not server:
        return left
    for kind in pools["kinds"]:
        name = container_name(pools, pool, kind)
        if name not in owed:
            continue
        try:
            live = inspected(name, environ)
            if live is None:
                continue
            if not is_pools(live, server, pool, kind):
                left.append(name)
                continue
            if docker(["rm", "-f", live["id"]], environ).returncode:
                require_docker(environ, "docker stopped answering while %s was being removed" % name)
                if inspected(name, environ) is not None:
                    left.append(name)
        except Failure:
            left.append(name)
    return left


def ensure_pool(pools, pool, environ, changed=None, answered=None, recreate=False):
    """Makes pool `pool`'s servers ready when sqlPools `pools` names a server: creates each missing one, starts each
    stopped one, then waits for each to answer SQL. A Failure names the one that can't be made ready: DockerUnavailable,
    ContainerFailed (can't create or start), NotPools (the name is another container's) or NotReady.
    `changed` and `answered` are lists that collect the names of the containers this call asked docker to make or
    start (before it asks) and of those that answered SQL. With `recreate`, a stopped one docker can't start is
    removed and created again once, and so is one this call didn't create that doesn't answer in time (a server a
    killed run left): only one this call created, or created again, ends in NotReady."""
    server = pools.get("server")
    if not server:
        return
    require_docker(environ, "docker is not running, so pool %s's servers can't be made ready" % pool)
    names, made = [], []
    for kind in pools["kinds"]:
        name = container_name(pools, pool, kind)
        live = inspected(name, environ)
        if live is None:
            create(name, server, pool, kind, environ, changed)
            made.append(name)
        elif not is_pools(live, server, pool, kind):
            raise NotPools("%s exists but isn't pool %s's %s server (its labels or port binding differ); it is left "
                           "as it is" % (name, pool, kind), name)
        elif not live.get("running") and start_container(name, server, pool, kind, environ, changed, recreate):
            made.append(name)
        names.append((name, kind))
    for name, kind in names:
        try:
            wait_ready(name, server["readySeconds"], environ, answered=answered, probe=ready_probe(server))
        except NotReady:
            if not recreate or name in made:
                raise
            replace(name, server, pool, kind, environ, changed)
            wait_ready(name, server["readySeconds"], environ, answered=answered, probe=ready_probe(server))


def check_tuning(found, pools):
    """The reason leaseDir, poolCount or reviewerPool in `found` break the rules for sqlPools `pools` ({} when there
    are no pools), else None."""
    lease_dir = found.get("leaseDir", LEASE_DIR)
    if not (isinstance(lease_dir, str) and os.path.isabs(lease_dir) and "\0" not in lease_dir):
        return "leaseDir must be an absolute path"
    if not pools:
        return None
    names, pattern = pools["pools"], re.compile(pools.get("namePattern", ""))
    if "poolCount" in found and not (whole(found["poolCount"], 0) and found["poolCount"] <= min(len(names), MAX_TASK_POOLS)):
        return "poolCount must be a whole number from 0 to the number of pools (%d), and at most %d" % (
            len(names), MAX_TASK_POOLS)
    if "reviewerPool" in found and not (isinstance(found["reviewerPool"], str)
                                        and pattern.fullmatch(found["reviewerPool"])):
        return "reviewerPool must be a pool name matching sqlPools.namePattern"
    return None


def settings_path(environ):
    """The machine settings file: SETTINGS_FILE in the folder SETTINGS_FOLDER_VARIABLE names in `environ`, else in
    SETTINGS_FOLDER in the home folder; a Failure when that folder isn't an absolute path."""
    folder = environ.get(SETTINGS_FOLDER_VARIABLE) or os.path.expanduser(SETTINGS_FOLDER)
    if not os.path.isabs(folder):
        raise Failure("settings folder %s must be an absolute path" % folder)
    return os.path.join(folder, SETTINGS_FILE)


def load_settings(environ, pools):
    """The machine settings (see settings_path), {} when there is no file; a Failure when they can't be read or
    break the rules for sqlPools `pools`."""
    path = settings_path(environ)
    try:
        os.lstat(path)
    except FileNotFoundError:
        return {}
    except OSError:
        pass  # a folder that is a file, or a broken link, isn't missing: reading it fails below, naming it
    found = read_json(path, "settings")
    unknown = sorted(set(found) - set(SETTINGS_KEYS))
    if unknown:
        raise Failure("settings %s: unknown keys %s" % (path, ", ".join(unknown)))
    reason = check_tuning(found, pools)
    if reason:
        raise Failure("settings %s: %s" % (path, reason))
    return found


def load(environ):
    """(sqlPools of project.json, the machine settings), each read now; a Failure when either can't be used, or when
    both together leave more than MAX_TASK_POOLS pools to lease."""
    pools = load_pools()
    settings = load_settings(environ, pools)
    if pools:
        count = len(leasable(pools, settings))
        if count > MAX_TASK_POOLS:
            raise Failure("more than %d task pools can be leased (%d): lower poolCount or list fewer pools"
                          % (MAX_TASK_POOLS, count))
    return pools, settings


def leasable(pools, settings):
    """The pools a task may lease, in turn: the first poolCount (the settings', else project.json's, else all) of
    sqlPools.pools, leaving out reviewerPool (the settings', else project.json's)."""
    count = settings.get("poolCount", pools.get("poolCount", len(pools["pools"])))
    reviewer = settings.get("reviewerPool", pools.get("reviewerPool"))
    return [name for name in pools["pools"][:count] if name != reviewer]


def current(environ):
    """(the pools a task may lease now (see leasable), every pool of sqlPools.pools), from project.json and the
    settings read again; ([], []) when the project has no pools now."""
    pools, settings = load(environ)
    return (leasable(pools, settings), pools["pools"]) if pools else ([], [])


def lease_dir(pools, settings):
    """The lease folder: leaseDir of the settings, else of project.json, else LEASE_DIR, with "<uid>" replaced by
    this user's numeric ID."""
    return settings.get("leaseDir", pools.get("leaseDir", LEASE_DIR)).replace("<uid>", str(os.getuid()))


def project_lease_dir(pools):
    """The project's own lease folder, which no machine setting moves: leaseDir of project.json, else LEASE_DIR, with
    "<uid>" replaced by this user's numeric ID. Every lease also holds its pool's file here, so a pool stays held
    when the settings' leaseDir changes."""
    return pools.get("leaseDir", LEASE_DIR).replace("<uid>", str(os.getuid()))


def common_git_dir(environ, root=None):
    """The common git folder of the checkout `root` (default ROOT), shared by every worktree of the repository
    (`git rev-parse --git-common-dir`, as an absolute path, run with no GIT_ variable of `environ`'s so none redirects
    it); a Failure when git can't find it."""
    root = root or os.path.dirname(os.path.dirname(project_path()))
    clean = {key: value for key, value in environ.items() if not key.startswith("GIT_")}
    failure = Failure("the git folder of the checkout %s can't be found" % root)
    try:
        found = subprocess.run(["git", "-C", root, "rev-parse", "--git-common-dir"], env=clean, timeout=30,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    except (OSError, subprocess.SubprocessError):
        raise failure
    folder = found.stdout.rstrip("\n")
    if found.returncode or not folder or "\0" in folder:
        raise failure
    return os.path.realpath(os.path.join(root, folder))


def lease_paths(pools, settings, environ):
    """([the lease folders, in lock order: the settings' lease folder, the project's own
    (see project_lease_dir) and LOCK_FOLDER in the common git folder], the admission folder, ADMISSION_FOLDER in the
    common git folder); a Failure when git can't find the common git folder."""
    common = common_git_dir(environ)
    return ([lease_dir(pools, settings), project_lease_dir(pools), os.path.join(common, LOCK_FOLDER)],
            os.path.join(common, ADMISSION_FOLDER))


def open_folders(paths):
    """[(open descriptor, path)] of the lease folders `paths` (see open_folder), a folder that is the same as an
    earlier one left out; a Failure, with every descriptor closed, when one can't be used."""
    folders = []
    # Validate and retain the project directory before creating a machine settings directory.
    # Iterate in the original lock order even if the settings and project paths alias each other.
    project_path = paths[1] if len(paths) > 1 else None
    if project_path and not os.path.lexists(project_path):
        machine = os.path.realpath(paths[0])
        if os.path.commonpath([machine, os.path.realpath(project_path)]) == machine:
            # Create this ancestor via open_folder(mode 0700), never via makedirs.
            project_path = None
    project_folder = open_folder(project_path) if project_path is not None else None
    try:
        for path in paths:
            if path == project_path and project_folder is not None:
                folder, project_folder = project_folder, None
            else:
                folder = open_folder(path)
            found = os.fstat(folder)
            if any(os.path.samestat(found, os.fstat(other)) for other, _ in folders):
                os.close(folder)
            else:
                folders.append((folder, path))
    except BaseException:
        close_folders(folders)
        raise
    finally:
        if project_folder is not None:
            os.close(project_folder)
    return folders


def close_folders(folders):
    """Closes the descriptors of `folders`, the pairs open_folders returns."""
    for folder, _ in folders:
        os.close(folder)


def owner(found):
    """The owner of `found`, a status, as "<account name> (uid <n>)", or "uid <n>" when no account has that uid."""
    try:
        return "%s (uid %d)" % (pwd.getpwuid(found.st_uid).pw_name, found.st_uid)
    except KeyError:
        return "uid %d" % found.st_uid


def nearest(path):
    """(path, status) of `path` if it exists, else of the closest of its parents that does; a parent this user can't
    search hides what is below it, so the walk goes up past it to the folder whose status can be read. The status
    follows links, so a link is described by the folder it reaches, the one that blocks this user; the lease folder
    itself is opened with O_NOFOLLOW elsewhere. None when none can be read."""
    while True:
        try:
            return path, os.stat(path)
        except (FileNotFoundError, PermissionError):
            above = os.path.dirname(path)
            if above == path:
                return None
            path = above
        except OSError:
            return None


def belongs(path):
    """(the closest folder that exists on the way to `path`, "<owner> (mode <mode>)" of it): `path` itself when it
    exists; None when that can't be read."""
    near = nearest(path)
    if near is None:
        return None
    return near[0], "%s (mode %04o)" % (owner(near[1]), stat.S_IMODE(near[1].st_mode))


def open_folder(path):
    """An open descriptor of the lease folder `path`, made (mode 0700) when missing, its parents too; a Failure when
    it can't be made or opened, is a link, isn't a folder, isn't this user's or is open to other users. A refusal that
    comes from a folder this user can't use names that folder and its owner."""
    parent = os.path.dirname(path)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as error:
        whose = belongs(parent)
        if whose is None or whose[0] == parent:  # nothing to name, or the parent exists and is itself the trouble
            raise Failure("%s can't be made: %s" % (parent, error.strerror))
        raise Failure("%s can't be made in %s, which belongs to %s: %s" % (parent, whose[0], whose[1], error.strerror))
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass  # an earlier call made it; its owner and mode are checked below
    except OSError as error:
        whose = belongs(parent)
        raise Failure("%s can't be made in %s%s: %s" % (path, parent, ", which belongs to " + whose[1] if whose else "",
                                                       error.strerror))
    try:
        folder = os.open(path, FOLDER_FLAGS)
    except OSError as error:
        whose = belongs(path)
        raise Failure("%s can't be opened as a folder: %s%s" % (path, error.strerror,
                                                                "; %s belongs to %s" % whose if whose else ""))
    found = os.fstat(folder)
    reason = None
    if found.st_uid != os.getuid():
        reason = "isn't this user's; it belongs to %s" % owner(found)
    elif found.st_mode & 0o077:
        reason = "is open to other users (mode %04o)" % stat.S_IMODE(found.st_mode)
    if reason:
        os.close(folder)
        raise Failure("%s %s" % (path, reason))
    return folder


def describe(pool, text):
    """One holder for the waiting and refusal lines: "<pool> pid <pid> task <label>"; a record that isn't one of
    this script's is never echoed."""
    try:
        record = json.loads(text)
        pid, task = record["pid"], record["task"]
        if type(pid) is not int or not 1 <= pid <= MAX_PID or not (
                task is None or isinstance(task, str) and LABEL.fullmatch(task)):
            raise TypeError
    except (ValueError, KeyError, TypeError, RecursionError):
        return "%s an unreadable holder record" % pool
    return "%s pid %d task %s" % (pool, pid, task or "unnamed")


def try_pool(folder, pool, path, create=True):
    """(pool `pool`'s open lease file, now held, its stale holder or None) when this process gets its flock, else
    (None, its holder); with `create` false a file that doesn't exist is not made: (None, None)."""
    try:
        descriptor = os.open(pool, LEASE_FLAGS if create else LEASE_FLAGS & ~os.O_CREAT, 0o600, dir_fd=folder)
    except OSError as error:
        if not create and isinstance(error, FileNotFoundError):
            return None, None
        raise Failure("%s can't be opened: %s" % (os.path.join(path, pool), error.strerror))
    try:
        found = os.fstat(descriptor).st_mode
        if not stat.S_ISREG(found):
            raise Failure("%s is not an ordinary file" % os.path.join(path, pool))
        if found & 0o022:
            raise Failure("%s is open to other users' writes (mode %04o)" % (os.path.join(path, pool),
                                                                             stat.S_IMODE(found)))
        f = os.fdopen(descriptor, "r+", errors="replace")  # a foreign record that isn't UTF-8 is unreadable
    except BaseException:
        os.close(descriptor)
        raise
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        with f:
            return None, describe(pool, f.read())
    except BaseException:
        f.close()
        raise
    try:
        left = f.read()
    except BaseException:
        f.close()
        raise
    return f, (describe(pool, left) if left else None)


def try_lease(folders, pool):
    """([pool `pool`'s open lease file in each of `folders`, all now held], its stale holder or None) when this
    process gets the flock of every one, else (None, its holder); a file it got is let go, its record left as it
    was, when another is held."""
    held, stale = [], None
    try:
        for folder, path in folders:
            f, holder = try_pool(folder, pool, path)
            if not f:
                release_all(held, False)
                return None, holder
            held.append(f)
            stale = stale or holder
    except BaseException:
        release_all(held, False)
        raise
    return held, stale


def held_by(folders, pool):
    """The holder of pool `pool` ("<pool> pid <pid> task <label>") when it is held in any of `folders`, else None;
    it makes no file and leaves every record as it was."""
    for folder, path in folders:
        f, holder = try_pool(folder, pool, path, create=False)
        if f:
            f.close()  # free here: closing drops the flock and leaves the record
        elif holder:
            return holder
    return None


def holders_of(folders, every):
    """The holder of each pool of `every` that is held now, whichever pool it is, in order."""
    return [holder for holder in (held_by(folders, pool) for pool in every) if holder]


def attempt(folders, names, every):
    """(the pool, its held lease files, its stale holder or None, []) for the first free pool of `names` while fewer
    pools of `every` are held than there are `names` (the live limit), else (None, None, None, each holder). The
    caller holds the admission lock, so no other lease counts or claims between the count and the claim."""
    holders = holders_of(folders, every)
    if len(holders) >= len(names):
        return None, None, None, holders
    for pool in names:
        held, holder = try_lease(folders, pool)
        if held:
            return pool, held, holder, []
        if holder not in holders:
            holders.append(holder)
    return None, None, None, holders


def open_admission(path):
    """The open admission lock file in the admission folder `path` (made like a lease folder, mode 0700; the file
    0600, never a link); a Failure when it can't be used."""
    folder = open_folder(path)
    try:
        try:
            descriptor = os.open(ADMISSION_FILE, LEASE_FLAGS, 0o600, dir_fd=folder)
        except OSError as error:
            raise Failure("%s can't be opened: %s" % (os.path.join(path, ADMISSION_FILE), error.strerror))
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise Failure("%s is not an ordinary file" % os.path.join(path, ADMISSION_FILE))
            return os.fdopen(descriptor, "r+")
        except BaseException:
            os.close(descriptor)
            raise
    finally:
        os.close(folder)


@contextlib.contextmanager
def admitting(admission, clock=time):
    """Holds the exclusive flock of the open admission file `admission` for the block; it waits for it with short
    sleeps, so a signal ends the wait."""
    while True:
        try:
            fcntl.flock(admission, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            clock.sleep(ADMISSION_RETRY)
    try:
        yield
    finally:
        fcntl.flock(admission, fcntl.LOCK_UN)


def refusal(names, holders):
    """Why no pool of `names` can be leased: "all <n> pools are held", then each of `holders`."""
    return "all %d pools are held%s" % (len(names), (": " + "; ".join(holders)) if holders else "")


def acquire(folders, admission, plan, wait, announce, pick, clock=time):
    """(the pool, its held lease files, its stale holder or None), trying the pools of `plan` (the pools to lease,
    every pool) first and then, at each later try, the plan pick() returns then; each try counts and claims under the
    admission lock `admission`; calls announce(line) once when it starts to wait, and raises Refused once `wait`
    seconds have passed."""
    start = clock.monotonic()
    announced = False
    while True:
        names, every = plan
        with admitting(admission, clock=clock):
            pool, held, stale, holders = attempt(folders, names, every)
        if held:
            return pool, held, stale
        why = refusal(names, holders)
        if clock.monotonic() - start >= wait:
            raise Refused("sql-lease: refused after waiting %d s: %s" % (wait, why))
        if not announced:
            announce("sql-lease: waiting up to %d s: %s" % (wait, why))
            announced = True
        clock.sleep(RETRY)
        plan = pick()


def record(held, task):
    """Writes this holder's record, its process ID and task label, to each held lease file of `held`."""
    for f in held:
        f.seek(0)
        f.truncate(0)
        f.write(json.dumps({"pid": os.getpid(), "task": task}))
        f.flush()


def release_all(held, empty):
    """Closes each held lease file of `held`, which drops its flock, first emptying its record when `empty`."""
    for f in held:
        try:
            if empty:
                f.seek(0)
                f.truncate(0)
        finally:
            f.close()


def run(command, environ, keep=()):
    """The exit status of `command`, run in its own process group with `environ` and the open descriptors `keep`;
    defer stop handlers while registering the child and while cleaning it up, without blocking signals in the
    child. An interrupt kills the whole group and reaps the command before the lease can be released."""
    previous = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    pending = []
    waiting = False

    def stop(number, frame):
        nonlocal waiting
        pending.append(number)
        if waiting:
            waiting = False  # defer further stops before raising, including the transition into cleanup
            terminated(pending[0], frame)

    process = None
    try:
        for number in previous:
            signal.signal(number, stop)
        process = subprocess.Popen(command, env=environ, preexec_fn=os.setpgrp, pass_fds=keep)
        waiting = True
        if pending:
            waiting = False
            terminated(pending[0], None)
        code = process.wait()
    except BaseException:
        waiting = False
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass  # the group has already exited
            process.wait()
        raise
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return 128 - code if code < 0 else code


def terminated(number, frame):
    raise SystemExit(128 + number)


def say(line):
    print(line, file=sys.stderr, flush=True)


def parse_run(args):
    """(wait, task, command) of run's arguments `args`; None when they break USAGE."""
    wait, task = 0, None
    while args[:1] in (["--wait"], ["--task"]):
        if len(args) < 2:
            return None
        if args[0] == "--wait" and SECONDS.fullmatch(args[1]):
            wait = int(args[1])
        elif args[0] == "--task" and LABEL.fullmatch(args[1]):
            task = args[1]
        else:
            return None
        args = args[2:]
    if not args or args[0].startswith("-"):
        return None
    return wait, task, args


def run_leased(plan, paths, admission_path, wait, task, command, environ, pools):
    """run's exit code: leases a pool of `plan` (the pools to lease, every pool; while it waits, of current(environ)
    at each try) in the lease folders `paths`, under the admission lock in `admission_path`, makes its servers ready
    (ensure_pool, by sqlPools `pools`), runs `command` with sqlPools.variable set to it, then releases it."""
    names = plan[0]
    if not names:
        say("sql-lease: refused after waiting 0 s: %s" % refusal(names, []))
        return 3
    try:
        folders = open_folders(paths)
        try:
            with open_admission(admission_path) as admission:
                pool, held, stale = acquire(folders, admission, plan, wait, say, lambda: current(environ))
        finally:
            close_folders(folders)
    except Failure as error:
        say("sql-lease: %s" % error)
        return 2
    except Refused as error:
        say(str(error))
        return 3
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    try:
        record(held, task)
        if stale:
            say("sql-lease: reclaimed %s from a stale holder that is gone" % stale)
        try:
            ensure_pool(pools, pool, environ)
        except Failure as error:
            say("sql-lease: %s" % error)
            return 2
        try:
            return run(command, dict(environ, **{pools["variable"]: pool}), tuple(f.fileno() for f in held))
        except OSError as error:
            say("sql-lease: %s can't be run: %s" % (command[0], error.strerror))
            return 127
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    finally:
        release_all(held, True)


def free(plan, paths):
    """free's exit code: 0 printing the free count when a pool of `plan` (the pools to lease, every pool) in the lease
    folders `paths` can be leased now, else 3 naming each holder. The count is the free pools to lease, at most the
    live limit less the pools held anywhere. Each lease file it gets is let go at once, its record left as it was."""
    names, every = plan
    if not names:
        say("sql-lease: no pool is free: %s" % refusal(names, []))
        return 3
    try:
        folders = open_folders(paths)
        try:
            holders, count = holders_of(folders, every), 0
            for pool in names:
                held, holder = try_lease(folders, pool)
                if held:
                    release_all(held, False)
                    count += 1
        finally:
            close_folders(folders)
    except Failure as error:
        say("sql-lease: %s" % error)
        return 2
    count = min(count, len(names) - len(holders))
    if count <= 0:
        say("sql-lease: no pool is free: %s" % refusal(names, holders))
        return 3
    print("free: %d of %d pools" % (count, len(names)))
    return 0


def main(args, environ=None):
    environ = os.environ if environ is None else environ
    action, args = (args[0], args[1:]) if args else (None, [])
    parsed = parse_run(args) if action == "run" else None
    if not (parsed or action == "free" and not args):
        say(USAGE)
        return 2
    try:
        pools, settings = load(environ)
    except Failure as error:
        say("sql-lease: %s" % error)
        return 2
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, terminated)
    if not pools:
        if action == "free":
            print("free: no SQL pools configured")
            return 0
        try:
            return run(parsed[2], environ)
        except OSError as error:
            say("sql-lease: %s can't be run: %s" % (parsed[2][0], error.strerror))
            return 127
        except KeyboardInterrupt:
            return 128 + signal.SIGINT
    plan = (leasable(pools, settings), pools["pools"])
    try:
        paths, admission_path = lease_paths(pools, settings, environ) if plan[0] else ([], None)
    except Failure as error:
        say("sql-lease: %s" % error)
        return 2
    if action == "free":
        return free(plan, paths)
    wait, task, command = parsed
    return run_leased(plan, paths, admission_path, wait, task, command, environ, pools)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
