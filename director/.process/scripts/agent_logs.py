"""Read coding-agent session logs and write the session ledger. Run through agent-ledger.

Usage: agent-ledger [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--out-dir DIR] [--dry-run] [--json]

Reads, read-only and line by line:
- Claude Code: `projects/*/*.jsonl` and `projects/*/*/subagents/agent-*.jsonl` (with each subagent's `.meta.json`)
  under $CLAUDE_CONFIG_DIR, ~/.claude and every ~/.claude-* folder. Model, effort and usage come from assistant
  entries (one call per message id); active time from `turn_duration` entries; the role from `agent-setting`
  entries or the subagent's agentType. A row's `account` is the config folder the transcript was found under (the
  Claude account that ran it), `~/.claude` or `~/.claude-<name>`; null for Codex and Copilot rows.
- Codex: `sessions/**/*.jsonl` under $CODEX_HOME or ~/.codex. Version, cwd, git and parent from `session_meta`;
  model and effort from `turn_context`; usage from `token_usage_record` (one call per response), else from the
  growth of `token_count`'s `info.total_token_usage`; active time from `task_complete`'s duration; the agent from
  `agent_role` (a spawned thread's, else the session's). A spawned thread's agent_path and agent_nickname are names
  its parent made up, never its agent.
- Copilot CLI: `session-state/*/events.jsonl` under $COPILOT_HOME or ~/.copilot. Context from `session.start` or
  `session.resume`; model, effort, usage, duration and premium requests (`cost`) from `session.usage_record`; tool
  time from `tool.execution_start` and `tool.execution_complete`; the role from `subagent.selected`.

Writes one line per session per UTC day it was active to <out-dir>/<YYYY-MM-DD>.jsonl, replacing each day file of
the window atomically, in the ledger format of the attribution contract. The default out-dir is <state>/ledger,
where <state> is $PROCESS_STATE_DIR or ~/.process/state. Session hints the commit hook wrote under
<state>/session-hints/<harness>/<session>.json (a `role` from PROCESS_ROLE, an `automation`) take precedence over
the logs' agent; a Codex session writes its own with `agent-note declare <agent>` (adapters/codex/declare-agent.md),
and each field a later write doesn't give is kept. Each row's `agent` is the session's effective agent exactly as recorded (only surrounding whitespace
stripped): its hint, else the agent its log records, else, for a session with a parent in the same harness, the
parent's effective agent at any depth; a missing parent or a cycle gives none, and none is `unknown`. `role` is
`agent` folded onto the kit's roles (normalize_role), so both come from one value. Token buckets are disjoint: `input` excludes cached input and cache writes, and `output` excludes
`reasoning`, whatever the harness folds together. `activeSeconds` is the sum of the recorded turn, call and tool
durations; a session-day with none recorded uses the sum of gaps of at most 120 seconds between its events.

Incremental: <out-dir>/.index.json keeps each source's size, mtime and parsed sessions, and an unchanged source is
not read again. An index of another INDEX_VERSION (one an older parser wrote) is discarded, so every source is read. A source last written before --since isn't read. No message, prompt or tool text is copied.

The window defaults to yesterday through today (UTC). --dry-run writes nothing. Prints one summary line, or with
--json the summary as JSON. Exit codes: 0 done; 2 bad arguments.
"""
import calendar
import glob
import json
import os
import platform
import re
import subprocess
import sys
import time

SCHEMA_VERSION = 1
GAP_SECONDS = 120
TIMESTAMP = re.compile(r'"timestamp":"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z?)"')
TYPES = re.compile(r'"type":"([A-Za-z_.-]+)"')
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
REMOTE = re.compile(r"[:/]([^/:\s]+)/([^/\s]+?)(?:\.git)?/?$")
SLUG = re.compile(r"[^/\s:]+/[^/\s:]+")
SESSION_FILE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")
ROLES = ("qa-analyst", "business-analyst", "project-manager", "document-writer", "performance-coach",
         "train-operator", "developer", "architect", "reviewer", "designer")
