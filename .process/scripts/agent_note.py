"""Record which agent session made a commit, as a git note, and share the notes. Run through agent-note.

Usage: agent-note record [--json] | agent-note detect [--json] | agent-note push-notes <remote> |
       agent-note declare <agent>

declare <agent> (#2408, adapters/codex/declare-agent.md) writes the session hint {"role": <agent>} of the Codex session
it runs in (CODEX_THREAD_ID) for an agent on project.json's `codex.agents` list; it exits 2 for no thread id or an
agent not on the list (nothing is written, nothing inferred) and 1 for a failed write. record merges into that hint
and keeps the declared role.

record (the post-commit hook) finds the agent session this commit was made in and writes the attribution
contract's per-commit note on HEAD with `git notes --ref=agent add -f`, as one line of JSON. Outside any agent
session it writes nothing. detect prints what record would write and writes nothing. push-notes (the pre-push
hook) fetches <remote>'s refs/notes/agent into refs/notes/agent-remote, merges it with `cat_sort_uniq`, and pushes
refs/notes/agent with --no-verify. A note merged from two writers holds one JSON object per line; readers take the
line with the newest recordedAt.

The session, in order:
1. Claude Code: CLAUDECODE=1 and CLAUDE_CODE_SESSION_ID. Version: the basename of CLAUDE_CODE_EXECPATH when it is
   a version number, else the transcript's. Effort: CLAUDE_EFFORT, else the transcript's. Model: the transcript's
   newest assistant model (projects/*/<session>.jsonl in each Claude configuration folder agent-ledger reads).
2. Codex: CODEX_THREAD_ID names the session; its rollout file under the Codex sessions folder gives the rest.
3. Otherwise the newest Codex or Copilot CLI session written in the last 15 minutes whose cwd equals, contains or
   is inside `git rev-parse --show-toplevel`. When HC_TERMINAL_ID is set, `hc get <id> --json`'s status.app limits
   this to that harness; the lookup is given 0.4 second, or AGENT_NOTE_HC_SECONDS (a number up to 30) when set, but
   never more than the run's time left less PARSE_RESERVE_SECONDS for the git write and PARSE_WINDOW_SECONDS for
   the log's parse (so any AGENT_NOTE_HC_SECONDS leaves both), and a lookup that runs out of time limits nothing.
The role: PROCESS_ROLE, else the session's agent setting or selected agent, else "unknown", normalized as
agent-ledger does. With HC_TERMINAL_ID, the terminal's `director.automation` label is the automation. When the role
came from PROCESS_ROLE or an automation is known, record also writes them to
<state>/session-hints/<harness>/<session>.json for agent-ledger. Lines are `git show --numstat --format= HEAD`'s
sums (binary files count 0).

record and detect run under one deadline of 0.8 second (BUDGET_SECONDS) from their start, so a commit waits at most
about 1 second for the hook; a log that can't be read in the deadline minus PARSE_RESERVE_SECONDS leaves
activeSecondsAtCommit null, and a run that passes the deadline writes no note.
Exit codes: record and push-notes always exit 0 and print one `agent-note:` warning line on a problem, nothing on
success; detect exits 0 with a session, 1 with none; 2 bad arguments.
"""
import glob
import json
import os
import re
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import agent_logs  # noqa: E402

USAGE = ("usage: agent-note record [--json] | agent-note detect [--json] | agent-note push-notes <remote> | "
         "agent-note declare <agent>")
NOTES_REF = "refs/notes/agent"
REMOTE_REF = "refs/notes/agent-remote"
RECENT_SECONDS = 15 * 60
HC_SECONDS = 0.4  # the herdr lookup's time, unless AGENT_NOTE_HC_SECONDS gives another (hc_seconds)
BUDGET_SECONDS = 0.8  # the one deadline of a record or detect run
PARSE_RESERVE_SECONDS = 0.25  # what a log's parse leaves for the git calls and the note's write
PARSE_WINDOW_SECONDS = 0.15  # what the herdr lookup leaves the log's parse, before that reserve
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)+")
APPS = {"claude": "claude-code", "claude-code": "claude-code", "codex": "codex", "copilot": "copilot-cli",
        "copilot-cli": "copilot-cli"}


