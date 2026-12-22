"""Run the shared runtime's tests from a clean checkout using its shipped payload."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time


MAX_SECONDS = 55 * 60
# Rounded wall times from the complete retained qualification, used only to distribute work.
RETAINED_SECONDS = {"train-publish": 129, "train-promote": 128, "pr-metadata": 127, "train-assemble": 125,
                    "train-record": 95, "hot-files": 79, "commit-check": 65, "ready-check": 25, "done-guard": 24,
                    "review-queue": 22, "set-verdict": 17, "agent-note": 8, "agent-ledger": 6, "delegate": 5,
                    "loop-usage": 2, "row-timing": 1, "move-map": 35, "sql-cleanup": 5, "check-mirrors": 38, "sql-lease": 94, "sql-allocator-clock": 1, "test-environment": 90, "heavy-lane": 85, "sql-pair": 1, "sql-pair-state": 1, "sql-pair-capacity": 1,
                    "sql-pair-composition": 2, "sql-pair-lifecycle": 2, "sql-pair-wrapper": 3}


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite",choices=("unit","retained","integration","provider","adoption","offline","all"),default="offline")
    parser.add_argument("--case",action="append",default=[],metavar="MODULE.CLASS.METHOD",
                        help="run a named unit, integration, or provider case; may be repeated")
    parser.add_argument("--shard", metavar="INDEX/TOTAL", help="run one balanced, one-based retained shard")
    parser.add_argument("--timeout-seconds", type=int, default=MAX_SECONDS,
                        help="wall-clock budget for the entire invocation (maximum 3300 seconds)")
    parser.add_argument("--clean-home", action="store_true",
                        help="run under a throwaway HOME and XDG folders and fail if the real home changes "
                             "or the throwaway one keeps files (uses scripts/run-with-clean-home.py)")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    if not 1 <= args.timeout_seconds <= MAX_SECONDS:
        parser.error("--timeout-seconds must be between 1 and 3300")
    if args.shard is not None:
        if args.suite not in ("retained", "adoption") or not re.fullmatch(r"[1-9][0-9]*/[1-9][0-9]*", args.shard):
            parser.error("--shard requires --suite retained or adoption and a one-based INDEX/TOTAL")
        index, count = map(int, args.shard.split("/"))
        if index > count:
            parser.error("shard index exceeds its total")
        args.shard = (index, count)
    if args.case and args.suite not in ("unit","integration","provider"):
        parser.error("--case requires a unit, integration, or provider suite")
    for case in args.case:
        if (not re.fullmatch(r"test_\w+\.[A-Za-z_]\w*\.test_\w+",case)
                or not (source/"tests"/args.suite/(case.split(".")[0]+".py")).is_file()):
            parser.error("unknown test case in "+args.suite+": "+case)
    return args


def retained_groups(names, shard):
    if shard is None:
        return sorted(names)
    index, count = shard
    if index > len(names):
        return []
    groups = [[] for _ in range(min(count, len(names)))]
    costs = [0] * len(groups)
    for name in sorted(names, key=lambda n: (-RETAINED_SECONDS.get(n, 1), n)):
        lightest = min(range(len(groups)), key=costs.__getitem__)
        groups[lightest].append(name)
        costs[lightest] += RETAINED_SECONDS.get(name, 1)
    return sorted(groups[index-1])


# The context panel's folder is one fixed, lasting folder that every broker makes, a test's broker included. It is
# not a folder of one piece of work.
LASTING = {"herdr-context"}


def left_behind(scratch):
    """The entries tests left in the run's temporary folder, in name order."""
    return sorted(entry.name for entry in os.scandir(scratch) if entry.name not in LASTING)


SHORT_PATH = 24
SETTLE_SECONDS = 20


def short_folder(scratch):
    """A folder whose path is short enough for a unix socket under it (104 bytes on macOS). The run's temporary
    folder serves when it is short itself; otherwise one small folder under /tmp holds the sockets and the few
    installations that bind one under their home."""
    if len(str(Path(scratch).resolve())) <= SHORT_PATH:
        return Path(scratch)
    return Path(tempfile.mkdtemp(prefix="pt-", dir="/tmp" if os.path.isdir("/tmp") else None))


def marks(roots):
    return sorted({str(path) for root in roots for path in (Path(root), Path(root).resolve())})


