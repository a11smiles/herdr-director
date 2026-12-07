"""Pipe every case in cases*.json and matrix*.json (next to this file) into the no-scripted-replace hook and compare
its verdict. A matrix file lists literal [expected, prefix] pairs and forms; each case is prefix + form.

Each case is [expected, command, note] or [expected, command, note, stderr]: expected is "BLOCK" (exit 2) or "pass"
(exit 0), and stderr, when present, is the exact line the hook must print to stderr (compared after stripping
surrounding whitespace). A command of null sends empty input, and a command starting with "RAW:" sends the rest as raw
(not JSON) input. Commands are only data: the hook reads them as text, nothing is executed, there is no network access
and no file is edited. Every hook call runs in a fresh temporary directory.

Usage: python3 -I run.py [path/to/no-scripted-replace.sh]   (default: ../no-scripted-replace.sh)
It also checks that a missing or broken python3 blocks, that 800k-character commands take under 0.5 s of CPU, that the
2 s deadline blocks, and that no __pycache__ is written. Exits 1 if any case or check does not match.
"""
import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

here = os.path.dirname(os.path.abspath(__file__))
hook = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "..", "no-scripted-replace.sh"))
EXIT = {"BLOCK": 2, "pass": 0}
PROGRESS = 100  # cases between a file's progress lines (#1260)
# `python3 -I -B -c CPU_CLOCK <core>` runs the core as launch.sh does, with time.monotonic counting its CPU time, as
# run_message_times.FROZEN_CLOCK fixes it (#1256), so the core's deadline can't expire on a loaded machine's waits.
CPU_CLOCK = "import runpy, sys, time\ntime.monotonic = time.process_time\nrunpy.run_path(sys.argv[1], run_name='__main__')\n"

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)


def payload(command):
    if command is None:
        return ""
    if command.startswith("RAW:"):
        return command[4:]
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})


def run_hook(raw, cwd, env=None, launcher=None, args=None, timeout=30):
    """The hook, run by launcher when given, or the command args in its place, on raw."""
    args = args or ([launcher, hook] if launcher else [hook])
    return subprocess.run(args, input=raw, text=True, capture_output=True, cwd=cwd, env=env, timeout=timeout)


def load(path):
    """The cases in a cases*.json file, or a matrix*.json file expanded to [expected, prefix + form, note] rows."""
    with open(path) as f:
        data = json.load(f)
    if not os.path.basename(path).startswith("matrix"):
        return data
    omit = set(data["omit"])
    return [[expected, prefix + form, "matrix"] for expected, prefix in data["prefixes"] for form in data["forms"]
            if prefix + form not in omit]


