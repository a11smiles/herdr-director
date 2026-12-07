"""Measure what each scheduled Codex loop costs, from Codex's session logs. Run through loop-usage. Read-only.

Usage: loop-usage [--since YYYY-MM-DD] [--until YYYY-MM-DD]

Reads every ~/.codex/sessions/**/*.jsonl (HOME decides the folder), opening each file for reading only. A session
belongs to a loop when its first record's cwd matches a pattern of the "loops" key of ../../../project.json: a list of
{"scheduler": <name>, "cwd": <regular expression with a group named loop>}. A pattern is searched in the cwd, never
anchored at its end, and a loop's name is what the group captures, in lower case. A session that matches no pattern
is ignored. --since and --until are dates, both included, compared with the UTC date of the session's first record
(an offset in its timestamp is applied); --since later than --until is a usage error.

Per loop and scheduler it prints one block:

    loop <name> (<scheduler>): <n> runs, <k> without token records
      average wall minutes: <duration_ms of each task_complete record, summed per run>
      average model calls per run: <token_usage_record lines per run, one per response_id (a record with none counts
        by its line); a session with none uses its token_count events (the growth of their cumulative usage, as agent_logs.py does), never both>
      average tool calls per run: <function_call and custom_tool_call lines per run>
      input tokens: <total> (cached <total>, uncached <total>)
      output tokens: <total>
      first model call context: average <input tokens of each run's first model call>
      peak context: average <each run's largest input tokens>, maximum <the largest of all>
      files into context (characters):
        <rank>. <path> <total> (alone <n> in <k> calls, with other files <m> in <j> calls)   (at most 15, by total)

A run with no token records counts in the runs and is left out of every average and total. A figure that no record
supports prints n/a; nothing is estimated. A file's "alone" figure is the characters of the output of the tool calls
whose commands name that file only; "with other files" is the whole output of the calls that name it and others, so
a call naming three files adds its full output to each (an upper bound for each, never shared out); the total is the
sum. A call's commands are every cmd value of its input (a call may hold several), in each quote style Codex
writes (double, single or backtick, with backslash escapes); an input with no cmd value is read whole. A call naming no file adds
nothing. A path prints relative to the session's cwd, as ~/ under the home folder, as <tmp>/ under a temporary
folder (/tmp, /private/tmp, /var/folders), as <private>/ under any other folder of /private and as <home>/ under
another user's home (/Users/<user>/ or /home/<user>/), so no local prefix is printed. A malformed line, a file with no line
and a token record with a value that isn't a number are skipped and counted on one stderr line.

Exit codes: 0 done (also when project.json has no loops key, which prints one line); 1 no ~/.codex/sessions folder;
2 bad arguments (a date, a repeated flag, --since after --until), an unreadable project.json or an invalid loops key.
"""
import collections
import datetime
import glob
import json
import os
import re
import runpy
import sys