HARNESSES = ("claude-code", "codex", "copilot-cli")
TOKEN_KEYS = ("input", "cachedInput", "cacheWrite", "output", "reasoning")
USAGE = "usage: agent-ledger [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--out-dir DIR] [--dry-run] [--json]"


class Deadline(Exception):
    """A parse ran past its deadline."""


def epoch(stamp):
    """Seconds since the epoch of an ISO 8601 UTC time such as 2026-11-20T21:04:11.123Z, or None."""
    try:
        whole = calendar.timegm((int(stamp[0:4]), int(stamp[5:7]), int(stamp[8:10]), int(stamp[11:13]),
                                 int(stamp[14:16]), int(stamp[17:19]), 0, 0, 0))
    except (ValueError, TypeError, IndexError):
        return None
    if len(stamp) > 20 and stamp[19] == ".":
        digits = stamp[20:].rstrip("Z")
        if digits.isdigit():
            whole += int(digits) / 10 ** len(digits)
    return whole


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def day_of(seconds):
    return time.strftime("%Y-%m-%d", time.gmtime(seconds))


def agent_name(name):
    """The agent's name exactly as the harness or hint records it, stripped of surrounding whitespace only;
    "unknown" for a missing, non-string or blank name."""
    return name.strip() if isinstance(name, str) and name.strip() else "unknown"


def normalize_role(name):
    """A role name from an agent or agent-file name: a kit role it equals or ends with ("csharp-api-developer" is
    developer, "application_architect" is architect), else the name in lower-case kebab form; "unknown" for none."""
    if not isinstance(name, str) or not name.strip():
        return "unknown"
    text = name.strip().lower().replace("_", "-").replace(" ", "-")
    text = text.rstrip("/").rsplit(":", 1)[-1].rsplit("/", 1)[-1].strip("-")
    if not text:
        return "unknown"
    if text in ROLES:
        return text
    for role in ROLES:
        if text.endswith("-" + role):
            return role
    return text


def zero_tokens():
    return {key: 0 for key in TOKEN_KEYS}


class Session:
    """One agent session's per-day activity, built from one log file."""

    def __init__(self, harness, session):
        self.harness = harness
        self.session = session
        self.version = "unknown"
        self.parent = None
        self.role = None
        self.cwd = None
        self.repo = None
        self.branch = None
        self.account = None
        self.days = {}
        self.first = None
        self.last = None
        self.model = None
        self.effort = None

    def day(self, seconds):
        key = day_of(seconds)
        if key not in self.days:
            self.days[key] = {"started": seconds, "ended": seconds, "gaps": 0.0, "durations": 0.0, "models": {},
                              "tokens": zero_tokens(), "premium": None}
        return self.days[key]

    def event(self, seconds):
        if seconds is None:
            return
        day = self.day(seconds)
        day["started"] = min(day["started"], seconds)
        day["ended"] = max(day["ended"], seconds)
        if self.last is not None and 0 < seconds - self.last <= GAP_SECONDS:
            day["gaps"] += seconds - self.last
        if self.last is None or seconds > self.last:
            self.last = seconds
        if self.first is None or seconds < self.first:
            self.first = seconds

    def duration(self, seconds, length):
        if seconds is not None and isinstance(length, (int, float)) and length > 0:
            self.day(seconds)["durations"] += length

    def call(self, seconds, model, effort, tokens, calls=1):
        if seconds is None:
            return
        day = self.day(seconds)
        key = "%s\t%s" % (model or "unknown", effort or "")
        day["models"][key] = day["models"].get(key, 0) + calls
        for name in TOKEN_KEYS:
            day["tokens"][name] += max(0, int(tokens.get(name) or 0))
        self.model, self.effort = model or self.model, effort or self.effort

    def premium(self, seconds, amount):
        if seconds is not None and isinstance(amount, (int, float)):
            day = self.day(seconds)
            day["premium"] = (day["premium"] or 0) + amount

    def active(self):
        return sum(day["durations"] if day["durations"] > 0 else day["gaps"] for day in self.days.values())

    def to_json(self):
        return {"harness": self.harness, "session": self.session, "version": self.version, "parent": self.parent,
                "role": self.role, "cwd": self.cwd, "repo": self.repo, "branch": self.branch, "account": self.account,
                "days": self.days}