mismatches = total = 0
with tempfile.TemporaryDirectory(prefix="hook-tests-") as cwd:
    files = sorted(glob.glob(os.path.join(here, "cases*.json"))) + sorted(glob.glob(os.path.join(here, "matrix*.json")))
    for path in files:
        cases = load(path)
        bad = 0
        for number, case in enumerate(cases, 1):
            if number > 1 and (number - 1) % PROGRESS == 0:  # so a long file isn't quiet for minutes under load
                print(f"{os.path.basename(path)}: {number - 1} of {len(cases)} cases")
            expected, command, note = case[0], case[1], case[2]
            result = run_hook(payload(command), cwd)
            code, stderr = result.returncode, result.stderr.strip()
            total += 1
            if code != EXIT[expected]:
                bad += 1
                print(f"MISMATCH {os.path.basename(path)}: expected {expected} got exit {code} | {note} | {command!r}"[:240])
            elif len(case) > 3 and stderr != case[3]:
                bad += 1
                print(f"MISMATCH {os.path.basename(path)}: {note} | stderr {stderr!r}, expected {case[3]!r}"[:400])
        mismatches += bad
        print(f"{os.path.basename(path)}: {len(cases)} cases, {bad} mismatches")

    # Without python3 the hook must block (fail closed), never pass.
    env = {"PATH": "/nonexistent"}
    code = run_hook(payload("ls"), cwd, env=env, launcher="/bin/bash").returncode
    total += 1
    if code != 2:
        mismatches += 1
        print(f"MISMATCH python3 missing: expected exit 2 got {code}")
    print(f"python3 missing (PATH=/nonexistent): exit {code}")

    # A broken interpreter must block too: the wrapper turns every exit code other than 0 into 2.
    fakebin = os.path.join(cwd, "fakebin")
    os.makedirs(fakebin)
    for status in (1, 139):
        with open(os.path.join(fakebin, "python3"), "w") as fake:
            fake.write(f"#!/bin/sh\nexit {status}\n")
        os.chmod(os.path.join(fakebin, "python3"), 0o755)
        code = run_hook(payload("ls"), cwd, env={"PATH": f"{fakebin}:/usr/bin:/bin"}, launcher="/bin/bash").returncode
        total += 1
        if code != 2:
            mismatches += 1
            print(f"MISMATCH broken python3 (exit {status}): expected exit 2 got {code}")
        print(f"broken python3 exiting {status}: exit {code}")

    # Linear time: an 800k-character command is checked in under 0.5 s of CPU.
    for label, command in (("bare word", "x" * 800000), ("quoted argument", 'echo "' + "y" * 800000 + '"')):
        start = run_message_times.children_cpu()
        try:
            code = run_hook(payload(command), cwd).returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
        cpu = run_message_times.children_cpu() - start
        total += 1
        if code != 0 or cpu >= 0.5:
            mismatches += 1
            print(f"MISMATCH 800k {label}: expected exit 0 in under 0.5 s of CPU, got {code} in {cpu:.2f} s")
        print(f"800k-character {label}: exit {code} in {cpu:.2f} s of CPU")

    # Linear time for unquoted heredocs whose candidate terminator lines are all continued by a backslash.
    for repeats in (4000, 8000):
        start = run_message_times.children_cpu()
        try:
            code = run_hook(payload("cat <<A\nx\\\nA\n" * repeats), cwd).returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
        cpu = run_message_times.children_cpu() - start
        total += 1
        if code != 0 or cpu >= 0.5:
            mismatches += 1
            print(f"MISMATCH continued heredocs x{repeats}: expected exit 0 in under 0.5 s of CPU, got {code} in {cpu:.2f} s")
        print(f"continued heredocs x{repeats}: exit {code} in {cpu:.2f} s of CPU")

    # The 2 s deadline blocks: 20 million one-word commands take longer than that to check. The input is built first,
    # the core runs under CPU_CLOCK, so its 2 s deadline counts its own CPU time, and the hook's CPU time is bounded,
    # not elapsed time, so load and startup delays don't count (#1260). Every case above runs the hook through its
    # launcher, which this row bypasses. 90 s covers the wall time a loaded machine takes for 2 s of CPU (12 s at load
    # 100); a core that blocks hits it.
    data = payload("x;" * 20000000)
    core = os.path.join(os.path.dirname(hook), "no-scripted-replace.py")
    start = run_message_times.children_cpu()
    try:
        code = run_hook(data, cwd, args=[sys.executable, "-I", "-B", "-c", CPU_CLOCK, core], timeout=90).returncode
    except subprocess.TimeoutExpired:
        code = "timeout"
    cpu = run_message_times.children_cpu() - start
    total += 1
    if code != 2 or cpu >= 5:
        mismatches += 1
        print(f"MISMATCH deadline: expected exit 2 in under 5 s of CPU, got {code} in {cpu:.2f} s")
    print(f"40M-character command past the deadline: exit {code} in {cpu:.2f} s of CPU")

# Running the hook must leave no bytecode cache beside it: an untracked file under .claude/hooks stops the session.
caches = [root for root, dirs, _ in os.walk(os.path.dirname(hook)) if "__pycache__" in dirs]
total += 1
if caches:
    mismatches += 1
    print(f"MISMATCH __pycache__ written under {caches}")
print(f"__pycache__ beside the hook: {len(caches)} folders")

print(f"hook {hook}")
print(f"total {total} checks, {mismatches} mismatches")
sys.exit(1 if mismatches else 0)
