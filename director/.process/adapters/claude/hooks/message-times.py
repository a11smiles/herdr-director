"""PreToolUse hook core (Agent|SendMessage): refuse an "about HH:MM" time in a message or prompt (#433, P1-75), and
a "received by HH:MM" time written after an agent message arrived without a new lone `date` call (#453, P1-77,
P1-78). Run through message-times.sh.

The input on stdin must be a JSON object with an object tool_input; anything else exits 2 with UNREADABLE on
stderr. A tool other than exactly Agent or SendMessage exits 0. For Agent it checks prompt and description; for
SendMessage, message, summary and content (FIELDS). A missing field counts as empty, and every string inside an
object or array value is checked; numbers, booleans and null are ignored. In each string, the lines between a fence
line (three backticks at column 0, any info string after them) and the next fence line are exempt; an unterminated
fence exempts nothing. A match of PATTERN prints MESSAGE to stderr and exits 2.

Otherwise, a match of TRIGGER, a "received by HH:MM" time (#453), checks the session transcript named by the input's
transcript_path (R-PATH): it must be a regular file, never a link, and anything else exits 2 with
TRANSCRIPT_UNREADABLE. Only its last TAIL bytes are read, without the first line when the read starts after byte 0;
lines that aren't JSON objects are skipped. In line order, never by timestamp, the call passes when the last lone
`date` call's result follows every agent or cross-session message enqueue, or when a read from byte 0 holds no such
enqueue; otherwise it prints ARRIVAL_MESSAGE and exits 2. Sidechain lines are ignored. Without a match the hook
exits 0 silently.

Parsing the transcript's lines has DEADLINE_SECONDS, from the hook's start; running out exits 2 with
TRANSCRIPT_UNREADABLE. Blank lines are skipped before parsing.

It reads only stdin and, when TRIGGER matches, the transcript; it writes only stderr.

Tests only: MESSAGE_TIMES_DEADLINE_SECONDS shortens the deadline (a value that isn't a finite number from 0 to
DEADLINE_SECONDS is ignored). It can only refuse.
"""
import importlib.util
import os
import sys
import time

# The hook library, loaded by path beside this file's real path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "library", os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
hookio = library.load("hookio")
times = library.load("times")

FIELDS = {"Agent": ("prompt", "description"), "SendMessage": ("message", "summary", "content")}
DEADLINE_SECONDS = 2.0
MESSAGE = "Write the time from a `date` call ('received by HH:MM:SS EST'), never 'about HH:MM'."
ARRIVAL_MESSAGE = ("An agent message arrived after your last `date` call made alone. Run `date '+%H:%M:%S %Z'` alone, "
                   "wait for its output, then write 'received by' with that time.")
UNREADABLE = "message-times hook: the input isn't a JSON object with an object tool_input; blocking"
TRANSCRIPT_UNREADABLE = ("Can't read the session transcript to check 'received by'; run `date '+%H:%M:%S %Z'` alone "
                         "and try again, or report this to the user.")


DEADLINE = time.monotonic() + hookio.deadline_seconds("MESSAGE_TIMES_DEADLINE_SECONDS", DEADLINE_SECONDS, os)


def block(message):
    print(message, file=sys.stderr)
    sys.exit(2)


def read_input():
    """(tool_name, tool_input, transcript_path, tool_use_id) from stdin, or None when stdin isn't a JSON object with an
    object tool_input. A missing tool_name, transcript_path or tool_use_id is None."""
    root = hookio.read_payload(sys)
    if root is None or not isinstance(root.get("tool_input"), dict):
        return None
    return root.get("tool_name"), root["tool_input"], root.get("transcript_path"), root.get("tool_use_id")


def strings(value):
    """Every string in value, with the values of each object and the items of each array, at any depth."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def open_transcript(path):
    """The transcript, open for binary reading, or None when path isn't a string naming a regular file that opens
    (R-PATH). hookio.open_regular closes what it opened on every path that doesn't return the file."""
    if not isinstance(path, str):
        return None
    try:
        opened = hookio.open_regular(path, os)
    except (OSError, ValueError):  # an open error, or a NUL byte in the path
        return None
    return None if opened is None else opened[0]


def events(lines, call_id):
    """(the (result line index, message id) of each lone date with a clean result, the index of the last arrival,
    the (line index, message id) of the assistant line holding a string call_id) in lines; the last two are None when
    there is none (R-DATE, R-ARRIVAL, R-BATCH). Sidechain lines are ignored. A line is an assistant line, a queue
    operation or another line (where tool results are), never two of them, so no two events share an index."""
    pending = {}  # tool_use id of each lone date without a result yet: its assistant line's message id
    dates = []  # (result line index, message id) of each lone date with a clean result
    call = None  # (line index, message id) of the assistant line holding call_id
    arrival = None
    for index, line in enumerate(lines):
        if line.get("isSidechain") is True:
            continue
        message = line.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
        kind = line.get("type")
        if kind == "assistant":
            for block in blocks:
                if block.get("type") == "tool_use" and isinstance(call_id, str) and block.get("id") == call_id:
                    call = (index, message.get("id"))
            single = blocks[0] if len(blocks) == 1 and len(content) == 1 else {}
            command = single.get("input")
            if (single.get("type") == "tool_use" and single.get("name") == "Bash"
                    and isinstance(single.get("id"), str) and isinstance(command, dict)
                    and command.get("command") == "date '+%H:%M:%S %Z'"):
                pending[single["id"]] = message.get("id")
        elif kind == "queue-operation":
            if (line.get("operation") == "enqueue" and isinstance(line.get("content"), str)
                    and line["content"].startswith(("<agent-message", "<cross-session-message"))):
                arrival = index
        else:
            for block in blocks:
                used = block.get("tool_use_id")
                if block.get("type") == "tool_result" and isinstance(used, str) and used in pending:
                    message_id = pending.pop(used)
                    if block.get("is_error") is False:
                        dates.append((index, message_id))
    return dates, arrival, call


def outside_batch(dates, call):
    """The dates outside the call's batch: with the call's line found, only a date whose assistant line has another
    message id and whose result line comes before the call's line (R-BATCH)."""
    if call is None:
        return dates
    return [(index, message_id) for index, message_id in dates if message_id != call[1] and index < call[0]]


def arrival_after_date(whole, date, arrival):
    """Whether to refuse: pass only when a counted date's result follows the last arrival, or a read from byte 0
    holds no arrival (R-RULE)."""
    if date is not None and (arrival is None or arrival < date):
        return False
    return not (whole and arrival is None)


def main():
    found = read_input()
    if found is None:
        block(UNREADABLE)
    tool_name, tool_input, transcript_path, call_id = found
    if not isinstance(tool_name, str) or tool_name not in FIELDS:
        return
    texts = [times.unfenced(text) for field in FIELDS[tool_name] for text in strings(tool_input.get(field))]
    if any(times.PATTERN.search(text) for text in texts):
        block(MESSAGE)
    if not any(times.trigger(text) for text in texts):
        return
    transcript = open_transcript(transcript_path)
    if transcript is None:
        block(TRANSCRIPT_UNREADABLE)
    with transcript:
        tail = hookio.tail_lines(transcript, os)
    objects = None if tail is None else hookio.parse_lines(tail[1], DEADLINE, time)
    if objects is None:
        block(TRANSCRIPT_UNREADABLE)
    dates, arrival, call = events(objects, call_id)
    dates = outside_batch(dates, call)
    if arrival_after_date(tail[0], dates[-1][0] if dates else None, arrival):
        block(ARRIVAL_MESSAGE)


if __name__ == "__main__":
    main()