def check(deadline, count):
    if deadline is not None and count % 2000 == 0 and time.monotonic() > deadline:
        raise Deadline()


def loads(line):
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def open_log(path):
    return open(path, encoding="utf-8", errors="replace")


# Claude Code

def claude_tokens(usage):
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
    reasoning = int(details.get("thinking_tokens") or 0)
    return {"input": usage.get("input_tokens") or 0, "cachedInput": usage.get("cache_read_input_tokens") or 0,
            "cacheWrite": usage.get("cache_creation_input_tokens") or 0,
            "output": max(0, int(usage.get("output_tokens") or 0) - reasoning), "reasoning": reasoning}


def parse_claude(path, deadline=None):
    """The Session of one Claude Code transcript (main or subagent)."""
    name = os.path.basename(path)[:-len(".jsonl")]
    subagent = os.path.basename(os.path.dirname(path)) == "subagents"
    session = Session("claude-code", name[len("agent-"):] if subagent and name.startswith("agent-") else name)
    session.account = claude_account(path)
    if subagent:
        session.parent = os.path.basename(os.path.dirname(os.path.dirname(path)))
        try:
            with open(path[:-len(".jsonl")] + ".meta.json", encoding="utf-8") as f:
                meta = json.load(f)
            if isinstance(meta, dict) and isinstance(meta.get("agentType"), str):
                session.role = meta["agentType"]
        except (OSError, ValueError):
            pass
    messages, effort = {}, None
    with open_log(path) as log:
        for count, line in enumerate(log):
            check(deadline, count)
            head = line[:120]
            if '"type":"assistant"' in line or '"type":"api-request"' in head or '"turn_duration"' in line \
                    or '"agent-setting"' in head or (session.cwd is None and '"cwd":"' in line):
                entry = loads(line)
                if entry is None:
                    continue
                seconds = epoch(entry.get("timestamp") or "")
                kind = entry.get("type")
                if session.cwd is None and isinstance(entry.get("cwd"), str):
                    session.cwd = entry["cwd"]
                    session.branch = entry.get("gitBranch") or None
                if isinstance(entry.get("version"), str):
                    session.version = entry["version"]
                if kind == "agent-setting" and isinstance(entry.get("agentSetting"), str) and not subagent:
                    session.role = entry["agentSetting"]
                elif kind == "api-request":
                    config = (entry.get("params") or {}).get("output_config") or {}
                    effort = config.get("effort") or effort
                elif kind == "system" and entry.get("subtype") == "turn_duration":
                    session.duration(seconds, (entry.get("durationMs") or 0) / 1000)
                elif kind == "assistant" and isinstance(entry.get("message"), dict):
                    message = entry["message"]
                    model = message.get("model")
                    if isinstance(model, str) and not model.startswith("<") and seconds is not None:
                        key = message.get("id") or entry.get("uuid") or count
                        messages.pop(key, None)
                        messages[key] = (seconds, model, entry.get("effort") or effort,
                                         claude_tokens(message.get("usage")))
                session.event(seconds)
            else:
                match = TIMESTAMP.search(line)
                if match:
                    session.event(epoch(match.group(1)))
    for seconds, model, call_effort, tokens in messages.values():
        session.call(seconds, model, call_effort, tokens)
    return session


# Codex

def codex_tokens(usage):
    usage = usage if isinstance(usage, dict) else {}
    cached = int(usage.get("cached_input_tokens") or 0)
    written = int(usage.get("cache_write_input_tokens") or 0)
    reasoning = int(usage.get("reasoning_output_tokens") or 0)
    return {"input": max(0, int(usage.get("input_tokens") or 0) - cached - written), "cachedInput": cached,
            "cacheWrite": written, "output": max(0, int(usage.get("output_tokens") or 0) - reasoning),
            "reasoning": reasoning}


RAW_CODEX = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
             "reasoning_output_tokens")


