"""Save a non-writing role's report byte for byte from its transcript. Run through save-report.sh.

Usage: save-report.sh <agent-id> [--turn <k>]

A Claude Code subagent's transcript is <config>/projects/<project>/<session>/subagents/agent-<id>.jsonl, where
<config> is $CLAUDE_CONFIG_DIR, else ~/.claude. The file is found by that name with directory listings (no file is
opened to find it): in the folder of $CLAUDE_CODE_SESSION_ID when it is set, else in every session folder. Only that
one file is opened, and it is read line by line; the parent session's transcript and other agents' files are never
opened, and no transcript text is printed.

A report is what the agent sent its coordinator at the end of one turn: the `message` input of each SubagentHandback
tool call in an assistant entry, deduplicated by the call's id; or, for a turn with no SubagentHandback call, the text
of the assistant message that ended the turn (stop_reason end_turn), its text blocks joined as stored, deduplicated by
message id. Turns are numbered from 1 in file order; a turn starts at a user entry that isn't a tool result. The
report is the parsed JSON string encoded as UTF-8, so its bytes are exactly what the agent sent.

Without --turn the report is the last turn's; with --turn <k> (a whole number from 1), turn k's. The report is written
by `state.sh report <agent-id> <k>` (the state.sh beside this script), which receives the bytes on stdin, saves them to
a new 0600 file in the scratch area ($PROCESS_SCRATCH_DIR/reports, else <project>/.plans/reports), and records the path
in STATE.md's Pointers. stdout is exactly state.sh's two lines, checked here: the file's absolute path, then
`sha256 <64 hex digits>`.

Exit codes: 0 saved; 1 bad arguments (the usage line); 2 refused, on one stderr line naming the agent: no transcript
for the agent (an ID that isn't letters, digits, _ and - is refused the same way, before any lookup), more than one
transcript or two candidate reports, the report hasn't arrived yet, or state.sh refuses it (not in the registry,
PROCESS_SCRATCH_DIR isn't a folder); 3 a line of the transcript isn't a JSON object (a write in progress), the transcript
can't be read, the report isn't encodable, state.sh failed or printed an unexpected reply. Nothing is written when
the exit code isn't 0.
"""
import json
import os
import re
import subprocess
import sys

USAGE = "usage: save-report.sh <agent-id> [--turn <k>]"
AGENT_ID = re.compile(r"[A-Za-z0-9_-]+")
TURN = re.compile(r"[1-9][0-9]*")
DIGEST_LINE = re.compile(r"sha256 [0-9a-f]{64}")
HANDBACK = "SubagentHandback"


class Exit(Exception):
    """The script ends with this code after printing the message (when there is one) on one stderr line."""

    def __init__(self, code, message=None):
        super().__init__(message)
        self.code, self.message = code, message


def parse(args):
    """(agent ID, turn or None), or Exit(1)."""
    if not args:
        raise Exit(1, USAGE)
    if len(args) == 1:
        return args[0], None
    if len(args) == 3 and args[1] == "--turn" and TURN.fullmatch(args[2]):
        return args[0], int(args[2])
    raise Exit(1, USAGE)


def transcripts(agent):
    """The paths of agent-<agent>.jsonl in the session folders, found by listing only."""
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    projects = os.path.join(config, "projects")
    session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    found = []
    try:
        project_names = sorted(os.listdir(projects))
    except OSError:
        return found
    for project in project_names:
        folder = os.path.join(projects, project)
        try:
            sessions = [session] if session else sorted(os.listdir(folder))
        except OSError:
            continue
        for name in sessions:
            path = os.path.join(folder, name, "subagents", "agent-%s.jsonl" % agent)
            if os.path.isfile(path):
                found.append(path)
    return found


def find(agent):
    if not AGENT_ID.fullmatch(agent):
        raise Exit(2, "unknown agent %s: no transcript" % agent)
    found = transcripts(agent)
    if not found:
        raise Exit(2, "unknown agent %s: no transcript" % agent)
    if len(found) > 1:
        raise Exit(2, "two candidate reports for %s: %d transcripts match" % (agent, len(found)))
    return found[0]


