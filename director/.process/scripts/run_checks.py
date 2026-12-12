"""Run discovered tests and optional project checks from this checkout.

--gate reads ordered gate rows from project.json; --e2e reads its optional e2e
check. --pool <name>, the reviewer's pool, gives every check exactly the variables codex.environment holds, over
the caller's, so no variable is typed on the command. --port-offset <n> sets the project's port-offset variable
for every check, as the heavy-run wrapper's does. Gate runs select affected test runners using preflight's declared inputs,
retaining all runners when changed paths are unknown. Missing optional checks name their skips. Rows use the matrix's check
contract and are validated before any command runs. End-to-end checks always
hold a heavy slot; other rows hold one when heavy is true. Project pinning
hooks remain behind their existing write-protection boundary.

Selected runners execute concurrently, bounded by CPU count and selected
count. The hook latency benchmark runs after the other selected runners finish
to isolate the normal-commit wall-time measurement (run_checks.py:208–235).
Complete "<check> PASS|FAIL <seconds>s <log path>" records print in
discovery order, followed by runner wall time; gate/e2e execute afterward on
the main thread.

Each check writes a separate log under TMPDIR/run-checks/<head>-<pid>, prints
PASS or FAIL, and does not prevent later checks from running. Exit 0 means all
passed, 1 means a check failed, and 2 means configuration or invocation refused.
"""
import concurrent.futures
import contextlib
import functools
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
# G5: L13,L15 -> L213-L235; L14 -> L213-L235 L208-L235
# Preflight stays at its old location until the integration task moves its callers.
HERE = os.path.dirname(os.path.realpath(__file__))
CHECKOUT = os.path.dirname(os.path.dirname(HERE))
if os.path.basename(os.path.dirname(HERE))!=".process" or os.path.isfile(os.path.join(HERE, "..", "release-manifest.json")):
    sys.path.insert(0,HERE)
    from train_project import checkout_for
    CHECKOUT=checkout_for(HERE)
TEST_SLOT = os.path.join(HERE, "test-slot")  # the kit's test entry point, beside this script
def project_folder():
    """scripts.projectFolder of the project's project.json (default "tools"): the repository folder of project-owned scripts."""
    path = os.path.join(CHECKOUT, ".process", "project.json")
    if not os.path.isfile(path):  # a missing file or a FIFO is refused later, with its own message
        return "tools"
    try:
        with open(path) as stream:
            found = json.load(stream)
        found = found.get("scripts") if isinstance(found, dict) else None
        name = found.get("projectFolder", "tools") if isinstance(found, dict) else "tools"
    except (OSError, ValueError):
        return "tools"
    return name if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+", name) else "tools"


project_tools = os.path.join(CHECKOUT, project_folder(), "check_runtime.py")
runtime_path = project_tools if os.path.isfile(project_tools) else os.path.join(CHECKOUT, ".process", "project", "check_runtime.py")
try:
    for name, path in (("preflight", os.path.join(CHECKOUT, ".claude", "scripts", "preflight.py")),
                       ("runtime", runtime_path),
                       ("matrix", os.path.join(HERE, "qa-matrix.py"))):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        globals()[name] = module
except (OSError, ImportError) as error:
    print("run-checks: %s can't be loaded: %s" % (path, error), file=sys.stderr)
    raise SystemExit(2)

USAGE = "usage: run-checks.sh [--pool <name>] [--port-offset <n>] [--gate] [--e2e]"
FLAGS = ("--gate", "--e2e")  # the only flags, each at most once, in any order, beside --pool <name>
# Each runner folder, after the name its checks start with.
FOLDERS = (("scripts", preflight.RUNNERS), ("hooks", os.path.join(".claude", "hooks", "tests")),
           ("process", os.path.join(".process", "scripts", "tests")),
           ("codex", ".process/adapters/codex/scripts/tests"))
if runtime_path == project_tools:
    FOLDERS = FOLDERS[:2] + (("process", "tools/tests"),)