USAGE = "usage: loop-usage [--since YYYY-MM-DD] [--until YYYY-MM-DD]"
PROJECT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "project.json")
TOP_FILES = 15
EXTENSIONS = "md|json|jsonl|py|sh|cs|csproj|sln|ts|tsx|js|mjs|sql|yml|yaml|txt|toml|log"
FILE = re.compile(r"(?<![\w@./~-])(?:~/|/)?(?:[\w@.-]+/)*[\w@-][\w@.-]*\.(?:%s)(?![\w@-])" % EXTENSIONS)
# A cmd value in each quote style Codex writes: double (group 1), single (2) or a backtick (3), with backslash escapes.
COMMAND = re.compile(r'cmd\s*:\s*(?:"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'|`((?:[^`\\]|\\.)*)`)', re.DOTALL)
ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}


class UsageError(Exception):
    """Bad arguments or project.json: one line, exit 2."""


class Run:
    def __init__(self, cwd):
        self.cwd = cwd
        self.calls = []          # (input, cached, output) of each model call, from token_usage_record lines
        self.responses = set()   # response ids (or line numbers, for records with none) already counted in calls
        self.counted = []        # the same, from the growth of token_count events: used only when calls is empty
        self.previous = None     # the last token_count event's cumulative usage
        self.tool_calls = 0
        self.duration_ms = None
        # file -> [characters of calls naming only it, those calls, characters of calls naming it and others, those calls]
        self.files = collections.defaultdict(lambda: [0, 0, 0, 0])


def parse_date(text):
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise UsageError(USAGE)


def parse_arguments(arguments):
    bounds = {"--since": None, "--until": None}
    items = list(arguments)
    while items:
        flag = items.pop(0)
        if flag not in bounds or not items or bounds[flag] is not None:
            raise UsageError(USAGE)
        bounds[flag] = parse_date(items.pop(0))
    if bounds["--since"] and bounds["--until"] and bounds["--since"] > bounds["--until"]:
        raise UsageError(USAGE)
    return bounds["--since"], bounds["--until"]


def read_loops():
    """The loops key as [(scheduler, compiled pattern)], or None when project.json has no such key."""
    try:
        project = os.environ.get("PROCESS_PROJECT_ROOT")
        if project is not None and not os.path.isabs(project):
            raise UsageError("PROCESS_PROJECT_ROOT must name an absolute checkout")
        config = os.path.join(project, ".process", "project.json") if project else PROJECT_FILE
        kit = os.path.dirname(os.path.normpath(PROJECT_FILE))
        shared = os.path.join(kit, "runtime", "settings.py")
        if not project and os.path.isfile(shared):
            selector = runpy.run_path(os.path.join(kit, "scripts", "train_project.py"))
            config = selector["project_file"]()
        with open(config, encoding="utf-8") as f:
            project = json.load(f)
        if os.path.isfile(shared):
            project = runpy.run_path(shared)["project_settings"](project)
    except (OSError, ValueError) as error:
        raise UsageError("loop-usage: can't read project.json: %s" % error)
    if "loops" not in project:
        return None
    loops = project["loops"]
    problem = UsageError("loop-usage: loops must be a list of {scheduler, cwd} with a group named loop in cwd")
    if not isinstance(loops, list) or not loops:
        raise problem
    patterns = []
    for entry in loops:
        if not (isinstance(entry, dict) and set(entry) == {"scheduler", "cwd"}
                and isinstance(entry["scheduler"], str) and isinstance(entry["cwd"], str)):
            raise problem
        try:
            pattern = re.compile(entry["cwd"], re.IGNORECASE)
        except re.error:
            raise problem
        if "loop" not in pattern.groupindex:
            raise problem
        patterns.append((entry["scheduler"], pattern))
    return patterns


def match_loop(cwd, patterns):
    for scheduler, pattern in patterns:
        found = pattern.search(cwd)
        if found:
            return found.group("loop").lower(), scheduler
    return None


def session_date(stamp):
    """The UTC date of an ISO timestamp (a Z or an offset; none counts as UTC), or None when it can't be read."""
    try:
        text = stamp.strip()
        moment = datetime.datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except (AttributeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.astimezone(datetime.timezone.utc).date()


def command_value(body, double):
    """The text of one cmd value from between its quotes: JSON escapes for a double-quoted one, else a backslash
    makes the next character literal (\\n and \\t are the controls)."""
    if double:
        try:
            return json.loads('"' + body + '"')
        except ValueError:
            pass
    return re.sub(r"\\(.)", lambda found: ESCAPES.get(found.group(1), found.group(1)), body, flags=re.DOTALL)


def command_text(payload):
    """The command a tool call runs, when the record shows it; else all of the call's text."""
    text = payload.get("input") if isinstance(payload.get("input"), str) else payload.get("arguments", "")
    if not isinstance(text, str):
        return ""
    found = list(COMMAND.finditer(text))
    if found:  # a call's input may hold several exec_command calls: every cmd value counts, in any quote style
        return "\n".join(command_value(match.group(match.lastindex), match.lastindex == 1) for match in found)
    try:
        arguments = json.loads(text)
    except ValueError:
        return text
    if isinstance(arguments, dict):
        for key in ("cmd", "command"):
            if isinstance(arguments.get(key), str):
                return arguments[key]
    return text


def relative_name(path, cwd, home):
    """The path as printed: relative to the session's cwd, ~/ for a path under the home folder, <tmp>/ for a
    temporary folder, <home>/ for another user's home, else as written (no local prefix is ever printed)."""
    if path.startswith("./"):
        path = path[2:]
    prefix = cwd.rstrip("/") + "/"
    if path.startswith(prefix):
        return path[len(prefix):]
    if home and path.startswith(home.rstrip("/") + "/"):
        return "~/" + path[len(home.rstrip("/")) + 1:]
    for folder in ("/private/tmp/", "/tmp/", "/private/var/folders/", "/var/folders/"):
        if path.startswith(folder):
            return "<tmp>/" + path[len(folder):]
    if path.startswith("/private/"):
        return "<private>/" + path[len("/private/"):]
    parts = path.split("/", 3)
    if (path.startswith("/Users/") or path.startswith("/home/")) and len(parts) == 4:
        return "<home>/" + parts[3]
    return path


def output_size(payload):
    output = payload.get("output")
    if isinstance(output, str):
        return len(output)
    if isinstance(output, list):
        return sum(len(part.get("text", "")) for part in output if isinstance(part, dict)
                   and isinstance(part.get("text"), str))
    return 0


def count_call(run, info):
    """The (input, cached, output) of the model call that a token_count event's cumulative usage adds, or None.

    The rule of agent_logs.py (parse_codex, the token_count branch): the growth of info.total_token_usage since the
    previous event (the first event counts its whole total); when any figure shrank, info.last_token_usage; an event
    that adds nothing is no call. It is repeated here, not imported: parse_codex returns only per-day sums in a Session,
    and this script needs each call's input (the first and the peak context)."""
    total = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(total, dict):
        return None
    keys = ("input_tokens", "cached_input_tokens", "output_tokens")
    previous = run.previous
    delta = {key: int(total.get(key) or 0) - (int(previous.get(key) or 0) if previous else 0) for key in keys}
    if any(value < 0 for value in delta.values()):
        delta = info.get("last_token_usage") or {}
    run.previous = total
    figures = tuple(int(delta.get(key) or 0) for key in keys)
    return figures if any(value > 0 for value in figures) else None


def read_session(path, patterns, since, until, home):
    """(loop, scheduler, Run, malformed lines) for a session in range that matches a pattern; else None plus the
    malformed count."""
    malformed = 0
    named = None
    run = None
    pending = {}  # call_id -> the files its command names
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for number, line in enumerate(f):
            try:
                record = json.loads(line)
                payload = record["payload"]
                kind = record["type"]
                if not isinstance(payload, dict):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                if line.strip():
                    malformed += 1
                if number == 0:
                    return None, malformed
                continue
            if number == 0:
                cwd = payload.get("cwd") if kind == "session_meta" else None
                day = session_date(record.get("timestamp"))
                if not isinstance(cwd, str) or day is None:
                    return None, malformed
                named = match_loop(cwd, patterns)
                if named is None or (since and day < since) or (until and day > until):
                    return None, malformed
                run = Run(cwd)
                continue
            kind_of_item = payload.get("type")
            if kind == "token_usage_record":
                usage = payload.get("usage")
                if isinstance(usage, dict):
                    try:
                        call = tuple(int(usage.get(k) or 0)
                                     for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
                    except (TypeError, ValueError):
                        malformed += 1
                    else:
                        # one model call per response id; a record with no id is its own call, keyed by its line
                        key = payload.get("response_id") or number
                        if key not in run.responses:
                            run.responses.add(key)
                            run.calls.append(call)
            elif kind == "event_msg" and kind_of_item == "token_count":
                try:
                    call = count_call(run, payload.get("info"))
                except (TypeError, ValueError):
                    malformed += 1
                else:
                    if call:
                        run.counted.append(call)
            elif kind == "event_msg" and kind_of_item == "task_complete":
                if isinstance(payload.get("duration_ms"), (int, float)):
                    run.duration_ms = (run.duration_ms or 0) + payload["duration_ms"]
            elif kind == "response_item" and kind_of_item in ("function_call", "custom_tool_call"):
                run.tool_calls += 1
                names = {relative_name(match.group(0), run.cwd, home) for match in FILE.finditer(command_text(payload))}
                pending[payload.get("call_id")] = names
            elif kind == "response_item" and kind_of_item in ("function_call_output", "custom_tool_call_output"):
                names = pending.pop(payload.get("call_id"), set())
                size = output_size(payload)
                for name in names:
                    figures = run.files[name]
                    offset = 0 if len(names) == 1 else 2
                    figures[offset] += size
                    figures[offset + 1] += 1
    if run is None:  # a file with no line at all
        return None, malformed + 1
    if not run.calls:  # a session with no token_usage_record is measured from its token_count events, never both
        run.calls = run.counted
    return (named + (run,)), malformed


def average(values):
    return "%.1f" % (sum(values) / len(values)) if values else "n/a"


def block(loop, scheduler, runs):
    measured = [run for run in runs if run.calls]
    lines = ["loop %s (%s): %d runs, %d without token records" % (loop, scheduler, len(runs), len(runs) - len(measured))]
    walls = [run.duration_ms / 60000.0 for run in measured if run.duration_ms is not None]
    lines.append("  average wall minutes: " + average(walls))
    lines.append("  average model calls per run: " + average([len(run.calls) for run in measured]))
    lines.append("  average tool calls per run: " + average([run.tool_calls for run in measured]))
    if measured:
        every = [call for run in measured for call in run.calls]
        total = sum(call[0] for call in every)
        cached = sum(call[1] for call in every)
        lines.append("  input tokens: %d (cached %d, uncached %d)" % (total, cached, total - cached))
        lines.append("  output tokens: %d" % sum(call[2] for call in every))
        firsts = [run.calls[0][0] for run in measured]
        peaks = [max(call[0] for call in run.calls) for run in measured]
        lines.append("  first model call context: average %s" % average(firsts).replace(".0", ""))
        lines.append("  peak context: average %s, maximum %d" % (average(peaks).replace(".0", ""), max(peaks)))
    else:
        lines += ["  input tokens: n/a", "  output tokens: n/a", "  first model call context: n/a",
                  "  peak context: n/a"]
    files = collections.defaultdict(lambda: [0, 0, 0, 0])
    for run in runs:
        for name, figures in run.files.items():
            files[name] = [total + figure for total, figure in zip(files[name], figures)]
    lines.append("  files into context (characters):")
    ranked = sorted(files.items(), key=lambda item: (-(item[1][0] + item[1][2]), item[0]))[:TOP_FILES]
    lines += ["    %d. %s %d (alone %d in %d calls, with other files %d in %d calls)"
              % ((rank, name, figures[0] + figures[2]) + tuple(figures))
              for rank, (name, figures) in enumerate(ranked, 1)] or ["    none"]
    return "\n".join(lines) + "\n"


def main(arguments):
    since, until = parse_arguments(arguments)
    patterns = read_loops()
    if patterns is None:
        print("loop-usage: project.json has no loops key; nothing to measure")
        return 0
    home = os.path.expanduser("~")
    folder = os.path.join(home, ".codex", "sessions")
    if not os.path.isdir(folder):
        sys.stderr.write("loop-usage: no session folder at ~/.codex/sessions\n")
        return 1
    paths = sorted(glob.glob(os.path.join(folder, "**", "*.jsonl"), recursive=True))
    groups = collections.defaultdict(list)
    malformed = 0
    for path in paths:
        try:
            found, bad = read_session(path, patterns, since, until, home)
        except OSError:
            continue
        malformed += bad
        if found:
            groups[(found[0], found[1])].append(found[2])
    blocks = [block(loop, scheduler, runs) for (loop, scheduler), runs in sorted(groups.items())]
    sys.stdout.write("\n".join(blocks) if blocks else "loop-usage: no runs of any loop in range\n")
    if malformed:
        sys.stderr.write("loop-usage: skipped %d malformed line%s\n" % (malformed, "" if malformed == 1 else "s"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except UsageError as error:
        sys.stderr.write("%s\n" % error)
        sys.exit(2)
