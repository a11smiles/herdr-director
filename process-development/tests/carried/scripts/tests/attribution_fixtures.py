"""Shared fixtures for the agent-attribution tests (run_agent_ledger, run_agent_note, run_githooks_notes,
run_pr_metadata): a scratch HOME with synthetic Claude Code, Codex and Copilot CLI logs, throwaway git repositories,
copies of the scripts under test, and an environment with every real harness, herdr and process variable removed,
so no test reads real logs, real GitHub or the main checkout. Each fixture message holds SECRET, which no output may
contain.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.abspath(os.path.join(HERE, "../../../../kit/scripts"))
PROJECT_SCRIPTS = os.path.dirname(HERE)
IN_PROJECT = os.path.basename(os.path.dirname(PROJECT_SCRIPTS)) == ".process"
if IN_PROJECT:
    SCRIPTS = PROJECT_SCRIPTS
KIT = os.path.dirname(SCRIPTS)
REPO = os.path.dirname(KIT)
TRAIN_FIXTURE = os.path.join(REPO, "tests", "fixtures", "example-train")
SECRET = "do-not-copy-this-prompt-text"
SCRIPT_FILES = ("agent_logs.py", "agent_note.py", "agent-note", "agent-ledger", "pr-metadata", "pr-metadata.py",
                "train_project.py")
# A project.json holding only the list of Codex agents (#2408), for install_scripts(project=...).
CODEX_AGENTS_PROJECT = {"codex": {"agents": {"codex-reviewer": "hourly completed-work review",
                                             "codex-train-operator": "the full matrix run",
                                             "codex-plan-reviewer": "plan approvals"}}}


def real_git_dir():
    """The folder of the git that macOS's /usr/bin/git shim runs (the shim writes an xcrun cache some sandboxes
    refuse, which would add a line to every hook's stderr), or None elsewhere."""
    try:
        done = subprocess.run(["xcrun", "--find", "git"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    path = done.stdout.strip()
    return os.path.dirname(path) if done.returncode == 0 and os.path.isfile(path) else None


GIT_DIR = real_git_dir()


def environment(home, extra=None, path_first=()):
    """Keep platform paths and locale, then add only the fixture identity and explicit test inputs."""
    env = {k: os.environ[k] for k in ("PATH","TMPDIR","TMP","TEMP","LANG","LC_ALL","LC_CTYPE","SystemRoot")
           if k in os.environ}
    bin_dir = os.path.join(home, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    python = os.path.join(bin_dir, "python3")
    if not os.path.exists(python):
        os.symlink(sys.executable, python)
    env.update(HOME=home, GIT_CONFIG_GLOBAL=os.path.join(home, "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com", GIT_COMMITTER_NAME="Test",
               GIT_COMMITTER_EMAIL="test@example.com",
               PATH=os.pathsep.join([*path_first, *([GIT_DIR] if GIT_DIR else []), bin_dir, env.get("PATH", "")]))
    env.update(extra or {})
    return env


def git(repo, env, *args, check=True):
    done = subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True, text=True)
    if check and done.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), done.stderr))
    return done


