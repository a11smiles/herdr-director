"""Check that each exemption comment of a PR links to a complete wiki entry that links back (#2333).

Train verification checks each passed comment with
exemption-wiki-check.sh <pr> --comment <url> --sha256 <digest> --updated <timestamp> --link <link> [--link <link>]...
The comment must still match that snapshot, and the check uses the links supplied from verification.

The PR's comments are read as delivery-check reads them (delivery_check.read_comments), and a comment counts only when
the product owner's account posted it, as main's `.process/project.json` names it (delivery_check.main_owner_login).
For each `**Wiki entry:** <link>` line of such a comment, outside the first fenced block, the link must be the public
link of an entry `## DE-<n>` of wiki/context/Delivery-Exemptions.md at main's head (`git show`, never the working
tree), the entry must hold every field (quote, time, source, spans, exempt lines, until), and its `**PR comments:**`
field must list the comment's own URL. One line is printed for each problem:
    unresolved exemption wiki link: PR #<pr> <link or "none">: <reason>
The wiki never grants an exemption: delivery_check.py and set_status.py do not call this check.

Exit codes: 0 every link resolves (or no exemption comment); 1 bad arguments; 2 a link is unresolved, every one
reported; 3 the PR's comments, main's head or main's wiki page can't be read.
With --comments, only the given comments are checked and each must still be present as an owner exemption comment.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import delivery_check  # noqa: E402  (the comment reading and the author rule; it puts set_status on the path)
import set_status  # noqa: E402

USAGE = "usage: exemption-wiki-check.sh <pr-number>"
CHANGED = "the comment changed during the check"
MISSING_COMMENT = "comment no longer present when verified"
PAGE = "wiki/context/Delivery-Exemptions.md"
BASE = "https://github.com/%s/wiki/Delivery-Exemptions#de-" % set_status.REPOSITORY
ENTRY_HEADING = re.compile(r"## DE-([1-9][0-9]*)")
LINK = re.compile(re.escape(BASE) + r"([1-9][0-9]*)")
SECTION_HEADING = re.compile(r"#{1,2}[ \t]")
LABEL = re.compile(r"\*\*(Quote|Source|Spans|%s|Until|PR comments):\*\*[ \t]*(.*)"
                   % re.escape(delivery_check.EXEMPT_LINES_FIELD))
TIME = re.compile(r"received by (?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9] EST")
QUOTED = re.compile(r'"[^"\n]+"')
URL = re.compile(r"https://[^\s<>()\[\]]+")
OK = "PR #%d: every exemption wiki link resolves"
NO_LINE = delivery_check.MISSING_WIKI_LINK
MALFORMED = "malformed link"
NO_PAGE = "the page %s is missing at main's head" % PAGE


def public_link(number):
    """The public wiki link of entry DE-<number>."""
    return BASE + str(number)


def split_entries(text):
    """({n: the lines of `## DE-<n>`}, the numbers whose heading appears more than once): an entry runs from its
    heading to the next level-one or level-two heading outside a fenced block, carriage returns removed. A repeated
    number is never merged into the first section: its section is dropped and the number is reported."""
    entries, repeated, current, fenced = {}, set(), None, False
    for line in text.replace("\r", "").split("\n"):
        if fenced:
            fenced = not delivery_check.closes_fence(line)
        elif delivery_check.opens_fence(line):
            fenced = True
        else:
            heading = ENTRY_HEADING.fullmatch(line)
            if heading:
                number = int(heading.group(1))
                if number in entries:
                    repeated.add(number)
                    current = None
                else:
                    current = entries[number] = []
                continue
            if SECTION_HEADING.match(line):
                current = None
        if current is not None:
            current.append(line)
    return entries, repeated


def fields(entry):
    """{label: the field's lines}: each `**<Label>:**` line outside a fenced block starts a field (its text after the
    label is the first line); the field runs to the next label."""
    found, current, fenced = {}, None, False
    for line in entry:
        label = None if fenced else LABEL.fullmatch(line)
        if label:
            current = found.setdefault(label.group(1), [])
            line = label.group(2)
        if fenced:
            fenced = not delivery_check.closes_fence(line)
        elif delivery_check.opens_fence(line):
            fenced = True
        if current is not None:
            current.append(line)
    return found


def has_block(lines):
    """Whether a fenced block in `lines` holds a non-blank line."""
    fenced = False
    for line in lines:
        if fenced and delivery_check.closes_fence(line):
            return False
        if fenced and line.strip():
            return True
        fenced = fenced or delivery_check.opens_fence(line)
    return False


def entry_problems(entry):
    """The names of the fields the entry's lines lack, in the order quote, time, source, spans, exempt lines, until.
    The quote and the time are told apart by their own patterns; together they form an approval line."""
    found = fields(entry)
    quote = "\n".join(found.get("Quote", []))
    whole = delivery_check.approval_quotes(quote)
    missing = [] if whole else [name for name, there in (("quote", QUOTED.search(quote)), ("time", TIME.search(quote)))
                                if not there]
    if not whole and not missing:
        missing = ["quote"]
    text = {label: "\n".join(lines) for label, lines in found.items()}
    missing += [name for name, there in (("source", delivery_check.has_source_link(text.get("Source", ""))),
                                         ("spans", text.get("Spans", "").strip()),
                                         ("exempt lines", has_block(found.get(delivery_check.EXEMPT_LINES_FIELD, []))),
                                         ("until", text.get("Until", "").strip())) if not there]
    return missing


def back_links(entry):
    """The URLs the entry's `**PR comments:**` field lists, each a whole token: a URL followed by punctuation is a
    different URL, so it is no link back."""
    return set(URL.findall("\n".join(fields(entry).get("PR comments", []))))


def read_page(main_head):
    """The page's text at main's head, or None when main's tree has no entry at its path. An entry that isn't a file,
    or a page git can't read, is a Failure: it is never reported as missing."""
    listing = delivery_check.git_ok("ls-tree", main_head, "--", PAGE).strip()
    if not listing:
        return None
    if listing.split("\t")[0].split()[1] != "blob":
        raise set_status.Failure("main's %s isn't a file" % PAGE)
    return delivery_check.git_ok("show", main_head + ":" + PAGE)