class TimedOut(Exception):
    pass


def git(*args, timeout=5, check=True):
    done = subprocess.run(["git", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    if check and done.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (args[0], first_error(done.stderr)))
    return done


def first_error(stderr):
    """The first `fatal:` or `error:` line of git's stderr, else its last line."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    for line in lines:
        if line.startswith(("fatal:", "error:")):
            return line
    return lines[-1] if lines else "no message"


def parse(harness, path, deadline):
    """(Session, whether it was read completely) of a log, read until PARSE_RESERVE_SECONDS before the deadline."""
    try:
        return agent_logs.PARSERS[harness](path, deadline - PARSE_RESERVE_SECONDS), True
    except agent_logs.Deadline:
        return None, False


def claude_transcript(session):
    for folder in agent_logs.claude_dirs():
        found = glob.glob(os.path.join(folder, "projects", "*", glob.escape(session) + ".jsonl"))
        if found:
            return max(found, key=os.path.getmtime)
    return None


def codex_file(thread):
    found = glob.glob(os.path.join(agent_logs.codex_dir(), "*", "*", "*", "*" + glob.escape(thread) + ".jsonl"))
    return max(found, key=os.path.getmtime) if found else None


def related(cwd, top):
    if not isinstance(cwd, str) or not cwd:
        return False
    cwd, top = os.path.realpath(cwd), os.path.realpath(top)
    return cwd == top or top.startswith(cwd.rstrip("/") + "/") or cwd.startswith(top.rstrip("/") + "/")


def first_json(path, wanted):
    """The first entry of a log whose type is `wanted`, read from its first 64 lines."""
    with agent_logs.open_log(path) as log:
        for count, line in enumerate(log):
            if count >= 64:
                return None
            entry = agent_logs.loads(line)
            if entry is not None and entry.get("type") == wanted:
                return entry
    return None


def recent_session(top, harness_only, now):
    """(harness, path) of the newest Codex or Copilot CLI log written recently whose cwd is related to top."""
    candidates = []
    if harness_only in (None, "codex"):
        for root, _, files in os.walk(agent_logs.codex_dir()):
            candidates += [("codex", os.path.join(root, name)) for name in files if name.endswith(".jsonl")]
    if harness_only in (None, "copilot-cli"):
        candidates += [("copilot-cli", p) for p in glob.glob(os.path.join(agent_logs.copilot_dir(), "*", "events.jsonl"))]
    recent = []
    for harness, path in candidates:
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if now - mtime <= RECENT_SECONDS:
            recent.append((mtime, harness, path))
    for _, harness, path in sorted(recent, reverse=True):
        try:
            if harness == "codex":
                entry = first_json(path, "session_meta")
                cwd = ((entry or {}).get("payload") or {}).get("cwd")
            else:
                entry = first_json(path, "session.start") or first_json(path, "session.resume")
                cwd = (((entry or {}).get("data") or {}).get("context") or {}).get("cwd")
        except OSError:
            continue
        if related(cwd, top):
            return harness, path
    return None


def hc_seconds(env):
    """How long the herdr lookup may take: AGENT_NOTE_HC_SECONDS when it is a number above 0 and up to 30, else
    HC_SECONDS."""
    try:
        value = float(env.get("AGENT_NOTE_HC_SECONDS", ""))
    except ValueError:
        return HC_SECONDS
    return value if 0 < value <= 30 else HC_SECONDS


def herdr(env, deadline):
    """(harness or None, automation or None) from the herdr terminal this runs in, within the deadline."""
    terminal = env.get("HC_TERMINAL_ID")
    if not terminal:
        return None, None
    try:
        left = deadline - PARSE_RESERVE_SECONDS - PARSE_WINDOW_SECONDS - time.monotonic()
        done = subprocess.run(["hc", "get", terminal, "--json"], capture_output=True, text=True,
                              timeout=max(0.01, min(hc_seconds(env), left)))
        record = json.loads(done.stdout) if done.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, None
    if not isinstance(record, dict):
        return None, None
    status = record.get("status") if isinstance(record.get("status"), dict) else {}
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    automation = labels.get("director.automation")
    return APPS.get(str(status.get("app") or "").lower()), automation if isinstance(automation, str) and automation else None


def detect(env, top, now, deadline):
    """The session dict for a commit made now in `top`, or None outside any agent session."""
    app, automation = herdr(env, deadline)
    found = None
    if env.get("CLAUDECODE") == "1" and env.get("CLAUDE_CODE_SESSION_ID"):
        session_id = env["CLAUDE_CODE_SESSION_ID"]
        path = claude_transcript(session_id)
        found = {"harness": "claude-code", "session": session_id, "path": path}
    elif env.get("CODEX_THREAD_ID"):
        found = {"harness": "codex", "session": env["CODEX_THREAD_ID"], "path": codex_file(env["CODEX_THREAD_ID"])}
    else:
        recent = recent_session(top, app if app in ("codex", "copilot-cli") else None, now)
        if recent is not None:
            found = {"harness": recent[0], "session": None, "path": recent[1]}
    if found is None:
        return None
    session, complete = (parse(found["harness"], found["path"], deadline) if found["path"] else (None, False))
    if session is not None:
        found["session"] = found["session"] or session.session
    if not found["session"]:
        return None
    version = "unknown"
    if found["harness"] == "claude-code" and VERSION.fullmatch(os.path.basename(env.get("CLAUDE_CODE_EXECPATH") or "")):
        version = os.path.basename(env["CLAUDE_CODE_EXECPATH"])
    elif session is not None:
        version = session.version
    effort = env.get("CLAUDE_EFFORT") if found["harness"] == "claude-code" else None
    role_source = "PROCESS_ROLE" if env.get("PROCESS_ROLE") else None
    role = env.get("PROCESS_ROLE") or (session.role if session is not None else None)
    return {
        "harness": found["harness"], "session": found["session"], "version": version or "unknown",
        "model": (session.model if session is not None else None) or "unknown",
        "effort": effort or (session.effort if session is not None else None),
        "role": agent_logs.normalize_role(role), "roleFromEnvironment": role_source is not None,
        "started": agent_logs.iso(session.first) if session is not None and session.first else None,
        "activeSeconds": int(round(session.active())) if session is not None and complete else None,
        "automation": automation,
    }


def line_counts():
    added = removed = 0
    for line in git("show", "--numstat", "--format=", "HEAD").stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            added += int(parts[0])
            removed += int(parts[1])
    return {"added": added, "removed": removed}


def note(found, lines, now):
    return {"schemaVersion": 1,
            "agent": {"role": found["role"], "harness": found["harness"], "harnessVersion": found["version"],
                      "model": found["model"], "effort": found["effort"]},
            "session": {"id": found["session"], "started": found["started"],
                        "activeSecondsAtCommit": found["activeSeconds"]},
            "lines": lines, "recordedAt": agent_logs.iso(now)}


def write_hint(found):
    """Merge the role (from PROCESS_ROLE only) and the automation into the session's hint. A Codex session keeps the
    role it declared (#2408: `agent-note declare` writes it, a later PROCESS_ROLE never replaces it); for every other
    harness a later PROCESS_ROLE replaces the earlier role, as before."""
    try:
        agent_logs.update_hint(found["harness"], found["session"], {
            "role": found["role"] if found["roleFromEnvironment"] else None, "automation": found["automation"]},
            keep=("role",) if found["harness"] == "codex" else ())
    except ValueError:
        pass  # an id that can't name a hint file gets no hint; the note is already written


def declare(agent, env):
    """Exit code of `agent-note declare <agent>`: 0 once the hint {"role": agent} of this Codex session
    (CODEX_THREAD_ID) is written, 2 for no thread id or an agent not on project.json's codex.agents list, 1 for a
    write that failed; one `agent-note:` line on stderr for each. Nothing is inferred: the agent is the argument."""
    thread = env.get("CODEX_THREAD_ID")
    if not thread:
        print("agent-note: no CODEX_THREAD_ID; declare runs inside a Codex session", file=sys.stderr)
        return 2
    listed = agent_logs.codex_agents()
    if agent not in listed:
        print("agent-note: %s is not a Codex agent on codex.agents (%s)" % (agent, ", ".join(listed) or "none"),
              file=sys.stderr)
        return 2
    try:
        agent_logs.update_hint("codex", thread, {"role": agent})
    except ValueError as error:
        print("agent-note: no hint written: %s" % error, file=sys.stderr)
        return 2
    except OSError as error:
        print("agent-note: no hint written: %s" % error, file=sys.stderr)
        return 1
    return 0


def alarm(signum, frame):
    raise TimedOut()


def record(as_json, write):
    """Exit code of record (write=True) or detect."""
    signal.signal(signal.SIGALRM, alarm)
    signal.setitimer(signal.ITIMER_REAL, BUDGET_SECONDS)
    deadline = time.monotonic() + BUDGET_SECONDS
    try:
        now = time.time()
        top = git("rev-parse", "--show-toplevel").stdout.strip()
        found = detect(dict(os.environ), top, now, deadline)
        if found is None:
            if not write:
                print(json.dumps(None) if as_json else "agent-note: no agent session")
            return 0 if write else 1
        value = note(found, line_counts(), now)
        if write:
            text = json.dumps(value, separators=(",", ":"))
            done = subprocess.run(["git", "notes", "--ref=agent", "add", "-f", "-F", "-", "HEAD"], input=text + "\n",
                                  capture_output=True, text=True, timeout=5)
            if done.returncode != 0:
                print("agent-note: no note written: %s" % (done.stderr.strip().splitlines() or ["git notes failed"])[-1],
                      file=sys.stderr)
                return 0
            write_hint(found)
        if as_json or not write:
            print(json.dumps(value, indent=2 if as_json else None))
        return 0
    except TimedOut:
        print("agent-note: gave up after %g seconds; no note written" % BUDGET_SECONDS, file=sys.stderr)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("agent-note: no note written: %s" % error, file=sys.stderr)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    return 0 if write else 1


def push_notes(remote):
    """Fetch, merge and push the agent notes; a failure is one warning line, never an error."""
    try:
        listed = git("ls-remote", remote, NOTES_REF, timeout=20)
        if listed.stdout.strip():
            git("fetch", "--no-tags", "--quiet", remote, "+%s:%s" % (NOTES_REF, REMOTE_REF), timeout=30)
            if git("rev-parse", "--verify", "--quiet", NOTES_REF, check=False).returncode != 0:
                git("update-ref", NOTES_REF, REMOTE_REF)
            else:
                git("notes", "--ref=agent", "merge", "--quiet", "-s", "cat_sort_uniq", REMOTE_REF, timeout=20)
        if git("rev-parse", "--verify", "--quiet", NOTES_REF, check=False).returncode != 0:
            return 0
        git("push", "--no-verify", "--quiet", remote, "%s:%s" % (NOTES_REF, NOTES_REF), timeout=30)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("agent-note: agent notes not shared with %s: %s" % (remote, error), file=sys.stderr)
    return 0


def main(argv):
    if argv[:1] == ["declare"] and len(argv) == 2 and argv[1]:
        return declare(argv[1], os.environ)
    if argv[:1] == ["push-notes"] and len(argv) == 2 and argv[1]:
        return push_notes(argv[1])
    if argv[:1] in (["record"], ["detect"]) and argv[1:] in ([], ["--json"]):
        return record(argv[1:] == ["--json"], argv[0] == "record")
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
