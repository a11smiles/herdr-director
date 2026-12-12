"""Verbatim exemption parser fixture from the project delivery check."""
import re
EXEMPTION_HEADING_TEXT = "Product-owner delivery exemption"
WIKI_ENTRY_LABEL = "**Wiki entry:**"
FENCE = "```"
EXEMPTABLE_FORMS = ("commit <8 hex digits> has no Refs #<task> line", "commit <8 hex digits> has no Lane: <Lane> line")
EXEMPTION_HEADING = re.compile(r"#{1,6}[ \t]+" + re.escape(EXEMPTION_HEADING_TEXT) + r"[ \t]*")
FENCE_CLOSE = re.compile(r"`{3,}[ \t]*")
QUOTE = re.compile(r'"[^"\n]+",? received by (?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9] EST')
LINK = re.compile(r"https://\S+")
# A line that points at the exemption's wiki entry (the wiki link check, #2333). Its URL is context, never the
# comment's own link: the wiki grants nothing, so parse_exemption leaves every line that starts with the label out when
# it looks for the link, whatever the value after the label is (group 1; the wiki check judges it).
WIKI_ENTRY = re.compile(re.escape(WIKI_ENTRY_LABEL) + r"(.*)")
ENTRY = re.compile(r"commit ([0-9a-f]{8}) has no (?:Refs #[1-9][0-9]*|Lane: [A-Za-z]+) line")


def opens_fence(line):
    return line.startswith(FENCE)


def closes_fence(line):
    return FENCE_CLOSE.fullmatch(line) is not None


def approval_quotes(text):
    return [match.group(0) for match in QUOTE.finditer(text)]


def is_source_link(text):
    return LINK.fullmatch(text) is not None


def has_source_link(text):
    return LINK.search(text) is not None


def split_exemption(body):
    """None when `body` is no exemption comment (its first non-blank line isn't the exemption heading); else
    (the entries, the outside lines): the non-blank lines of the first fenced block (none when it never closes), and
    every line outside it, carriage returns removed (delivery-exemptions.md)."""
    lines = body.replace("\r", "").split("\n")
    first = next((line for line in lines if line.strip()), "")
    if not EXEMPTION_HEADING.fullmatch(first):
        return None
    return split_block(lines)


def split_block(lines):
    """The nonblank lines inside the first complete fenced block and the lines outside it."""
    block, outside, state = [], [], "before"
    for line in lines:
        if state == "before" and opens_fence(line):
            state = "inside"
        elif state == "inside":
            if closes_fence(line):
                state = "after"
            else:
                block.append(line)
        else:
            outside.append(line)
    return [line for line in block if line.strip()] if state == "after" else [], outside


def parse_exemption(body):
    """None when `body` is no exemption comment; else (the entries, the missing parts): the non-blank lines of the
    first fenced block, and which of "exempt lines", "quote" and "link" the comment lacks (delivery-exemptions.md). A
    URL on a `**Wiki entry:**` line is never the link."""
    split = split_exemption(body)
    if split is None:
        return None
    entries, outside = split
    text = "\n".join(line for line in outside if not WIKI_ENTRY.fullmatch(line))
    missing = [part for part, found in (("exempt lines", entries), ("quote", approval_quotes(text)),
                                         ("link", has_source_link(text))) if not found]
    return entries, missing