# A runner file name that is run; any other character could break its one line (a newline) or its log path.
RUNNER_NAME = re.compile(r"[A-Za-z0-9_.-]+")
HOOK_BENCHMARK = "process/run_githooks_notes.py"
# What a write the sandbox denies prints (EPERM), unlike a mode-000 file's "Permission denied" (EACCES), matched in
# any case: Python prints "Operation not permitted", node and pnpm "EPERM: operation not permitted".
SANDBOX_DENIED = "Operation not permitted"


def run_runner(check, path, log, cancel=None):
    """Whether the runner at `path` exits 0, run with this python3 -I -B -X NO_BYTECODE in the checkout, its stdout and stderr in the
    file `log`. scripts/tests' HOOK_RUNNER runs with the real git first on PATH, and fails unrun, saying why in its
    log, when xcrun can't give it."""
    command = (sys.executable, "-I", "-B", "-X", runtime.NO_BYTECODE, path)
    if check == FOLDERS[0][0] + "/" + preflight.HOOK_RUNNER:
        try:
            command = ("env", "PATH=" + preflight.real_git_first()) + command
        except preflight.state.Failure as error:
            with open(log, "wb") as f:
                f.write(("%s, so the real git can't be put first on PATH\n" % error).encode())
            return False
    # Each runner takes a test-suite slot of its own, so one invocation never exceeds the machine's limit,
    # whichever entry point reached this file; a run already inside a held slot nests as test-slot's docstring says.
    # --same-group keeps the runner in this script's process group, as it was before test-slot, so the group kill that
    # ends a stopped run still ends its runners.
    return run_step((TEST_SLOT, "--same-group") + command, log, cancel=cancel,
                    environ=runtime.runner_environment(os.environ))


def run_step(command, log, cwd=CHECKOUT, project=False, cancel=None, environ=None):
    """Run a command with captured output; configured checks use protected project pinning hooks."""
    with open(log, "wb") as f:
        try:
            if project:
                pinned = runtime.pin_command(command)
                if list(pinned) != list(command):
                    runtime.check_tools()
                command = pinned
            if cancel is None:
                return subprocess.run(command, cwd=cwd, env=environ, stdout=f, stderr=subprocess.STDOUT).returncode == 0
            if cancel.is_set():
                return False
            # Keep the existing process group and reap owned runner work when
            # the main thread is interrupted during concurrent execution.
            with subprocess.Popen(command, cwd=cwd, env=environ, stdout=f, stderr=subprocess.STDOUT) as process:
                while not cancel.is_set():
                    try:
                        return process.wait(timeout=0.05) == 0
                    except subprocess.TimeoutExpired:
                        pass
                # A runner is started by test-slot, which forwards SIGTERM to the runner's group and frees its slot;
                # killing test-slot itself would leave the runner running.
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                return False
        except runtime.Failure as error:
            f.write(("%s\n" % error).encode())
            return False
        except OSError as error:
            f.write(("%s can't be run: %s\n" % (command[0], error.strerror)).encode())
            return False


def run_heavy(command, log, cwd=CHECKOUT):
    """Use the matrix's canonical admission/wrapper route and owned process-group cleanup."""
    folder = os.path.dirname(log)
    entry = {"id": os.path.basename(log)[:-len(".log")], "heavy": True,
             "cwd": os.path.relpath(cwd, CHECKOUT)}
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        code, _, outcome, _ = matrix.run_row(entry, list(command), CHECKOUT, descriptor, folder)
        if code is None:
            with open(log, "w") as stream:
                stream.write(outcome + "\n")
        return code == 0
    finally:
        os.close(descriptor)


def refuse(name, log):
    """Fails the runner `name`, whose file name isn't safe, unrun, saying why in its log."""
    with open(log, "w") as f:
        f.write("%r has a character outside [A-Za-z0-9_.-], so it isn't run\n" % name)
    return False


