"""The fake docker, server settings and container states the shared kit's sql-lease cases use, kept here for the
test-environment cases that run its pool deploy against them."""

# A fake docker for the pool server tests (#2303). Its containers live in the JSON file STATE names: each name maps to
# {"labels", "ports", "running", "memory"} as `docker inspect` shows them. Every call appends one JSON line to the file
# CALLS names: its arguments, whether MSSQL_SA_PASSWORD was in its environment, and whether that value appeared in
# its arguments. A created container's password is appended to the file SEEN names, so a test can check it never
# reached the output or a lease file. DOWN set: `docker version` fails. NEVER_READY set: the SQL probe always fails
# (`1`: for every container; otherwise for the comma-separated container names it holds). KILL_ON_RM=<signal name>
# set: the first `docker rm` sends that signal to its caller and then takes half a second. DIES_AT=<verb>:<n> set:
# the nth call of that verb, and every call after it, exits 1 (a CLI whose daemon went down). A container whose state
# holds "stale": true never answers the probe until `docker run` makes it again (a server a killed run left).
# RUN_FAILS=1: `docker run` fails and makes nothing; RUN_FAILS=leaves: it makes the container, then fails. START_FAILS
# set: `docker start` fails. `docker rm` (by name or by ID) forgets the container; with RM_FAILS set it fails and
# forgets nothing; with SWAP_ON_RM set the first one finds a foreign container in the name's place (the pool's is kept
# under "<name>#old", so only the ID reaches it); SWAP_ON_EXEC set: the first probe finds a foreign stale container in
# the name's place. A `docker run` for a name that is taken exits 125. KILL_ON_INSPECT=<n>:<signal>:<seconds> set: the
# nth inspect signals its caller and hangs that long (INSPECT_FAILS_AFTER_KILL set: then exits 1). Each container
# shows an "id" (its own, or "id-<name>").
FAKE_DOCKER = r'''import json, os, sys
args = sys.argv[1:]
secret = os.environ.get("MSSQL_SA_PASSWORD")
with open(os.environ["FAKE_DOCKER_CALLS"], "a") as f:
    f.write(json.dumps({"args": args, "password": secret is not None,
                        "leaked": bool(secret) and any(secret in a for a in args)}) + "\n")
state_path = os.environ["FAKE_DOCKER_STATE"]
import fcntl
lock = open(state_path + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)  # two runs at once (#2311) share one state file, one call at a time
dies = os.environ.get("FAKE_DOCKER_DIES_AT")  # "<verb>:<n>": the daemon goes down at the nth call of that verb
if dies:
    if os.path.exists(state_path + ".dead"):
        sys.exit(1)  # the CLI runs, the daemon doesn't answer: every call, `version` too, exits nonzero
    verb, _, nth = dies.partition(":")
    seen_path = state_path + ".counts"
    counts = json.load(open(seen_path)) if os.path.exists(seen_path) else {}
    counts[args[0]] = counts.get(args[0], 0) + 1
    json.dump(counts, open(seen_path, "w"))
    if args[0] == verb and counts[verb] == int(nth or 1):
        open(state_path + ".dead", "w").close()
        sys.exit(1)
state = json.load(open(state_path)) if os.path.exists(state_path) else {}
def save():
    json.dump(state, open(state_path, "w"))
if args[0] == "version":
    sys.exit(1 if os.environ.get("FAKE_DOCKER_DOWN") else 0)
if args[0] == "inspect":
    name = args[-1]
    kill = os.environ.get("FAKE_DOCKER_KILL_ON_INSPECT")  # "<n>:<signal>:<seconds>": the nth inspect signals its caller, then hangs
    if kill:
        nth, signame, hang = kill.split(":")
        import signal, time
        seen_path = state_path + ".inspects"
        seen_count = (int(open(seen_path).read()) if os.path.exists(seen_path) else 0) + 1
        open(seen_path, "w").write(str(seen_count))
        if seen_count == int(nth):
            os.kill(os.getppid(), getattr(signal, signame))
            time.sleep(float(hang))
            if os.environ.get("FAKE_DOCKER_INSPECT_FAILS_AFTER_KILL"):
                sys.exit(1)
    if name not in state:
        sys.exit(1)
    print(json.dumps(dict(state[name], id=state[name].get("id", "id-" + name))))
    sys.exit(0)
if args[0] == "run":
    rest, labels, ports, memory, name = args[1:], {}, {}, None, None
    while rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag == "-d":
            continue
        value = rest.pop(0)
        if flag == "--name":
            name = value
        elif flag == "--label":
            key, _, label = value.partition("=")
            labels[key] = label
        elif flag == "-p":
            ip, port, spec = value.split(":")
            ports[spec] = [{"HostIp": ip, "HostPort": port}]
        elif flag == "--memory":
            memory = value
    if name in state:
        sys.exit(125)  # docker: the name is already in use by another container
    if os.environ.get("FAKE_DOCKER_RUN_FAILS") == "1":
        sys.exit(1)
    state[name] = {"labels": labels, "ports": ports, "running": True, "memory": 8589934592 if memory == "8g" else -1,
                   "image": rest[0], "id": "id-%s-%s" % (name, os.urandom(3).hex())}
    save()
    with open(os.environ["FAKE_DOCKER_SEEN"], "a") as f:
        f.write((secret or "") + "\n")
    sys.exit(1 if os.environ.get("FAKE_DOCKER_RUN_FAILS") == "leaves" else 0)  # leaves: made, then fails (a port race)
if args[0] == "start":
    if os.environ.get("FAKE_DOCKER_START_FAILS"):
        sys.exit(1)
    state[args[1]]["running"] = True
    save()
    sys.exit(0)
if args[0] == "rm":
    killing = os.environ.get("FAKE_DOCKER_KILL_ON_RM")
    if killing and not os.path.exists(state_path + ".killed"):  # the first rm only: its caller gets the signal mid-call
        import signal, time
        open(state_path + ".killed", "w").close()
        os.kill(os.getppid(), getattr(signal, killing))
        time.sleep(0.5)
    def holder(target):  # the key of the container a name or an ID points at
        if target in state:
            return target
        return next((key for key, found in state.items() if found.get("id", "id-" + key) == target), None)
    if os.environ.get("FAKE_DOCKER_SWAP_ON_RM") and not os.path.exists(state_path + ".swapped") and holder(args[-1]):
        open(state_path + ".swapped", "w").close()  # a foreign container takes the name just before the removal
        key = holder(args[-1])
        state[key]["id"] = state[key].get("id", "id-" + key)
        state[key + "#old"] = state[key]
        state[key] = {"labels": {"x.sql-pool": "foreign"}, "ports": state[key]["ports"], "running": True, "stale": True,
                      "memory": 8589934592, "id": "foreign-id"}
        save()
    if os.environ.get("FAKE_DOCKER_RM_FAILS"):
        sys.exit(1)  # docker answers, the removal doesn't happen
    state.pop(holder(args[-1]), None)
    save()
    sys.exit(0)
if args[0] == "exec":
    if os.environ.get("FAKE_DOCKER_SWAP_ON_EXEC") and not os.path.exists(state_path + ".swapped-exec"):
        open(state_path + ".swapped-exec", "w").close()  # a foreign container takes the name during the wait
        state[args[1]] = {"labels": {"x.sql-pool": "foreign"}, "ports": state[args[1]]["ports"], "running": True,
                          "stale": True, "memory": 8589934592, "id": "foreign-id"}
        save()
        sys.exit(1)
    never = os.environ.get("FAKE_DOCKER_NEVER_READY", "")
    sys.exit(1 if never == "1" or args[1] in never.split(",") or not state[args[1]]["running"]
             or state[args[1]].get("stale") else 0)
sys.exit(0)
'''
SERVER = {"image": "synthetic/sql@sha256:" + "0" * 64, "memory": "8g", "sqlMemoryLimitMb": 4096, "readySeconds": 1,
          "poolLabel": "x.sql-pool", "kindLabel": "x.fixture"}


def server_state(pool, kind, running=True, labels=None):
    """A container of pool `pool` and kind `kind` as the fake docker holds it."""
    return {"labels": labels if labels is not None else {"x.sql-pool": pool, "x.fixture": kind},
            "ports": {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": "40001"}]}, "running": running,
            "memory": 8589934592, "id": "id-%s-%s" % (pool, kind)}
