"""The message-times patterns (#483): an "about HH:MM" time, a "received by HH:MM" time and the fence lines that
exempt text. Load it with library.load("times"). It imports only the standard library and loads no other library
module.
"""
import re

PATTERN = re.compile(r"(?i)(?:\b(?:about|around)|~)\s*[0-9]{1,2}:[0-9]{2}(?![0-9])")
TRIGGER = re.compile(r"(?i)\breceived by\s+[0-9]{1,2}:[0-9]{2}")
FENCE = "```"


def unfenced(text):
    """text without the lines between each fence line and the next one; an unterminated fence exempts nothing."""
    # Lines split on "\n" only (architect ruling): CR, U+2028 and other separators don't start a fence line.
    lines = text.split("\n")
    fences = [index for index, line in enumerate(lines) if line.startswith(FENCE)]
    exempt = set()
    for start, end in zip(fences[0::2], fences[1::2]):
        exempt.update(range(start + 1, end))
    return "\n".join(line for index, line in enumerate(lines) if index not in exempt)


def trigger(text):
    """Whether unfenced text holds a "received by HH:MM" time (R-TRIGGER)."""
    return TRIGGER.search(text) is not None