def parse_codex(path, deadline=None):
    """The Session of one Codex rollout file."""
    session = Session("codex", None)
    model = effort = None
    records, counts, responses, previous = [], [], set(), None
    with open_log(path) as log:
        for count, line in enumerate(log):
            check(deadline, count)
            head = line[:240]
            match = TIMESTAMP.search(head)
            seconds = epoch(match.group(1)) if match else None
            kinds = TYPES.findall(head)[:2]
            outer = kinds[0] if kinds else None
            inner = kinds[1] if len(kinds) > 1 else None
            session.event(seconds)
            if outer in ("session_meta", "turn_context", "token_usage_record") or (
                    outer == "event_msg" and inner in ("token_count", "task_complete")):
                entry = loads(line)
                if entry is None or not isinstance(entry.get("payload"), dict):
                    continue
                payload = entry["payload"]
                if outer == "session_meta":
                    codex_meta(session, payload)
                elif outer == "turn_context":
                    model = payload.get("model") or model
                    effort = payload.get("effort") or effort
                    session.model, session.effort = model, effort
                elif outer == "token_usage_record":
                    key = payload.get("response_id") or count
                    if key not in responses:
                        responses.add(key)
                        records.append((seconds, model, effort, codex_tokens(payload.get("usage"))))
                elif inner == "token_count":
                    info = payload.get("info") if isinstance(payload.get("info"), dict) else None
                    total = info.get("total_token_usage") if info else None
                    if not isinstance(total, dict):
                        continue
                    if previous is None:
                        delta = {key: total.get(key) or 0 for key in RAW_CODEX}
                    else:
                        delta = {key: (total.get(key) or 0) - (previous.get(key) or 0) for key in RAW_CODEX}
                        if any(value < 0 for value in delta.values()):
                            delta = info.get("last_token_usage") or {}
                    previous = total
                    if any((delta.get(key) or 0) > 0 for key in RAW_CODEX):
                        counts.append((seconds, model, effort, codex_tokens(delta)))
                elif inner == "task_complete":
                    session.duration(seconds, (payload.get("duration_ms") or 0) / 1000)
    for seconds, call_model, call_effort, tokens in (records or counts):
        session.call(seconds, call_model, call_effort, tokens)
    if session.session is None:
        found = SESSION_FILE.search(path)
        session.session = found.group(1) if found else os.path.basename(path)
    return session


def codex_meta(session, payload):
    session.session = payload.get("id") or session.session
    session.version = payload.get("cli_version") or session.version
    session.cwd = payload.get("cwd") or session.cwd
    git = payload.get("git") if isinstance(payload.get("git"), dict) else {}
    session.branch = git.get("branch") or session.branch
    session.repo = git.get("repository_url") or session.repo
    source = payload.get("source")
    spawn = ((source.get("subagent") or {}).get("thread_spawn") or {}) if isinstance(source, dict) else {}
    if not isinstance(spawn, dict):
        spawn = {}
    session.parent = spawn.get("parent_thread_id") or payload.get("parent_thread_id") or session.parent
    role = spawn.get("agent_role") or payload.get("agent_role")
    if isinstance(role, str) and role.strip():
        session.role = role


# Copilot CLI

def copilot_tokens(usage):
    cached = int(usage.get("cacheReadTokens") or 0)
    written = int(usage.get("cacheWriteTokens") or 0)
    reasoning = int(usage.get("reasoningTokens") or 0)
    return {"input": max(0, int(usage.get("inputTokens") or 0) - cached - written), "cachedInput": cached,
            "cacheWrite": written, "output": max(0, int(usage.get("outputTokens") or 0) - reasoning),
            "reasoning": reasoning}


