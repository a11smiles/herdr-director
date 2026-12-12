"""The agreement phrases a reply must not open with (#2315). Load it with library.load("agreement"). It imports only
the standard library and loads no other library module.

PHRASES is the one list; add a phrase by adding a line to it.
"""

import re

PHRASES = (
    "You're right",
    "You're correct",
    "Good point",
)

# What may follow a phrase besides the end of the text and whitespace: sentence punctuation, an ellipsis and Markdown
# emphasis. Nothing else does, so "Good pointer" and "Good point-blank" are not "Good point".
FOLLOWERS = ".,!?;:…*_"


def normalize(text):
    """text read the way phrases are matched: leading whitespace and Markdown markers (* _ > #) skipped, case folded
    and the typographic apostrophe (U+2019) read as an apostrophe."""
    return re.sub(r"\A[\s*_>#]+", "", text).casefold().replace("’", "'")


def may_follow(rest):
    """Whether rest, the text after a phrase, may follow it: it is empty, starts with whitespace or starts with one of
    FOLLOWERS."""
    return rest == "" or rest[0].isspace() or rest[0] in FOLLOWERS


def opening(text):
    """The phrase in PHRASES that text opens with, else None, without regard to case, leading whitespace or the
    apostrophe's form. What follows the phrase must satisfy may_follow, so "Good pointer" and "Good point-blank" are
    not "Good point". PHRASES is read when this is called."""
    folded = normalize(text)
    for phrase in PHRASES:
        key = normalize(phrase)
        if folded.startswith(key) and may_follow(folded[len(key):]):
            return phrase
    return None