def reason(link, comment_url, page):
    """Why `link`, in the comment at `comment_url`, doesn't resolve against the page text; None when it does."""
    match = LINK.fullmatch(link)
    if not match:
        return MALFORMED
    if page is None:
        return NO_PAGE
    number = int(match.group(1))
    entries, repeated = split_entries(page)
    if number in repeated:
        return "entry DE-%d appears more than once" % number
    entry = entries.get(number)
    if entry is None:
        return "the page has no entry DE-%d" % number
    missing = entry_problems(entry)
    if missing:
        return "entry DE-%d has no %s" % (number, ", ".join(missing))
    if comment_url not in back_links(entry):
        return "entry DE-%d does not link back to %s" % (number, comment_url)
    return None


def check(number, selected=None, *, snapshot=None, verified_links=()):
    """Print one line per unresolved wiki link of PR #number's owner exemption comments, or the OK line; the exit
    code. Nothing is printed when an input can't be read."""
    main_head = set_status.gh("api", delivery_check.MAIN_HEAD)["commit"]["sha"]
    if not delivery_check.is_commit(main_head):
        raise set_status.Failure("main's head %s isn't in this repository; fetch it" % main_head)
    owner = delivery_check.main_owner_login(main_head)
    comments = delivery_check.read_comments(number)
    page = read_page(main_head)
    lines = []
    unseen = set(selected or ())
    for comment in comments:
        url = comment["html_url"]
        if selected is not None and url not in unseen:
            continue
        if snapshot is not None and delivery_check.comment_digest(comment) != snapshot:
            unseen.discard(url)
            lines.append("unresolved exemption wiki link: PR #%d %s: %s" % (number, url, CHANGED))
            continue
        body = comment["body"] or ""
        split = delivery_check.split_exemption(body)
        if split is None or owner is None or (comment["user"] or {}).get("login") != owner:
            continue
        unseen.discard(url)
        links = delivery_check.wiki_links(body) if snapshot is None else verified_links
        for link in links or [None]:
            why = NO_LINE if link is None else reason(link, url, page)
            if why is not None:
                shown = "none" if link is None else link or "(empty)"
                lines.append("unresolved exemption wiki link: PR #%d %s: %s" % (number, shown, why))
    for url in dict.fromkeys(selected or ()):
        if url in unseen:
            if snapshot is None:
                lines.append("unresolved exemption wiki link: PR #%d none: wiki check did not see %s" % (number, url))
            else:
                lines.append("unresolved exemption wiki link: PR #%d %s: %s" % (number, url, MISSING_COMMENT))
    for line in lines:
        print(line)
    if lines:
        return 2
    print(OK % number)
    return 0


def main(args):
    if not args or not re.fullmatch(r"[1-9][0-9]*", args[0]):
        print(USAGE, file=sys.stderr)
        return 1
    options = args[1:]
    if not options or options[0] == "--comments":
        selected, snapshot, links = (options[1:] if options else None), None, ()
    elif (len(options) >= 8 and options[0:6:2] == ["--comment", "--sha256", "--updated"]
          and re.fullmatch(r"[0-9a-f]{64}", options[3]) and len(options) % 2 == 0
          and all(flag == "--link" for flag in options[6::2])):
        selected, snapshot, links = [options[1]], (options[3], options[5]), options[7::2]
    else:
        print(USAGE, file=sys.stderr)
        return 1
    return set_status.reported("exemption-wiki-check",
                               lambda: check(int(args[0]), selected, snapshot=snapshot, verified_links=links),
                               (KeyError, IndexError, TypeError, AttributeError))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