def left_processes(roots, *, run=subprocess.run):
    """The processes the run started that are still alive: their command line or their environment names one of the
    run's temporary folders. Returns {pid: command}. The runner and its parent are not counted.

    A process that merely has a file open there is not the run's: a container runtime's virtual machine holds a
    bind-mounted test folder open, serves every container on the machine, and must never be counted or stopped."""
    found = marks(roots)
    own = {os.getpid(), os.getppid()}
    pids = set()
    listing = run(["ps", "-axEo", "pid=,command="], capture_output=True, text=True, errors="replace")
    for line in listing.stdout.splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid.isdigit() and any(mark in command for mark in found) and " -axEo pid=,command=" not in command:
            pids.add(int(pid))
    rows = {}
    for pid in sorted(pids - own):
        shown = run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, errors="replace").stdout.strip()
        if shown:
            rows[pid] = shown[:300]
    return rows


def stop_left(rows):
    """End what was left, so that a failed run still leaves nothing behind."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in rows:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(1)


def require_nothing_left(suite, folders, roots, *, settle=SETTLE_SECONDS, processes=left_processes, stop=stop_left):
    """Fail the run, naming them, when a suite left a process pointing into the run's temporary folders or an entry
    in them. A helper that a test detached is given a short time to end by itself."""
    deadline = time.monotonic() + settle
    rows = processes(roots)
    while rows and time.monotonic() < deadline:
        time.sleep(1)
        rows = processes(roots)
    entries = [str(Path(folder)/name) for folder in dict.fromkeys(map(str, folders)) for name in left_behind(folder)]
    if not rows and not entries:
        return
    stop(rows)
    lines = [f"The {suite} tests left {len(rows)} processes and {len(entries)} temporary entries behind."]
    lines += [f"  process {pid}: {command}" for pid, command in rows.items()]
    lines += ["  entry " + entry for entry in entries[:40]]
    raise SystemExit("\n".join(lines))


def main():
    args = arguments()
    source = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="process-tests-") as directory, contextlib.ExitStack() as stack:
        root = Path(directory)
        shutil.copytree(source.parent/".process",root/"kit")
        shutil.copytree(source/"tests",root/"tests",ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        shutil.copytree(source/"packaging",root/"packaging")
        if args.suite in ("unit","integration","offline","all"):
            (root/"director/bin").mkdir(parents=True)
            for helper in ("director-start", "director-session", "director-ask"):
                shutil.copy2(source.parent/"director/bin"/helper, root/"director/bin"/helper)
        for helper in ("audit-executables.py","model-check.py"):
            shutil.copy2(source/helper,root/helper)
        home = root/"home"
        home.mkdir(mode=0o700)
        env = dict(PATH=os.environ["PATH"],HOME=str(home),PYTHONDONTWRITEBYTECODE="1",GIT_CONFIG_NOSYSTEM="1",
                   PROCESS_GITHUB_GATEWAY_UNPACED="1")
        # Every test writes its temporary files under one short folder of this run. It is removed with the run, and
        # the unit suite fails when a test leaves anything in it.
        # the unit suite fails when a test leaves anything in it. It is made under the caller's TMPDIR, so a caller
        # chooses the volume. A path too long for a unix socket gets one small short folder beside it.
        scratch = Path(tempfile.mkdtemp(prefix="pt-"))
        stack.callback(shutil.rmtree,scratch,ignore_errors=True)
        short = short_folder(scratch)
        stack.callback(shutil.rmtree,short,ignore_errors=True)
        env["TMPDIR"] = str(scratch)
        env["PROCESS_TEST_SHORT"] = str(short)
        def nothing_left(suite):
            require_nothing_left(suite,(scratch,short),(scratch,short,root))
        def run(*command):
            subprocess.run(command,cwd=root,env=env,check=True)
        def case_command(suite):
            if args.case:
                return [sys.executable,"-B","-c",
                        "import sys, unittest; sys.path.insert(0,sys.argv.pop(1)); unittest.main(module=None)",
                        str(root/"tests"/suite),"-v",*dict.fromkeys(args.case)]
            return [sys.executable,"-B","-m","unittest","discover","-s","tests/"+suite,"-v"]
        if args.suite in ("unit","offline","all"):
            if not args.case:
                subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests",
                                "-p", "test_public_runner.py", "-v"], cwd=source, env=env, check=True)
            run(*case_command("unit"))
            nothing_left("unit")
        if args.suite in ("integration","offline","all"):
            # Keep Docker Desktop's selected endpoint and installed builder available
            # inside the test home without copying credentials or desktop settings.
            env["DOCKER_HOST"] = os.environ.get("DOCKER_HOST") or subprocess.check_output(
                ["docker","context","inspect","--format","{{.Endpoints.docker.Host}}"],text=True).strip()
            plugins = subprocess.check_output(
                ["docker","info","--format","{{json .ClientInfo.Plugins}}"],text=True)
            builder = next((plugin["Path"] for plugin in json.loads(plugins)
                            if plugin["Name"] == "buildx"), None)
            if builder:
                plugin_dir = home/".docker/cli-plugins"
                plugin_dir.mkdir(parents=True)
                (plugin_dir/"docker-buildx").symlink_to(Path(builder).resolve(strict=True))
            run(*case_command("integration"))
            nothing_left("integration")
        if args.suite in ("retained","offline","all"):
            bindings=json.loads((root/"kit/policy/executables.json").read_bytes())
            bound_suites = {case.removeprefix("retained.") for cases in bindings.values() for case in cases
                            if case.startswith("retained.")}
            # The Codex usage entry also has a direct unit binding. Its full suite still ships.
            codex_suites = {"loop-usage", "set-verdict"}
            carried = root / "tests/carried"
            for name in retained_groups(bound_suites | codex_suites, args.shard):
                folder = carried / ("adapters/codex/scripts/tests" if name in codex_suites else "scripts/tests")
                print(f"Retained suite {name}", flush=True)
                run(sys.executable,"-IB",folder/("run_"+name.replace("-","_")+".py"),"-v")
            nothing_left("retained")
        if args.suite == "adoption":
            adoption(source, root, env, args)
        if args.suite in ("provider","all"):
            native = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", DISABLE_AUTOUPDATER="1",
                          DISABLE_INSTALLATION_CHECKS="1")
            subprocess.run(case_command("provider"),
                           cwd=root,env=native,check=True)


# test_matrix_tools alone takes about 70 minutes, so it runs as this many slices of its cases (PROCESS_TEST_SHARD).
ADOPTION_SLICES = {"test_matrix_tools": 4}
ADOPTION_SLOWEST = ("test_matrix_tools", "test_task_start", "test_orchestration_rules", "test_claude_hooks", "test_move_inventory")


def adoption_slices(name):
    """The (label, environment) pairs a module runs as: one plain run, or one per slice of a long module."""
    count = ADOPTION_SLICES.get(name, 1)
    if count == 1:
        return [("", {})]
    return [(f" [{index}/{count}]", {"PROCESS_TEST_SHARD": f"{index}/{count}"}) for index in range(1, count + 1)]


def adoption(source, root, env, args):
    """The maintainer harness: project-adoption rehearsals and the harness's own unit tests, in a staged harness root.

    Opt-in. It replays an adopting project's pinned revision, so PROCESS_VETTING_MULTIPLI_CLONE must name a checkout of it.
    Reports go to PROCESS_VETTING_DIR (default: the git-ignored process-development/vetting of this checkout)."""
    clone = os.environ.get("PROCESS_VETTING_MULTIPLI_CLONE")
    if not clone or not Path(clone).is_dir():
        sys.exit("--suite adoption needs PROCESS_VETTING_MULTIPLI_CLONE set to a checkout of the sample adopting project")
    harness = runpy.run_path(str(source/"stage-harness.py"))["stage"](root/"harness-root")
    # The rehearsals use the machine's real Docker, .NET and browser caches, so they keep the caller's environment
    # (each test builds its own throwaway home where it needs one); this suite is not for --clean-home.
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PROCESS_VETTING_MULTIPLI_CLONE=clone)
    env.pop("PROCESS_VETTING_DIR", None)  # unit tests that build their own roots must not inherit a reports folder
    reports = dict(env, PROCESS_VETTING_DIR=os.environ.get("PROCESS_VETTING_DIR", str(source/"vetting")))
    commands = [(name + label, [sys.executable, "-B", "-m", "unittest", name],
                 dict(reports, PYTHONPATH=os.pathsep.join((".", "tests/project_adoption")), **extra))
                for name in sorted((path.stem for path in (harness/"tests/project_adoption").glob("test_*.py")),
                                   key=lambda n: (n not in ADOPTION_SLOWEST, n))
                for label, extra in adoption_slices(name)]
    commands.append(("harness unit tests", [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests/unit"],
                     dict(env, PYTHONPATH=os.pathsep.join((".", "tests/unit")))))
    if args.shard:  # slowest modules first, dealt round-robin
        index, count = args.shard
        commands = [command for position, command in enumerate(commands) if position % count == index - 1]
    running, failed = [], []
    def reap():
        for name, process in list(running):
            if process.poll() is None:
                continue
            running.remove((name, process))
            print(("ok     " if process.returncode == 0 else "FAILED ") + name, flush=True)
            if process.returncode:
                failed.append(name)
    for name, command, environment in commands:
        while len(running) >= 4:
            reap()
            time.sleep(.5)
        running.append((name, subprocess.Popen(command, cwd=harness, env=environment)))
    while running:
        reap()
        time.sleep(.5)
    if failed:
        sys.exit("adoption failures: " + ", ".join(failed))


def linux_worker_groups(pid):
    """Read descendants of every worker thread without launching another process."""
    groups = {pid}
    pending = [pid]
    seen = {pid}
    while pending:
        parent = pending.pop()
        for children in Path(f"/proc/{parent}/task").glob("*/children"):
            try:
                descendants = children.read_text().split()
            except FileNotFoundError:
                continue
            for child in map(int, descendants):
                if child in seen:
                    continue
                seen.add(child)
                try:
                    groups.add(os.getpgid(child))
                except ProcessLookupError:
                    continue
                pending.append(child)
    return groups


def worker_groups(pid, deadline):
    """Include separate sessions created by suite drivers while their ancestry is still visible."""
    if sys.platform.startswith("linux") and Path(f"/proc/{pid}/task/{pid}/children").is_file():
        return linux_worker_groups(pid)
    groups = {pid}
    try:
        listing = subprocess.check_output(["ps","-axo","pid=,ppid=,pgid="], text=True,
                                          timeout=min(1, max(.01, deadline-time.monotonic())/2))
    except (OSError, subprocess.SubprocessError):
        return groups
    children = {}
    for row in listing.splitlines():
        child, parent, group = map(int, row.split())
        children.setdefault(parent, []).append((child,group))
    pending = [pid]
    while pending:
        for child,group in children.get(pending.pop(), ()):
            groups.add(group)
            pending.append(child)
    return groups


def stop_worker(worker, deadline):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(worker.pid)], capture_output=True,
                           timeout=max(.01, deadline-time.monotonic()))
        finally:
            worker.kill()
    else:
        groups = worker_groups(worker.pid, deadline)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for group in groups:
                try:
                    os.killpg(group, sig)
                except ProcessLookupError:
                    pass
            if sig == signal.SIGTERM:
                try:
                    worker.wait(timeout=min(1, max(0, deadline-time.monotonic())/2))
                except subprocess.TimeoutExpired:
                    pass
    worker.wait(timeout=max(.01, deadline-time.monotonic()))


def supervise():
    started = time.monotonic()
    args = arguments()
    deadline = started + args.timeout_seconds
    setup = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    # Supervise the entire invocation, including checkout setup, Docker discovery and temporary-directory cleanup.
    # The signal handler lets a POSIX worker clean its test home while the supervisor retains its hard deadline.
    # After that unwind the worker leaves with os._exit: a normal shutdown would block on the stdout lock a test's
    # daemon thread holds, and the interpreter aborts ("Python quit unexpectedly").
    entry = ("import os,runpy,signal,sys; path=sys.argv.pop(1); sys.argv[0]=path; stopped=[]\n"
             "def stop(*_): stopped.append(1); sys.exit(124)\n"
             "signal.signal(signal.SIGTERM, stop)\n"
             "try: runpy.run_path(path)['main']()\n"
             "finally:\n"
             "    if stopped: os._exit(124)")
    guard = state = None
    if args.clean_home:
        guard = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/run-with-clean-home.py"))
        state = guard["start"]()
        setup["env"] = state["env"]
    worker = subprocess.Popen([sys.executable, "-B", "-c", entry, str(Path(__file__).resolve()), *sys.argv[1:]], **setup)
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    old_term = signal.signal(signal.SIGTERM, interrupted)
    try:
        reserve = min(5, args.timeout_seconds/10)
        status = worker.wait(timeout=max(0, deadline-time.monotonic()-reserve))
    except subprocess.TimeoutExpired:
        stop_worker(worker, deadline)
        print(f"Test run exceeded its {args.timeout_seconds}-second budget.", file=sys.stderr)
        status = 124
    except KeyboardInterrupt:
        stop_worker(worker, min(deadline, time.monotonic()+5))
        status = 130
    finally:
        signal.signal(signal.SIGTERM, old_term)
    if guard:
        problems = guard["finish"](state)
        for problem in problems:
            print("home guard: " + problem, file=sys.stderr)
        status = status or (1 if problems else 0)
    return status


if __name__=="__main__":
    sys.exit(supervise())
