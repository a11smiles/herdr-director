"""Stop hook core: refuse a stop when the architect's text this turn holds an "about HH:MM" time (#465, D1 A, D7 B,
N3 b). Run through launch.sh reply-times open. check() reports a match; main() prints the refusal, one line of JSON
with decision block, and exits 0, so the architect keeps going and sends a correction.

The input on stdin must be a JSON object with hook_event_name exactly Stop; anything else exits 0 silently. When
stop_hook_active is true, the stop is allowed with no output and no transcript read (TD-5). The final message,
last_assistant_message, is checked first, so a match never reads the transcript. Absent, empty or not a
string, it counts as empty. Then every text block of the current turn in transcript_path is checked: the turn starts
at the first line whose promptId equals the input's prompt_id and runs to the end of the lines. Each string goes
through the library's times.unfenced alone, then times.PATTERN; text blocks are never joined.

A transcript_path or prompt_id that isn't a string, or a file that doesn't exist, exits 0 silently. Any other
transcript failure, including DEADLINE_SECONDS running out from the hook's start, exits 1 with nothing on stdout, or
raises; launch.sh open turns either into its systemMessage. The core never exits 2 and never prints a systemMessage.

Known gap (D7 B): the CLI writes the transcript on a 100 ms timer, so at Stop the file can lack its newest lines, even
the current turn's prompt line. The final message comes from `last_assistant_message`, which doesn't depend on the
file. Earlier text not yet written isn't checked, and the core doesn't wait or retry. In 10 fires with a scripted
model, nothing older than 0.107 seconds was unwritten; earlier text from a real model is a tool call and a model round
trip older than the final message.

Tests only: REPLY_TIMES_DEADLINE_SECONDS shortens the deadline (a value that isn't a finite number from 0 to
DEADLINE_SECONDS is ignored).
"""
import importlib.util
import json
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
agreement = library.load("agreement")

DEADLINE_SECONDS = 2.0
MESSAGE = ("Your text this turn holds an 'about HH:MM' time. Send a correction: a time that has passed is 'received by "
           "HH:MM:SS EST' from a `date '+%H:%M:%S %Z'` call made alone, and an expected time is labeled, such as "
           "'T5 QA round 1 back estimate 12:35 to 12:45'.")
OPENING_MESSAGE = ('Your reply opens with "%s". Send a correction that opens with the answer or the action, never '
                   'agreement or affirmation.')

DEADLINE = time.monotonic() + hookio.deadline_seconds("REPLY_TIMES_DEADLINE_SECONDS", DEADLINE_SECONDS, os)


def read_input():
    """The JSON object on stdin when its hook_event_name is exactly Stop, else None."""
    root = hookio.read_payload(sys)
    return root if root is not None and root.get("hook_event_name") == "Stop" else None


def has_time(text):
    """Whether one string, alone, holds an "about HH:MM" time outside its fenced lines."""
    return times.PATTERN.search(times.unfenced(text)) is not None


def turn_texts(lines, prompt_id):
    """The text of each text block on the main session's assistant lines of the turn prompt_id, in order; nothing
    when no line holds prompt_id. It never falls back to the whole tail or to the last user line."""
    texts = []
    inside = False
    for line in lines:
        inside = inside or line.get("promptId") == prompt_id
        if not inside or line.get("type") != "assistant" or line.get("isSidechain") is True:
            continue
        message = line.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
    return texts


def earlier_texts(payload):
    """turn_texts of the input's transcript. Nothing when transcript_path or prompt_id isn't a string or the file
    doesn't exist; exit 1 when it can't be read."""
    path, prompt_id = payload.get("transcript_path"), payload.get("prompt_id")
    if not isinstance(path, str) or not isinstance(prompt_id, str):
        return []
    try:
        opened = hookio.open_regular(path, os)
    except FileNotFoundError:
        return []
    if opened is None:
        sys.exit(1)
    with opened[0] as transcript:
        tail = hookio.tail_lines(transcript, os)
    objects = None if tail is None else hookio.parse_lines(tail[1], DEADLINE, time)
    if objects is None:
        sys.exit(1)
    return turn_texts(objects, prompt_id)


def opening_phrase(payload, texts=None):
    """The agreement phrase the final message opens with, else the one the turn's first text block opens with (texts,
    by default the turn's text blocks, so the transcript is read only when the final message holds none); None when
    there is none. Text after an opening is never checked."""
    final = payload.get("last_assistant_message")
    phrase = agreement.opening(final) if isinstance(final, str) else None
    if phrase is not None:
        return phrase
    for text in (earlier_texts(payload) if texts is None else texts)[:1]:
        phrase = agreement.opening(text)
        if phrase is not None:
            return phrase
    return None


def refusal(payload):
    """The reason to refuse the stop, else None: a time in the final message or earlier text, else an agreement
    opening, which names its phrase. The transcript is read at most once and never when the final message matches."""
    final = payload.get("last_assistant_message")
    if isinstance(final, str) and has_time(final):
        return MESSAGE
    phrase = opening_phrase(payload, [])
    if phrase is not None:
        return OPENING_MESSAGE % phrase
    texts = earlier_texts(payload)
    if any(has_time(text) for text in texts):
        return MESSAGE
    phrase = opening_phrase(payload, texts)
    return None if phrase is None else OPENING_MESSAGE % phrase


def check(payload):
    """Whether the stop is refused: a time, or an agreement opening."""
    return refusal(payload) is not None


def refusal_line(payload):
    """The one line main prints to refuse the stop, JSON with decision block and refusal's reason; None when the stop
    isn't refused."""
    reason = refusal(payload)
    return None if reason is None else json.dumps({"decision": "block", "reason": reason})


def main():
    payload = read_input()
    if payload is None or payload.get("stop_hook_active") is True:
        return
    line = refusal_line(payload)
    if line is not None:
        print(line)


if __name__ == "__main__":
    main()