def parse_copilot(path, deadline=None):
    """The Session of one Copilot CLI events.jsonl."""
    session = Session("copilot-cli", os.path.basename(os.path.dirname(path)))
    started = {}
    with open_log(path) as log:
        for count, line in enumerate(log):
            check(deadline, count)
            entry = loads(line)
            if entry is None:
                continue
            seconds = epoch(entry.get("timestamp") or "")
            session.event(seconds)
            kind = entry.get("type")
            data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
            if kind in ("session.start", "session.resume"):
                session.session = data.get("sessionId") or session.session
                session.version = data.get("copilotVersion") or session.version
                context = data.get("context") if isinstance(data.get("context"), dict) else {}
                session.cwd = context.get("cwd") or session.cwd
                session.repo = context.get("repository") or session.repo
                session.branch = context.get("branch") or session.branch
            elif kind == "session.model_change":
                session.model = data.get("newModel") or session.model
                session.effort = data.get("reasoningEffort") or session.effort
            elif kind == "session.usage_record" and isinstance(data.get("usage"), dict):
                usage = data["usage"]
                session.call(seconds, usage.get("model"), usage.get("reasoningEffort"), copilot_tokens(usage))
                session.duration(seconds, (usage.get("duration") or 0) / 1000)
                session.premium(seconds, usage.get("cost"))
            elif kind == "tool.execution_start" and data.get("toolCallId"):
                started[data["toolCallId"]] = seconds
            elif kind == "tool.execution_complete" and data.get("toolCallId") in started:
                begun = started.pop(data["toolCallId"])
                if begun is not None and seconds is not None:
                    session.duration(seconds, seconds - begun)
            elif kind == "subagent.selected" and isinstance(data.get("agentName"), str):
                session.role = data["agentName"]
    return session


PARSERS = {"claude-code": parse_claude, "codex": parse_codex, "copilot-cli": parse_copilot}


# Sources

def home(*parts):
    return os.path.join(os.path.expanduser("~"), *parts)


def claude_dirs():
    """Every Claude Code configuration folder with transcripts, each once."""
    found = []
    for folder in [os.environ.get("CLAUDE_CONFIG_DIR") or "", home(".claude")] + sorted(glob.glob(home(".claude-*"))):
        if folder and os.path.isdir(os.path.join(folder, "projects")):
            real = os.path.realpath(folder)
            if real not in found:
                found.append(real)
    return found


def claude_account(path):
    """The Claude config folder a transcript sits under (the folder holding its `projects` folder), as `~/...` when it
    is beneath the home folder, else absolute; None when the path is not under a `projects` folder."""
    folder = os.path.dirname(path)
    while folder and os.path.basename(folder) != "projects":
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent
    if not folder:
        return None
    config = os.path.realpath(os.path.dirname(folder))
    user = os.path.realpath(home())
    if config == user or not config.startswith(user + os.sep):
        return config
    return "~" + config[len(user):]


def codex_dir():
    return os.path.join(os.environ.get("CODEX_HOME") or home(".codex"), "sessions")


def copilot_dir():
    return os.path.join(os.environ.get("COPILOT_HOME") or home(".copilot"), "session-state")


def sources():
    """[(harness, path)] of every log file."""
    found = []
    for folder in claude_dirs():
        projects = os.path.join(folder, "projects")
        found += [("claude-code", p) for p in glob.glob(os.path.join(projects, "*", "*.jsonl"))]
        found += [("claude-code", p) for p in glob.glob(os.path.join(projects, "*", "*", "subagents", "agent-*.jsonl"))]
    for root, _, files in os.walk(codex_dir()):
        found += [("codex", os.path.join(root, name)) for name in files if name.endswith(".jsonl")]
    found += [("copilot-cli", p) for p in glob.glob(os.path.join(copilot_dir(), "*", "events.jsonl"))]
    return sorted(found)


def state_dir():
    return os.environ.get("PROCESS_STATE_DIR") or home(".process", "state")


SESSION_ID = re.compile(r"[A-Za-z0-9_-]+")


def hint_path(harness, session):
    """The one place a session id becomes a path: ValueError for an id that isn't a plain session id (letters,
    digits, `_` and `-`: no separator, dot, NUL, space or empty id, and no non-string), so no id can name a file
    outside the hints folder."""
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        raise ValueError("not a plain session id: %r" % (session,))
    return os.path.join(state_dir(), "session-hints", harness, "%s.json" % session)