def changed_files():
    """Read committed and local changed paths, preserving main's fail-safe selection."""
    diff = ("diff", "--name-only", "--no-renames", "-z")
    try:
        base = preflight.git("-C", CHECKOUT, "merge-base", "HEAD", "refs/remotes/origin/main").strip()
        listed = (preflight.git("-C", CHECKOUT, *diff, base + "...HEAD") + "\0"
                  + preflight.git("-C", CHECKOUT, *diff, "HEAD") + "\0"
                  + preflight.git("-C", CHECKOUT, "ls-files", "--others", "--exclude-standard", "-z"))
    except preflight.state.Failure:
        return None
    return [path for path in listed.split("\0") if path]


def wanted(runner, changed):
    """Keep unknown runners/diffs and changes to kit paths or declared runner inputs."""
    if changed is None:
        return True
    inputs = preflight.RUNNER_INPUTS.get(runner)
    if inputs is None:
        return True
    return any(path.casefold() == root.casefold() or path.casefold().startswith(root.casefold() + "/")
               for path in changed for root in preflight.KIT + inputs)


def check_result(check, logs, run, safe=True):
    """Run a check and return its outcome and complete line without printing from a worker.

    Unsafe names and paths retain escaped one-line formatting.
    """
    log = os.path.join(logs, check + ".log")
    start = time.monotonic()
    os.makedirs(os.path.dirname(log), exist_ok=True)  # its folder's first check may be one that isn't run
    passed = run(log)
    seconds = time.monotonic() - start
    with open(log, "rb") as f:
        denied = not passed and SANDBOX_DENIED.lower().encode() in f.read().lower()
    line = ("%s %s %ds %s%s" if safe else "%r %s %ds %r%s") \
        % (check, "PASS" if passed else "FAIL", seconds, log, " sandbox" if denied else "")
    return passed, line


def report(check, logs, run, safe=True):
    """Run and print one project check, preserving escaped unsafe names."""
    passed, line = check_result(check, logs, run, safe)
    print(line, flush=True)
    return passed


def runner_cpu_count(quota_path="/sys/fs/cgroup/cpu.max"):
    """Respect the CPU bandwidth available to a cgroup v2 worker."""
    host = os.cpu_count() or 1
    try:
        with open(quota_path, encoding="ascii") as quota_file:
            quota, period = quota_file.read().split()
    except FileNotFoundError:
        return host
    if quota == "max":
        return host
    period = int(period)
    return min(host, (int(quota) + period - 1) // period)


def run_runners(logs, changed):
    """Select once, run bounded workers, then emit complete records in discovery order."""
    cancel = threading.Event()
    selected = []
    checks = []
    for prefix, folder in FOLDERS:
        for name in preflight.runner_names(CHECKOUT, folder):
            check = prefix + "/" + name
            if not wanted(os.path.join(folder, name), changed):
                checks.append((check, None))
                continue
            safe = bool(RUNNER_NAME.fullmatch(name))
            execute = functools.partial(run_runner, check, os.path.join(CHECKOUT, folder, name), cancel=cancel) if safe else \
                functools.partial(refuse, name)
            checks.append((check, len(selected)))
            selected.append((check, logs, execute, safe))
    failed = []
    started = time.monotonic()
    # Empty selection must not construct an executor with zero workers.
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(runner_cpu_count(), len(selected))) \
            if selected else contextlib.nullcontext() as pool:
        try:
            futures = {index: pool.submit(check_result, *check) for index, check in enumerate(selected)
                       if check[0] != HOOK_BENCHMARK}
            for check, index in checks:
                if index is None:
                    print("%s SKIP" % check, flush=True)
                    continue
                if check == HOOK_BENCHMARK:
                    concurrent.futures.wait(futures.values())
                    passed, line = check_result(*selected[index])
                else:
                    passed, line = futures[index].result()
                print(line, flush=True)
                failed.append(not passed)
        except BaseException:
            # Signal workers before executor shutdown waits for them. Queued
            # runners observe the same event before launching a subprocess.
            cancel.set()
            raise
    print("runners wall time %.3fs" % (time.monotonic() - started), flush=True)
    return failed


