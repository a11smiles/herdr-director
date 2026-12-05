"""Claude event translation for the kit scripts; no delivery or claim-store rules.

Inputs: strict UTF-8 stdin JSON via hookio.read_payload; hook_event_name, cwd,
tool_name and tool_input.command (Bash) or tool_input.file_path (Write/Edit/MultiEdit).
CLAUDE_PROJECT_DIR selects the scripts directory, otherwise the event cwd's git
root does. The script always runs in the event/command cwd, including literal cd,
prefix chdir and git -C. Paths are canonicalized against that repository's root.
Hot-file identity reads that root's .process/project.json commitCheck.branch and
git symbolic-ref --short HEAD, never an event's task number or task environment.
Optional branch config is needed only for a matching claim; no claims is a no-op.

Scripts receive no stdin: commit-check/done-guard receive no arguments; hot-files
receives exactly list. Both output streams must be strict UTF-8. Commit success
is silent, codes 1/2 block; done codes 0/1 are JSON systemMessage context and all
failures are one context note, exit 0; hot-files requires code 0 and valid TSV.
The total deadline is 5 seconds, including parsing and children. Tests may only
shorten it using KIT_HOOK_DEADLINE_SECONDS. Children have owned process groups;
the existing guardrail-integrity.kill_group terminates/reaps them on any error.
No shell evaluation, claim-store access, or status mutation occurs here.
"""
import importlib.util
import itertools
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
DIRECTORY = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("library", os.path.join(DIRECTORY, "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
hookio = library.load("hookio")
shell = library.load("shell")
# Reuse the existing owned-child cleanup, not a second implementation.
kill_group = runpy.run_path(os.path.join(DIRECTORY, "..", "guardrail-integrity.py"))["kill_group"]
TOOLS = {"commit-check": ("Bash",), "hot-files": ("Write", "Edit", "MultiEdit")}
DEADLINE_SECONDS = 5.0
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def interrupted(number, frame):
    for other in SIGNALS:
        signal.signal(other, signal.SIG_IGN)
    # subprocess retries InterruptedError as EINTR; this exception must unwind it.
    raise RuntimeError("interrupted by " + signal.Signals(number).name)


def text(value):
    """A nonempty, UTF-8 encodable string without NUL, including spaces in paths."""
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("missing or malformed input")
    value.encode("utf-8")
    return value


def run(command, cwd, deadline):
    """Bounded argv invocation with strict streams and owned-child cleanup."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("timeout")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    previous = {number: signal.signal(number, interrupted) for number in SIGNALS}
    child = None
    try:
        child = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        out, err = child.communicate(timeout=left)
        return child.returncode, out.decode("utf-8"), err.decode("utf-8")
    except BaseException:
        if child is not None:
            kill_group(child)
        raise
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def git(cwd, deadline, *args):
    code, out, err = run(["git", "-c", "core.fsmonitor=false", *args], cwd, deadline)
    if code:
        raise ValueError("git failed in %s: %s" % (cwd, err.strip()))
    return out[:-1] if out.endswith("\n") else out


def directory(path, cwd):
    found = os.path.realpath(os.path.join(cwd, text(path)))
    if not os.path.isdir(found):
        raise ValueError("not a directory: " + found)
    return found


def prefix_directory(simple, cwd):
    """The parser's supported env/sudo directory options, before the git program."""
    words = shell.arguments(simple)
    for index, word in enumerate(words):
        if word.rsplit("/", 1)[-1] == "git":
            break
        if word in ("-C", "--chdir", "-D") and index + 1 < len(words):
            cwd = directory(words[index + 1], cwd)
        elif word.startswith("--chdir="):
            cwd = directory(word.split("=", 1)[1], cwd)
    return cwd


def push_directories(command, cwd, deadline):
    """Use the established tokenizer/program/options semantics for fixed push cases."""
    simple = []
    for kind, value in itertools.chain(shell.tokens(command, deadline, dollar_quotes=True), [("s", "")]):
        if kind != "s":
            simple.append((kind, value))
            continue
        name, args = shell.program(simple, lambda word: word in ("git", "cd"))
        if name == "cd" and len(args) == 1:
            cwd = directory(args[0], cwd)
        if name == "git":
            index = shell.first_word_index(args, 0, {"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
            if index < len(args) and args[index] == "push":
                target = prefix_directory(simple, cwd)
                option = 0
                while option < index:
                    if args[option] == "-C":
                        if args[option + 1]:
                            target = directory(args[option + 1], target)
                        option += 2
                    elif args[option] == "-c":
                        option += 2
                    elif args[option].startswith("-C"):
                        target = directory(args[option][2:], target)
                        option += 1
                    elif args[option].startswith("-c"):
                        option += 1
                    else:
                        # Repository override options cannot silently check the wrong repository.
                        raise ValueError("unsupported git repository option: " + args[option])
                yield target
        simple = []


def invoke(name, cwd, deadline):
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        project = directory(project, cwd)
    else:
        project = git(cwd, deadline, "rev-parse", "--show-toplevel")
    release = os.path.realpath(os.path.join(DIRECTORY, "..", "..", "..", ".."))
    scripts = (os.path.join(release, "scripts") if os.path.isfile(os.path.join(release, "policy", "executables.json"))
               else os.path.join(project, ".process", "scripts"))
    script = os.path.join(scripts, name)
    if not os.path.isfile(script) or not os.access(script, os.X_OK):
        raise ValueError("missing or nonexecutable script: " + script)
    return run([script] + (["list"] if name == "hot-files" else []), cwd, deadline)


def task_identity(root, deadline):
    """Use commit-check's configured full-match/capture convention, from the actual branch."""
    path = os.path.join(root, ".process", "project.json")
    opened = hookio.open_regular(path, os)
    if opened is None:
        raise ValueError("cannot read task identity: " + path)
    with opened[0] as file:
        project = json.loads(file.read().decode("utf-8"))
    config = project.get("commitCheck", {}) if isinstance(project, dict) else None
    pattern = config.get("branch") if isinstance(config, dict) else None
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("cannot determine task identity from " + path)
    rule = re.compile(pattern)
    if rule.groups != 1:
        raise ValueError("task identity branch pattern needs one capture group: " + path)
    branch = git(root, deadline, "symbolic-ref", "--short", "HEAD")
    match = rule.fullmatch(branch)
    if match is None or re.fullmatch(r"[1-9][0-9]{0,8}", match.group(1) or "") is None:
        raise ValueError("cannot determine task identity for branch " + branch)
    return match.group(1)


def relative_path(path, root, cwd):
    resolved = os.path.realpath(os.path.join(cwd, text(path)))
    relative = os.path.relpath(resolved, root)
    if relative == ".." or relative.startswith("../") or relative == ".":
        raise ValueError("path outside repository: " + path)
    return relative


def claims(output, root):
    """Validate the script's four-field TSV; never read or reinterpret the claim store."""
    found = {}
    lines = output.split("\n")
    if lines[-1] == "":
        lines.pop()
    for line in lines:
        fields = line.split("\t")
        if len(fields) != 4 or any(not part or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in part)
                                   for part in fields):
            raise ValueError("malformed claim output")
        path, task, branch, session = fields
        if (os.path.isabs(path) or not re.fullmatch(r"task #[1-9][0-9]{0,8}", task)
                or not branch.startswith("branch ") or not branch[7:]
                or not session.startswith("session ") or not session[8:]
                or any(c.isspace() for c in session[8:])):
            raise ValueError("malformed claim output")
        canonical = relative_path(path, root, root)
        if canonical in found:
            raise ValueError("ambiguous duplicate claim output")
        found[canonical] = (task[6:], line)
    return found


def hot_files(payload, cwd, deadline):
    requested = text(payload["tool_input"].get("file_path"))
    code, out, err = invoke("hot-files", cwd, deadline)
    if code != 0:
        raise ValueError("script exit %s: %s%s" % (code, out, err))
    root = git(cwd, deadline, "rev-parse", "--show-toplevel")
    records = claims(out, root)
    claim = records.get(relative_path(requested, root, cwd))
    if claim is not None and claim[0] != task_identity(root, deadline):
        raise ValueError("claimed by " + claim[1])


def main(name):
    deadline = time.monotonic() + hookio.deadline_seconds("KIT_HOOK_DEADLINE_SECONDS", DEADLINE_SECONDS, os)
    try:
        payload = hookio.read_payload(sys)
        if payload is None:
            raise ValueError("malformed stdin JSON")
        if name != "done-guard":
            tool = text(payload.get("tool_name"))
            if tool not in TOOLS[name]:
                return 0
            if not isinstance(payload.get("tool_input"), dict):
                raise ValueError("missing tool_input")
        event = "SessionStart" if name == "done-guard" else "PreToolUse"
        if payload.get("hook_event_name") != event:
            raise ValueError("missing or incorrect hook_event_name")
        cwd = text(payload.get("cwd"))
        if not os.path.isabs(cwd):
            raise ValueError("cwd must be absolute")
        cwd = directory(cwd, cwd)
        if name == "commit-check":
            command = text(payload["tool_input"].get("command"))
            for target in push_directories(command, cwd, deadline):
                code, out, err = invoke(name, target, deadline)
                if code in (1, 2):
                    print(out + err or "commit-check refused", file=sys.stderr, end="" if out + err else "\n")
                    return 2
                if code != 0:
                    raise ValueError("undefined script exit %s" % code)
        elif name == "done-guard":
            code, out, err = invoke(name, cwd, deadline)
            if code not in (0, 1):
                raise ValueError("script exit %s" % code)
            if out or err:
                print(json.dumps({"systemMessage": out + err}))
        else:
            hot_files(payload, cwd, deadline)
        return 0
    except Exception as error:
        detail = " ".join(str(error).split())
        if name == "done-guard":
            print(json.dumps({"systemMessage": "done-guard hook failed: " + detail}))
            return 0
        print(name + " hook: " + detail + "; blocking", file=sys.stderr)
        return 2