def hint(harness, session):
    """The commit hook's {role, automation} for a session, or {} (also for an id that can't name a hint)."""
    try:
        with open(hint_path(harness, session), encoding="utf-8") as f:
            value = json.load(f)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def merge_hint(existing, new, keep=()):
    """A hint file's content after `new`'s fields are written over `existing`'s: a field `new` doesn't give (None or
    empty) keeps its old value, so a later `automation` never erases a declared `role`; a field named in
    `keep` that `existing` already holds is never replaced, so a later `PROCESS_ROLE` can't overwrite a declared
    agent."""
    old = existing if isinstance(existing, dict) else {}
    merged = {**old, **{key: value for key, value in new.items() if value}}
    return {**merged, **{key: old[key] for key in keep if old.get(key)}}


def update_hint(harness, session, new, keep=()):
    """Write `new`'s fields into the session's hint file, keeping the fields it already holds (and never replacing
    those named in `keep`); nothing is written when `new` gives none. ValueError (nothing written) for an id that
    isn't a plain session id; OSError for a failed write."""
    if not any(new.values()):
        return
    path = hint_path(harness, session)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_atomic(path, json.dumps(merge_hint(hint(harness, session), new, keep)) + "\n")


def codex_agents(path=None):
    """The names on project.json's `codex.agents` list, the one list of Codex agents the kit keeps, from
    `path` or the project.json beside this script's folder; [] when the file or the list is missing, so no agent
    can be declared."""
    if path is None and os.environ.get("PROCESS_PROJECT_ROOT"):
        root = os.environ["PROCESS_PROJECT_ROOT"]
        if not os.path.isabs(root):
            raise ValueError("PROCESS_PROJECT_ROOT must be an absolute checkout path")
        path = os.path.join(root, ".process", "project.json")
    path = path or os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "project.json")
    try:
        with open(path, encoding="utf-8") as f:
            listed = json.load(f)["codex"]["agents"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if isinstance(listed, (dict, list)) and all(isinstance(role, str) and role for role in listed):
        return list(listed)
    return []


REPOS = {}


def repo_slug(value, cwd):
    """owner/name from a remote URL or slug, else from the git remote of the nearest existing folder of cwd."""
    if isinstance(value, str) and value:
        if SLUG.fullmatch(value):
            return value
        match = REMOTE.search(value)
        if match:
            return "%s/%s" % (match.group(1), match.group(2))
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        return None
    folder = cwd
    while folder != "/" and not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    if folder in REPOS:
        return REPOS[folder]
    slug = None
    if folder not in ("/", os.path.expanduser("~")):
        try:
            done = subprocess.run(["git", "-C", folder, "config", "--get", "remote.origin.url"],
                                  capture_output=True, text=True, timeout=5)
            match = REMOTE.search(done.stdout.strip()) if done.returncode == 0 else None
            slug = "%s/%s" % (match.group(1), match.group(2)) if match else None
        except (OSError, subprocess.SubprocessError):
            slug = None
    REPOS[folder] = slug
    return slug


def machine():
    return (platform.node().split(".")[0] or "unknown").lower()


def copy(value):
    return json.loads(json.dumps(value))


def merge_sessions(parsed):
    """{(harness, session): merged session json} from session jsons of many sources."""
    merged = {}
    for item in parsed:
        key = (item["harness"], item["session"])
        if key not in merged:
            merged[key] = copy(item)
            continue
        into = merged[key]
        for field in ("parent", "role", "cwd", "repo", "branch", "account"):
            into[field] = into.get(field) or item.get(field)
        if into["version"] == "unknown":
            into["version"] = item["version"]
        for name, day in item["days"].items():
            if name not in into["days"]:
                into["days"][name] = copy(day)
                continue
            target = into["days"][name]
            target["started"] = min(target["started"], day["started"])
            target["ended"] = max(target["ended"], day["ended"])
            target["gaps"] += day["gaps"]
            target["durations"] += day["durations"]
            for model, calls in day["models"].items():
                target["models"][model] = target["models"].get(model, 0) + calls
            for token in TOKEN_KEYS:
                target["tokens"][token] += day["tokens"][token]
            if day["premium"] is not None:
                target["premium"] = (target["premium"] or 0) + day["premium"]
    return merged


def effective_agent(key, merged, seen=()):
    """The agent session `key` ran as. A spawned Codex session (one with a parent): the agent_role it was spawned with,
    else its parent's effective agent (`unknown` for a parent that has none), and only when the parent is missing or
    in a cycle its own hint (its own hint never beats its parent). Any other session: its hint's role, else its recorded agent, else its parent's
    effective agent in the same harness, to any depth; None for a missing parent or a cycle."""
    if key in seen or key not in merged:
        return None
    item = merged[key]
    recorded = isinstance(item["role"], str) and item["role"].strip()
    own = hint(*key).get("role")
    own = own if isinstance(own, str) and own.strip() else None
    parent_key = (key[0], item["parent"])
    parent = effective_agent(parent_key, merged, (*seen, key)) if item["parent"] else None
    if key[0] == "codex" and item["parent"]:
        if recorded:
            return item["role"]
        # A parent that exists, with no agent of its own, is `unknown` and so is its role-less child; the child's own
        # hint is for a parent that is missing or in a cycle.
        return parent if parent_key in merged and parent_key not in (*seen, key) else own
    return own or (item["role"] if recorded else None) or parent


def rows(merged, since, until):
    """The ledger rows of the window, sorted by day, harness and session."""
    host, out = machine(), []
    for (harness, session), item in merged.items():
        hints = hint(harness, session)
        role = effective_agent((harness, session), merged)
        for name, day in item["days"].items():
            if not since <= name <= until:
                continue
            models = []
            for key, calls in sorted(day["models"].items(), key=lambda pair: (-pair[1], pair[0])):
                model, _, effort = key.partition("\t")
                models.append({"model": model, "effort": effort or None, "calls": calls})
            active = day["durations"] if day["durations"] > 0 else day["gaps"]
            out.append({
                "schemaVersion": SCHEMA_VERSION, "day": name, "machine": host, "harness": harness,
                "harnessVersion": item["version"] or "unknown", "session": session,
                "parentSession": item["parent"], "agent": agent_name(role), "role": normalize_role(role),
                "automation": hints.get("automation") if isinstance(hints.get("automation"), str) else None,
                "cwd": item["cwd"], "repo": repo_slug(item["repo"], item["cwd"]), "branch": item["branch"],
                "account": item.get("account"),
                "models": models, "started": iso(day["started"]), "ended": iso(day["ended"]),
                "wallSeconds": int(round(day["ended"] - day["started"])), "activeSeconds": int(round(active)),
                "tokens": dict(day["tokens"]),
                "cost": {"premiumRequests": None if day["premium"] is None else round(day["premium"], 4),
                         "credits": None}})
    out.sort(key=lambda row: (row["day"], row["harness"], row["session"]))
    return out


def write_atomic(path, text):
    temporary = "%s.%d.tmp" % (path, os.getpid())
    with open(temporary, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(temporary, path)


# The parsed sessions the index caches depend on the parsers: raise this whenever a parser changes what it records,
# so an index an older parser wrote is discarded and every source is read again (2: the parser stopped reading Codex's
# made-up agent_path as the role; 3: a Claude session records the config folder its transcript came from).
INDEX_VERSION = 3


def load_index(path):
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
        return value.get("sources", {}) if isinstance(value, dict) and value.get("version") == INDEX_VERSION else {}
    except (OSError, ValueError):
        return {}


def collect(since, out_dir, use_index=True):
    """(merged sessions, {parsed, reused, skipped, unreadable}, new index sources)."""
    index = load_index(os.path.join(out_dir, ".index.json")) if use_index else {}
    floor = epoch(since + "T00:00:00Z")
    parsed, counts, kept = [], {"parsed": 0, "reused": 0, "skipped": 0, "unreadable": 0}, {}
    for harness, path in sources():
        try:
            info = os.stat(path)
        except OSError:
            counts["unreadable"] += 1
            continue
        cached = index.get(path)
        if cached and cached.get("size") == info.st_size and cached.get("mtime") == info.st_mtime_ns:
            parsed += cached["sessions"]
            kept[path] = cached
            counts["reused"] += 1
            continue
        if info.st_mtime < floor:
            counts["skipped"] += 1
            continue
        try:
            session = PARSERS[harness](path).to_json()
        except OSError:
            counts["unreadable"] += 1
            continue
        entry = {"size": info.st_size, "mtime": info.st_mtime_ns, "sessions": [session] if session["days"] else []}
        kept[path] = entry
        parsed += entry["sessions"]
        counts["parsed"] += 1
    return merge_sessions(parsed), counts, kept


def summary(found, counts, seconds, out_dir, written):
    harnesses = {}
    for row in found:
        item = harnesses.setdefault(row["harness"], {"sessions": set(), "rows": 0, "activeSeconds": 0,
                                                    "wallSeconds": 0, "tokens": zero_tokens(), "models": {}})
        item["sessions"].add(row["session"])
        item["rows"] += 1
        item["activeSeconds"] += row["activeSeconds"]
        item["wallSeconds"] += row["wallSeconds"]
        for key in TOKEN_KEYS:
            item["tokens"][key] += row["tokens"][key]
        for model in row["models"]:
            item["models"][model["model"]] = item["models"].get(model["model"], 0) + model["calls"]
    for item in harnesses.values():
        item["sessions"] = len(item["sessions"])
        item["topModels"] = [{"model": m, "calls": c} for m, c in
                             sorted(item.pop("models").items(), key=lambda pair: -pair[1])[:5]]
    return {"outDir": out_dir, "written": written, "rows": len(found), "harnesses": harnesses,
            "sources": counts, "runtimeSeconds": round(seconds, 2)}


def arguments(argv):
    options, flags, rest = {}, set(), list(argv)
    while rest:
        item = rest.pop(0)
        if item in ("--dry-run", "--json") and item not in flags:
            flags.add(item)
        elif item in ("--since", "--until", "--out-dir") and rest and item not in options and rest[0]:
            options[item] = rest.pop(0)
        else:
            raise ValueError(USAGE)
    since = options.get("--since", day_of(time.time() - 86400))
    until = options.get("--until", day_of(time.time()))
    for value in (since, until):
        if not DAY.fullmatch(value) or epoch(value + "T00:00:00Z") is None or day_of(epoch(value + "T00:00:00Z")) != value:
            raise ValueError(USAGE)
    if since > until:
        raise ValueError(USAGE)
    out_dir = options.get("--out-dir") or os.path.join(state_dir(), "ledger")
    return since, until, os.path.abspath(out_dir), "--dry-run" in flags, "--json" in flags


def write(out_dir, found, since, until, index):
    """Rewrite each day file of the window that has rows or already exists, then the index; the days written."""
    os.makedirs(out_dir, exist_ok=True)
    by_day = {}
    for row in found:
        by_day.setdefault(row["day"], []).append(row)
    existing = {name[:-len(".jsonl")] for name in os.listdir(out_dir) if name.endswith(".jsonl")}
    days = sorted(set(by_day) | {d for d in existing if DAY.fullmatch(d) and since <= d <= until})
    for name in days:
        write_atomic(os.path.join(out_dir, name + ".jsonl"),
                     "".join(json.dumps(row) + "\n" for row in by_day.get(name, [])))
    write_atomic(os.path.join(out_dir, ".index.json"), json.dumps({"version": INDEX_VERSION, "sources": index}))
    return days


def main(argv):
    try:
        since, until, out_dir, dry_run, as_json = arguments(argv)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    begun = time.monotonic()
    merged, counts, index = collect(since, out_dir, use_index=not dry_run)
    found = rows(merged, since, until)
    written = [] if dry_run else write(out_dir, found, since, until, index)
    result = summary(found, counts, time.monotonic() - begun, out_dir, written)
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        per = ", ".join("%s %d" % (name, result["harnesses"][name]["sessions"])
                        for name in HARNESSES if name in result["harnesses"])
        print("agent-ledger: %d rows (sessions: %s), %s through %s, %s (%.1f s)"
              % (len(found), per or "none", since, until, "dry run, nothing written" if dry_run
                 else "%d day files in %s" % (len(written), out_dir), result["runtimeSeconds"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