def read_checks(gate, e2e):
    """Validate selected project checks, using the matrix's existing row contract."""
    project = matrix.read_project(CHECKOUT)
    entries = project.get("gate", []) if gate else []
    if not isinstance(entries, list):
        raise matrix.Failure("project.json gate must be a list")
    end = [project["e2e"]] if e2e and "e2e" in project else []
    seen = []
    for key, rows in (("gate", entries), ("e2e", end)):
        for entry in rows:
            problem = matrix.entry_problem(entry, seen)
            if problem:
                raise matrix.Failure("project.json %s: %s" % (key, problem))
            seen.append(entry["id"])
    if (entries or end) and runtime.ERROR:
        raise matrix.Failure(runtime.ERROR)
    for enabled, key, rows in ((gate, "gate", entries), (e2e, "e2e", end)):
        if enabled and not rows:
            print("run-checks: skipped %s (not configured)" % key, file=sys.stderr)
    return entries, end


def run_check(entry, logs, heavy=False):
    """Execute one validated configured row with its cwd, note and heavy policy."""
    if entry.get("note"):
        print(entry["note"], file=sys.stderr)
    cwd = os.path.join(CHECKOUT, entry.get("cwd", ""))
    execute = functools.partial(run_heavy, entry["command"], cwd=cwd) if heavy or entry.get("heavy", False) else \
        functools.partial(run_step, entry["command"], cwd=cwd, project=True)
    return report(entry["id"], logs, execute)


def read_arguments(args):
    """(the --pool name or None, the --port-offset value or None, the flags) of the arguments, or None when they are not
    usage: each flag, --pool and --port-offset at most once, in any order, the last two followed by their values."""
    values, flags, words = {}, [], iter(args)
    for word in words:
        if word in ("--pool", "--port-offset") and word not in values:
            values[word] = next(words, None)
            if values[word] is None:
                return None
        elif word in FLAGS and word not in flags:
            flags.append(word)
        else:
            return None
    return values.get("--pool"), values.get("--port-offset"), flags


def main(args):
    read = read_arguments(args)
    if read is None:
        print(USAGE, file=sys.stderr)
        return 2
    pool, offset, args = read
    gate, e2e = "--gate" in args, "--e2e" in args
    refusals = []
    if pool is not None:
        refusals.append(runtime.use_pool(pool, "run-checks"))  # the reviewer's variables, for every check this run starts
    if offset is not None and not any(refusals):
        refusals.append(runtime.use_port_offset(offset, pool, "run-checks"))
    refusal = next((line for line in refusals if line), None)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    try:
        entries, end = read_checks(gate, e2e)
    except matrix.Failure as error:
        print("run-checks: " + str(error), file=sys.stderr)
        return 2
    missing = runtime.protection_refusal() if end or any(row.get("heavy", False) for row in entries) else None
    if missing:
        print("run-checks: " + missing, file=sys.stderr)
        return 2
    parent = os.environ.get("TMPDIR")
    if not os.path.isabs(parent or ""):
        print("run-checks: TMPDIR is not an absolute folder", file=sys.stderr)
        return 2
    runs = os.path.join(parent, "run-checks")
    if os.path.islink(runs):
        print("run-checks: %s is a link" % runs, file=sys.stderr)
        return 2
    try:
        sha = preflight.git("-C", CHECKOUT, "rev-parse", "--verify", "--short=%d" % preflight.state.SHORT_SHA,
                            "HEAD").strip()
    except preflight.state.Failure:
        print("run-checks: git can't read the checkout's commit", file=sys.stderr)
        return 2
    logs = os.path.join(runs, "%s-%d" % (sha, os.getpid()))
    os.makedirs(runs, exist_ok=True)
    try:
        os.mkdir(logs, 0o700)  # never a folder an earlier run, or anyone else, made
    except FileExistsError:
        print("run-checks: %s already exists" % logs, file=sys.stderr)
        return 2
    if end or any(row.get("heavy", False) for row in entries):
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, runtime.terminated)
    changed = changed_files() if gate else None
    failed = run_runners(logs, changed)
    for entry in entries:
        failed.append(not run_check(entry, logs))
    if end:
        failed.append(not run_check(end[0], logs, heavy=True))
    print("%d passed, %d failed" % (failed.count(False), failed.count(True)))
    return 1 if any(failed) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
