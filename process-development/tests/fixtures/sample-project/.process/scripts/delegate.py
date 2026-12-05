"""Hand a small, bounded task to a local model, so a paid agent doesn't spend its tokens on it. Run through delegate:

  delegate <task> [options] [file ...]       the files (or "-" for stdin) are the input; the script reads them
  delegate --list                            the task kinds and the endpoints this machine can use

Tasks, each a fixed prompt with a fixed output limit:
  summarize      a digest of the input: what it is, the points that matter, anything failing (input over the size
                 limit is split into pieces, each digested, then the digests combined)
  extract        the items --what names ("every CLI flag and its default"), each with file:line where the input has it
  classify       one of --labels a,b,c for the input, then one line saying why
  commit-msg     a commit message for a diff (with no input: the staged diff, `git diff --cached`)
  explain-error  the likely cause of an error or failing test output, and where to look first

Options: --tier <name> (default "local"), --max-chars N (default 24000; summarize splits above it, the others
refuse), --timeout S (per request, default 120), --json (one JSON object: text, endpoint, model, tokens, seconds).

Endpoints come from the machine's ~/.process/machine.json (PROCESS_MACHINE_JSON overrides the path), which the
machine's operator writes (for example Director's "Share endpoints"): {"endpoints": [{"id", "url", "model", "tiers",
"keyFile", "hours": null | {"start": "HH:MM", "end": "HH:MM", "timeZone"}}]}. The first endpoint in file order that
serves the tier, is inside its hours and answers GET /health within 3 seconds is used.

What a local model returns is material for the agent, never finished work: the agent checks it before using it.
Numbers, SHAs, times and quotations in it must be checked against the source.

Every run appends one line to ~/.process/state/usage/<UTC day>.jsonl (PROCESS_STATE_DIR overrides ~/.process/state):
at, task, tier, endpoint, model, promptTokens, outputTokens, seconds, result (ok | not-run | refused | error),
reason, and the caller (harness, session and role from the environment, the repository folder). It never records
the input or the output.

Exit codes: 0 done, the text on stdout; 1 bad arguments; 2 refused (no input, or input over --max-chars for a task
that doesn't split); 4 not run: no endpoint for the tier, none answering, or a request failed or timed out (the
agent does the task itself; stderr says so); 130 interrupted.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

TASKS = {
    "summarize": (
        "You digest material for a software engineer who will act on your digest without reading the original. "
        "Write plain text: one line saying what the input is, then the points that matter as short bullets, then "
        "anything failing, missing or contradictory. Copy names, numbers and paths exactly as they appear; never "
        "invent any. No preamble.", 700),
    "extract": (
        "You extract items from the input exactly as asked. Output one item per line. Copy each value exactly as "
        "it appears; when the input shows where it is (a file path and line), append ' (file:line)'. Output "
        "nothing else. If there are none, output 'none'.", 900),
    "classify": (
        "You classify the input into exactly one of the allowed labels. Output the label alone on the first line, "
        "then one short line saying why. Never output a label that isn't allowed.", 80),
    "commit-msg": (
        "You write a git commit message for the diff. First line: imperative, at most 72 characters, saying what "
        "changes. Then a blank line and up to 5 short lines saying why and what a reviewer should know. No trailers, "
        "no co-author lines, no issue-closing keywords.", 260),
    "explain-error": (
        "You explain a failure to a software engineer. Output: the most likely cause in one or two sentences; then "
        "'Look first:' and the file, test or line to open first, copied exactly from the input; then any second "
        "possibility in one sentence. Never invent paths or names that aren't in the input.", 300),
}
USAGE = "usage: delegate <summarize|extract|classify|commit-msg|explain-error> [options] [file ... | -]"
THINK = re.compile(r"<think>.*?</think>\s*", re.S)


class NotRun(Exception):
    pass


def state_dir():
    return os.environ.get("PROCESS_STATE_DIR") or os.path.expanduser("~/.process/state")


def machine_json():
    p = os.environ.get("PROCESS_MACHINE_JSON") or os.path.expanduser("~/.process/machine.json")
    try:
        with open(p) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"endpoints": []}
    except (OSError, ValueError) as e:
        raise NotRun(f"can't read {p}: {e}")


def hm(s):
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(s or ""))
    if not m:
        raise ValueError(s)
    return int(m.group(1)) * 60 + int(m.group(2))


def in_hours(h, now=None):
    if not h:
        return True
    tz = None
    if ZoneInfo and h.get("timeZone"):
        try:
            tz = ZoneInfo(h["timeZone"])
        except Exception:
            tz = None
    now = now or datetime.now(tz)
    try:
        a, b = hm(h.get("start")), hm(h.get("end"))
    except ValueError:
        return False
    cur = now.hour * 60 + now.minute
    return a <= cur < b if a < b else (cur >= a or cur < b)


def key_of(e):
    p = e.get("keyFile")
    if not p:
        return None
    try:
        with open(os.path.expanduser(p)) as f:
            return f.read().strip() or None
    except OSError:
        return None


def request(e, path, body=None, timeout=3):
    url = e["url"].rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    k = key_of(e)
    if k:
        req.add_header("Authorization", f"Bearer {k}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "{}")


def pick(tier):
    eps = [e for e in machine_json().get("endpoints", []) if tier in (e.get("tiers") or [])]
    if not eps:
        raise NotRun(f"no endpoint serves tier {tier!r} on this machine")
    tried = []
    for e in eps:
        if not str(e.get("url", "")).startswith(("http://", "https://")):
            tried.append(f"{e.get('id')}: not an http(s) URL"); continue
        if not in_hours(e.get("hours")):
            tried.append(f"{e.get('id')}: outside its hours"); continue
        try:
            request(e, "/health", timeout=3)
            return e
        except Exception as x:  # refused, timeout, 503 while loading
            tried.append(f"{e.get('id')}: {type(x).__name__}")
    raise NotRun("no endpoint answering (" + "; ".join(tried) + ")")


def complete(e, system, user, max_tokens, timeout):
    body = {"model": e.get("model"), "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "chat_template_kwargs": {"enable_thinking": False}}
    try:
        r = request(e, "/v1/chat/completions", body, timeout=timeout)
    except urllib.error.HTTPError as x:
        raise NotRun(f"{e.get('id')} answered HTTP {x.code}")
    except Exception as x:
        raise NotRun(f"{e.get('id')}: {type(x).__name__}: {x}")
    try:
        text = r["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise NotRun(f"{e.get('id')} returned no message")
    u = r.get("usage") or {}
    return THINK.sub("", text).strip(), int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)


def read_input(files):
    if not files:
        return None
    parts = []
    for f in files:
        if f == "-":
            parts.append(sys.stdin.read())
        else:
            with open(f, encoding="utf-8", errors="replace") as fh:
                parts.append(f"===== {f} =====\n{fh.read()}" if len(files) > 1 else fh.read())
    return "\n".join(parts)


def caller():
    env = os.environ
    harness = ("claude-code" if env.get("CLAUDECODE") else "codex" if any(k.startswith("CODEX_") for k in env)
               else "copilot-cli" if any(k.startswith("COPILOT_") for k in env) else "unknown")
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        top = ""
    return {"harness": harness, "session": env.get("HC_TERMINAL_ID") or env.get("CLAUDE_CODE_SESSION_ID") or None,
            "role": env.get("PROCESS_ROLE") or "unknown", "folder": top or os.getcwd()}


def log(entry):
    d = os.path.join(state_dir(), "usage")
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{entry['at'][:10]}.jsonl"), "a") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass  # the log never stops the task


def chunks(text, size):
    out, cur = [], []
    n = 0
    for line in text.splitlines(keepends=True):
        while len(line) > size:  # one huge line
            out.append(line[:size]); line = line[size:]
        if n + len(line) > size and cur:
            out.append("".join(cur)); cur, n = [], 0
        cur.append(line); n += len(line)
    if cur:
        out.append("".join(cur))
    return out


def parse(argv):
    o = {"task": None, "tier": "local", "max": 24000, "timeout": 120, "json": False, "what": None, "labels": None, "files": []}
    it = iter(argv)
    for a in it:
        if a in ("--tier", "--max-chars", "--timeout", "--what", "--labels"):
            v = next(it, None)
            if v is None:
                raise SystemExit(1)
            k = {"--tier": "tier", "--max-chars": "max", "--timeout": "timeout", "--what": "what", "--labels": "labels"}[a]
            o[k] = int(v) if k in ("max", "timeout") else v
        elif a == "--json":
            o["json"] = True
        elif a.startswith("--"):
            raise SystemExit(1)
        elif o["task"] is None:
            o["task"] = a
        else:
            o["files"].append(a)
    if o["task"] not in TASKS or o["max"] < 1000 or o["timeout"] < 1:
        raise SystemExit(1)
    if o["task"] == "extract" and not o["what"]:
        raise SystemExit(1)
    if o["task"] == "classify" and not o["labels"]:
        raise SystemExit(1)
    return o


def run(o):
    started = time.time()
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = {"schemaVersion": 1, "at": at, "task": o["task"], "tier": o["tier"], "endpoint": None, "model": None,
             "promptTokens": 0, "outputTokens": 0, "seconds": 0, "result": None, "reason": None, "caller": caller()}
    try:
        text = read_input(o["files"])
        if text is None and o["task"] == "commit-msg":
            text = subprocess.run(["git", "diff", "--cached"], capture_output=True, text=True, timeout=30).stdout
        if not (text or "").strip():
            entry.update(result="refused", reason="no input")
            print("delegate: no input", file=sys.stderr)
            return 2
        if len(text) > o["max"] and o["task"] != "summarize":
            entry.update(result="refused", reason=f"input {len(text)} chars over --max-chars {o['max']}")
            print(f"delegate: the input is {len(text)} characters, over {o['max']}; narrow it, or do this yourself", file=sys.stderr)
            return 2
        system, limit = TASKS[o["task"]]
        if o["task"] == "extract":
            system += f"\nExtract: {o['what']}"
        if o["task"] == "classify":
            system += "\nAllowed labels: " + ", ".join(x.strip() for x in o["labels"].split(",") if x.strip())
        e = pick(o["tier"])
        entry.update(endpoint=e.get("id"), model=e.get("model"))
        pt = ot = 0
        if len(text) > o["max"]:  # summarize only: digest each piece, then combine the digests
            digests = []
            for i, piece in enumerate(chunks(text, o["max"]), 1):
                d, p, q = complete(e, system, f"(part {i})\n{piece}", limit, o["timeout"]); pt += p; ot += q
                digests.append(d)
            out, p, q = complete(e, system, "Combine these digests of consecutive parts of one input into one digest:\n\n"
                                 + "\n\n".join(digests), limit, o["timeout"]); pt += p; ot += q
        else:
            out, pt, ot = complete(e, system, text, limit, o["timeout"])
        if o["task"] == "classify":
            allowed = {x.strip() for x in o["labels"].split(",")}
            first = out.splitlines()[0].strip() if out else ""
            if first not in allowed:
                raise NotRun(f"the model answered {first[:40]!r}, not an allowed label")
        entry.update(result="ok", promptTokens=pt, outputTokens=ot)
        secs = round(time.time() - started, 2)
        if o["json"]:
            print(json.dumps({"text": out, "endpoint": e.get("id"), "model": e.get("model"), "tokens": {"prompt": pt, "output": ot}, "seconds": secs}))
        else:
            print(out)
        print(f"delegate: {e.get('id')} ({e.get('model')}) {pt} in / {ot} out tokens in {secs}s; check it before using it", file=sys.stderr)
        return 0
    except NotRun as x:
        entry.update(result="not-run", reason=str(x))
        print(f"delegate: not run ({x}); do this task yourself", file=sys.stderr)
        return 4
    except OSError as x:
        entry.update(result="error", reason=str(x))
        print(f"delegate: {x}", file=sys.stderr)
        return 1
    finally:
        entry["seconds"] = round(time.time() - started, 2)
        log(entry)


def main(argv):
    if argv == ["--list"]:
        eps = machine_json().get("endpoints", [])
        for name, (_s, limit) in TASKS.items():
            print(f"task {name} (up to {limit} output tokens)")
        for e in eps:
            print(f"endpoint {e.get('id')} {e.get('model')} tiers={','.join(e.get('tiers') or [])} "
                  f"{'always' if not e.get('hours') else e['hours'].get('start') + '-' + e['hours'].get('end')}")
        if not eps:
            print("no endpoints on this machine (no ~/.process/machine.json)")
        return 0
    try:
        o = parse(argv)
    except SystemExit:
        print(USAGE, file=sys.stderr)
        return 1
    except ValueError:
        print(USAGE, file=sys.stderr)
        return 1
    return run(o)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