def is_tool_result(content):
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def add(turn, entry):
    """Add an assistant entry's candidate reports to the turn: handbacks by call id, end-of-turn text by message id."""
    message = entry.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), list):
        return
    blocks = [b for b in message["content"] if isinstance(b, dict)]
    for block in blocks:
        if block.get("type") == "tool_use" and block.get("name") == HANDBACK:
            report = (block.get("input") or {}).get("message") if isinstance(block.get("input"), dict) else None
            if isinstance(report, str):
                turn["handbacks"].setdefault(block.get("id"), report)
    texts = [b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str)]
    if message.get("stop_reason") == "end_turn" and texts:
        turn["texts"].setdefault(message.get("id"), "".join(texts))


def read_turns(path, agent):
    """The turns of the transcript, read line by line. A line that isn't a JSON object is Exit(3), the last included."""
    turns = []
    try:
        with open(path, "rb") as transcript:
            for number, line in enumerate(transcript, 1):
                try:
                    entry = json.loads(line)
                except ValueError:
                    entry = None
                if not isinstance(entry, dict):
                    raise Exit(3, "%s: transcript line %d is incomplete or not JSON; rerun when the agent's write "
                                  "finishes" % (agent, number))
                kind = entry.get("type")
                message = entry.get("message")
                # Stop feedback (isMeta) and compact summaries stay in the turn they interrupt.
                if (kind == "user" and isinstance(message, dict) and not is_tool_result(message.get("content"))
                        and not entry.get("isMeta") and not entry.get("isCompactSummary")):
                    turns.append({"handbacks": {}, "texts": {}})
                elif kind == "assistant" and turns:
                    add(turns[-1], entry)
    except OSError as error:
        raise Exit(3, "%s: can't read the transcript: %s" % (agent, error.strerror))
    return turns


def select(turns, wanted, agent):
    """(turn number, the report text) of turn `wanted` or the last turn."""
    number = wanted or len(turns)
    if number < 1 or number > len(turns):
        raise Exit(2, "report not yet arrived for %s (turn %s)" % (agent, wanted or "last"))
    turn = turns[number - 1]
    candidates = list(turn["handbacks"].values()) or list(turn["texts"].values())
    if not candidates:
        raise Exit(2, "report not yet arrived for %s (turn %d)" % (agent, number))
    if len(candidates) > 1:
        raise Exit(2, "two candidate reports for %s in turn %d" % (agent, number))
    return number, candidates[0]


def record(agent, number, data):
    """Run state.sh report with the bytes on stdin; the checked two-line reply, or Exit with its code."""
    state = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.sh")
    try:
        done = subprocess.run([state, "report", agent, str(number)], input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE)
    except OSError as error:
        raise Exit(3, "%s: can't run state.sh: %s" % (agent, error.strerror))
    if done.returncode != 0:
        first = done.stderr.decode("utf-8", "replace").splitlines()[:1]
        raise Exit(done.returncode, first[0] if first else "%s: state.sh report failed" % agent)
    lines = done.stdout.decode("utf-8", "replace").split("\n")
    if len(lines) != 3 or lines[2] != "" or not os.path.isabs(lines[0]) or not DIGEST_LINE.fullmatch(lines[1]):
        raise Exit(3, "%s: state.sh report printed an unexpected reply" % agent)
    return "\n".join(lines)


def main(args):
    try:
        agent, wanted = parse(args)
        number, report = select(read_turns(find(agent), agent), wanted, agent)
        try:
            data = report.encode("utf-8")
        except UnicodeEncodeError:
            raise Exit(3, "%s: the report in turn %d isn't valid Unicode text" % (agent, number))
        reply = record(agent, number, data)
    except Exit as stop:
        if stop.message:
            print(stop.message, file=sys.stderr)
        return stop.code
    # UTF-8 bytes, as state.py writes them, whatever the locale of stdout.
    sys.stdout.buffer.write(reply.encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
