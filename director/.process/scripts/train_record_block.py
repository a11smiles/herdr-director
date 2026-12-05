"""The hidden block pattern train-record.py reads; its one definition.

RECORD_BLOCK matches a train record's hidden block: the line `<!-- train-record v1` (spaces or tabs and a carriage
return may follow `v1`), a line break, the JSON text, a line break (a carriage return may come first) and a line
`-->` (spaces or tabs may come first), and the JSON text is its first group. The pattern spans lines, so the JSON text
may hold line breaks; it ends at the first `-->` line, which is why train-record.py writes every `>` inside the JSON
as the escape `\\u003e`. `block_pattern(name)` builds the same pattern for any block name, and RECORD_BLOCK is
its result for `train-record v1`. RECORD_MARKER is the opener's text alone, `<!-- train-record v1`, which
train-record.py's write looks for anywhere in the text it keeps. The pattern isn't anchored to a line start: a marker
after prose still opens a block for `read`, and write never leaves one.

This module only defines patterns and runs nothing. Imported with its folder on sys.path.
"""
import re


def block_pattern(name):
    """The pattern for a hidden block that starts `<!-- <name>` (the first group is its text)."""
    return re.compile(r"<!-- %s[ \t]*\r?\n(.*?)\r?\n[ \t]*-->" % re.escape(name), re.DOTALL)


RECORD_MARKER = "<!-- train-record v1"  # the text that opens the record's block, wherever it stands in a line
RECORD_BLOCK = block_pattern("train-record v1")