def install_scripts(root, project=None, hooks=False):
    """Copy the scripts under test into <root>/.process/scripts (and .githooks when asked); returns the folder."""
    scripts = os.path.join(root, ".process", "scripts")
    os.makedirs(scripts, exist_ok=True)
    for name in SCRIPT_FILES:
        shutil.copy2(os.path.join(SCRIPTS, name), scripts)
    if project is not None:
        with open(os.path.join(root, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(project, f)
    if hooks:
        hook_project = REPO if IN_PROJECT else os.path.join(REPO, "tests", "fixtures", "sample-project")
        shutil.copytree(os.path.join(hook_project, ".githooks"),
                        os.path.join(root, ".githooks"), dirs_exist_ok=True)
    return scripts


def write_lines(path, entries, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for entry in entries:
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def claude_assistant(ts, message_id, model="claude-opus-5-5", effort="high", usage=None):
    usage = usage or {"input_tokens": 10, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 5,
                      "output_tokens": 50, "output_tokens_details": {"thinking_tokens": 20}}
    return {"type": "assistant", "timestamp": ts, "sessionId": "s", "version": "2.1.329", "effort": effort,
            "cwd": "/work/project", "gitBranch": "feature",
            "message": {"id": message_id, "model": model, "role": "assistant",
                        "content": [{"type": "text", "text": SECRET}], "usage": usage}}


def claude_transcript(home, session, entries, project="-work-project", folder=".claude", subagent=None, meta=None,
                      mtime=None):
    base = os.path.join(home, folder, "projects", project)
    if subagent is None:
        return write_lines(os.path.join(base, session + ".jsonl"), entries, mtime)
    path = write_lines(os.path.join(base, session, "subagents", "agent-%s.jsonl" % subagent), entries, mtime)
    if meta is not None:
        with open(path[:-len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as f:
            json.dump(meta, f)
    return path


def claude_session(ts_list, role="application-architect"):
    """A Claude main transcript: an agent setting, a user prompt, a streamed assistant message written twice, a
    second message and one turn duration."""
    first, second, third = ts_list
    return [
        {"type": "agent-setting", "agentSetting": role, "sessionId": "s"},
        {"type": "user", "timestamp": first, "cwd": "/work/project", "gitBranch": "feature", "version": "2.1.329",
         "message": {"role": "user", "content": SECRET}},
        claude_assistant(second, "msg-1"),
        claude_assistant(second, "msg-1"),
        claude_assistant(third, "msg-2", effort="medium"),
        {"type": "system", "subtype": "turn_duration", "durationMs": 90000, "timestamp": third},
    ]


def codex_rollout(home, session, entries, day="2026/11/20", mtime=None):
    path = os.path.join(home, ".codex", "sessions", day, "rollout-2026-11-20T10-00-00-%s.jsonl" % session)
    return write_lines(path, entries, mtime)


def codex_meta(ts, session, cwd="/work/project", agent_path=None, parent=None, agent_role=None, nickname=None):
    """A Codex session_meta. A spawned thread (agent_path or parent) carries Codex's thread_spawn block, with the
    path and nickname its parent made up and its agent_role (null unless the spawn named one), and repeats the path
    and nickname at the top as real rollouts do; a top-level session carries agent_role at the top when given."""
    payload = {"id": session, "cwd": cwd, "cli_version": "0.170.0", "originator": "codex-tui",
               "base_instructions": {"text": SECRET},
               "git": {"branch": "feature", "repository_url": "git@github.com:example-org/example-repo.git"}}
    if agent_path or parent:
        payload["source"] = {"subagent": {"thread_spawn": {"parent_thread_id": parent, "depth": 1,
                                                           "agent_path": agent_path, "agent_nickname": nickname,
                                                           "agent_role": agent_role}}}
        payload.update({"agent_path": agent_path, "agent_nickname": nickname})
    elif agent_role:
        payload["agent_role"] = agent_role
    return {"timestamp": ts, "type": "session_meta", "payload": payload}


def codex_context(ts, model="gpt-6-astra", effort="high"):
    return {"timestamp": ts, "type": "turn_context", "payload": {"model": model, "effort": effort, "cwd": "/w"}}


def codex_usage(input_tokens=1000, cached=600, written=0, output=300, reasoning=100):
    return {"input_tokens": input_tokens, "cached_input_tokens": cached, "cache_write_input_tokens": written,
            "output_tokens": output, "reasoning_output_tokens": reasoning,
            "total_tokens": input_tokens + output}


def codex_record(ts, response, **usage):
    return {"timestamp": ts, "type": "token_usage_record",
            "payload": {"response_id": response, "usage": codex_usage(**usage)}}


def codex_count(ts, total):
    return {"timestamp": ts, "type": "event_msg",
            "payload": {"type": "token_count", "info": {"total_token_usage": total, "last_token_usage": total}}}


def codex_message(ts):
    return {"timestamp": ts, "type": "response_item", "payload": {"type": "message", "content": SECRET}}


def codex_complete(ts, ms):
    return {"timestamp": ts, "type": "event_msg", "payload": {"type": "task_complete", "duration_ms": ms,
                                                              "last_agent_message": SECRET}}


def copilot_events(home, session, entries, mtime=None):
    return write_lines(os.path.join(home, ".copilot", "session-state", session, "events.jsonl"), entries, mtime)


def copilot_start(ts, session, cwd="/work/project"):
    return {"type": "session.start", "timestamp": ts,
            "data": {"sessionId": session, "copilotVersion": "1.0.95",
                     "context": {"cwd": cwd, "repository": "example-org/example-repo", "branch": "feature"}}}


def copilot_usage(ts, model="gpt-6.1-sol", cost=1.0):
    return {"type": "session.usage_record", "timestamp": ts,
            "data": {"usage": {"model": model, "reasoningEffort": "medium", "inputTokens": 1000,
                               "cacheReadTokens": 700, "cacheWriteTokens": 100, "outputTokens": 200,
                               "reasoningTokens": 50, "duration": 4000, "cost": cost}}}


def copilot_tool(ts_start, ts_end, call):
    return [{"type": "tool.execution_start", "timestamp": ts_start, "data": {"toolCallId": call}},
            {"type": "tool.execution_complete", "timestamp": ts_end,
             "data": {"toolCallId": call, "result": {"content": SECRET}}}]


def copilot_selected(ts, agent):
    return {"type": "subagent.selected", "timestamp": ts, "data": {"agentName": agent}}


def repository(root, env, name="work"):
    """A git repository with one commit on main; returns its path."""
    repo = os.path.join(root, name)
    os.makedirs(repo)
    git(repo, env, "init", "-q", "-b", "main")
    with open(os.path.join(repo, "README.md"), "w", encoding="utf-8") as f:
        f.write("base\n")
    git(repo, env, "add", "README.md")
    git(repo, env, "commit", "-q", "-m", "base")
    return repo


def read_note(repo, env, ref="agent", commit="HEAD"):
    done = git(repo, env, "notes", "--ref=" + ref, "show", commit, check=False)
    if done.returncode != 0:
        return None
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
