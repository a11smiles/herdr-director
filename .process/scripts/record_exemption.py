"""Record a product-owner delivery exemption, or verify one (#2334). Run through record-exemption.sh, which only the
record-exemption skill names.

`record <pr> --quote <text> --received "received by HH:MM:SS EST" --source <https url> --line <line> [--line ...]`
validates the lines against delivery-check at the PR's head, posts the `Product-owner delivery exemption` comment
(skills/record-exemption/SKILL.md in the kit), writes or extends the entry `## DE-<n>` of wiki/context/Delivery-Exemptions.md
in the current checkout, commits that one file on the PR's branch, pushes it, and reads delivery-check back. It is the
one sanctioned way to write an entry, run only by the document-writer role in a clean checkout of the PR's branch at its
head. An entry is reused when its whole Quote field holds the quote and time as one of its approvals; the copies of it
on this branch, main and every open PR's branch are merged (union of exempt lines, Spans and PR comments), and copies
whose Quote, Source or Until differ are refused before posting. `verify <pr>` only reads: it checks each exemption
comment of the PR and prints the same fixed-format result; an entry passes when delivery-check prints it as exempt
under any owner comment of the PR, or as unused under its own comment, and the count is the lines exempt under it.

`verify-train <pr>... [--apply --train <name>]` checks each PR at its read head and prints a multi-line result,
including the exemption log and the PRs to include. `--report <file>` also writes that result as Markdown.
Verify-train exits 0 when all PRs join, 1 for bad arguments, 2 when any drop and 3 when any encounter an error.
`ask <pr>` files or finds the same Question for the PR's uncovered entries.

The other modes print one line to stdout and nothing to stderr, and exit:
  0 success: record-exemption: PR #<pr>: <k> lines exempt at head <sha>: <comment url> -> <wiki link>
    (verify adds `; <comment url> -> <wiki link>` for each further comment)
  1 bad arguments (the usage line)
  2 refused: record-exemption: PR #<pr>: refused: <reason>
  3 a read or write needed before the comment is posted failed: ... error: <step>: <last line>
  4 a failure after the comment was posted or reused: ... failed: <what failed>; posted <url>; wiki entry <link>
    committed <sha or "none">
A value from the caller or a remote is shown escaped (esc), so the line stays one line.
"""
import datetime
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr
from io import StringIO
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import delivery_check  # noqa: E402  (the comment reading, the owner, the exemption parsers and the task lookup)
import exemption_wiki_check  # noqa: E402  (the page parsers and the public link)
import set_status  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("status_write", os.path.join(
    HERE, "status_write.py"))
status_write = importlib.util.module_from_spec(_spec)  # the shared Status write and read-back (#2324)
_spec.loader.exec_module(status_write)
USAGE = ("record-exemption: usage: record-exemption.sh record <pr> --quote <text> --received \"received by HH:MM:SS EST\" "
         "--source <https url> --line <line> [--line <line>]... | record-exemption.sh verify <pr> | "
         "record-exemption.sh verify-train <pr> [<pr>]... [--apply --train <train branch>]")
NUMBER = re.compile(r"[1-9][0-9]*")
OPTIONS = ("--quote", "--received", "--source", "--line")
HEADING = "## " + delivery_check.EXEMPTION_HEADING_TEXT
UNTIL = "while the commit is one of the PR's own commits; once it leaves them, delivery-check prints the entry as unused"
JUSTIFICATION = "Product-owner exemption of delivery-check lines."
NOT_EXEMPTABLE = ('not exemptable: %%s: only "%s" or "%s" may be exempt; a body check, a test, build, matrix, CodeQL, '
                  'conflict or review result, or an unnamed commit never is (installed kit: '
                  'skills/record-exemption/SKILL.md)' % delivery_check.EXEMPTABLE_FORMS)
QUOTE_CHARS = ("the quote holds a double quotation mark (or a line break), which the comment format can't hold "
               "exactly (installed kit: skills/record-exemption/SKILL.md); the quote is never changed")
OPEN_LIMIT = 200
SPAN = re.compile(r"PR #[0-9]+, task #[0-9]+")
COMMIT = re.compile(r"\bcommit ([0-9a-fA-F]{8})\b")
WIKI_REFUSAL = re.compile(r"unresolved exemption wiki link: PR #[0-9]+ (.+?): (.*)")
COMMENT_URL = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/(?:pull|issues)/[0-9]+#issuecomment-[0-9]+")
DROP_STATUS = "Not Ready"
QUESTION_TITLE = "Q-%d-exemption: approve delivery-check lines on PR #%d"
QUESTION_KIND = "Question"
ANSWER_FORM = ("To approve every line, reply with exactly `approved`. To approve only some, reply `approved:` and then "
               "those lines, one per line, copied from the block. Any other reply approves nothing.")
SOURCE_COMMENT = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+)/issues/([1-9][0-9]*)#issuecomment-([0-9]+)")
NOT_ANSWER = "the source is not the product owner's answer on the exemption question for PR #%d: %s"
EST = datetime.timezone(datetime.timedelta(hours=-5))
ITEM_QUERY = """query VerifyTrainItem($owner: String!, $name: String!, $number: Int!, $projectOwner: String!,
    $projectNumber: Int!, $field: String!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    projectItems(first: 100) { nodes {
      id
      project { number owner { ... on Organization { login } ... on User { login } } }
      fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
    } }
  } }
  board: repositoryOwner(login: $projectOwner) { ... on ProjectV2Owner { projectV2(number: $projectNumber) {
    id
    field(name: $field) { ... on ProjectV2SingleSelectField { id name options { id name } } }
  } } }
}"""

class Stop(Exception):
    """The run's one output line and exit code."""

    def __init__(self, code, line):
        Exception.__init__(self, line)
        self.code, self.line = code, line


def esc(text):
    """`text` on one line: a backslash, carriage return, newline and tab as \\, \\r, \\n and \\t, any other character
    below U+0020 or U+007F as \\xHH."""
    shown = []
    for char in str(text):
        if char == "\\":
            shown.append("\\\\")
        elif char in "\r\n\t":
            shown.append({"\r": "\\r", "\n": "\\n", "\t": "\\t"}[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            shown.append("\\x%02x" % ord(char))
        else:
            shown.append(char)
    return "".join(shown)


def last_line(text):
    """The last non-blank line of `text`, escaped."""
    lines = [line.strip() for line in str(text).splitlines() if line.strip()]
    return esc(lines[-1]) if lines else "no output"


class Run:
    """One PR's run: what was posted, so a late failure can name it."""

    def __init__(self, pr):
        self.pr, self.url, self.link, self.commit = pr, None, None, None
        self.delivery_comments, self.verification_comments = {}, {}

    def say(self, code, text):
        raise Stop(code, "record-exemption: PR #%d: %s" % (self.pr, text))

    def refuse(self, reason):
        self.say(2, "refused: " + reason)

    def error(self, step, detail):
        """exit 3 before the comment is posted or reused; exit 4 after."""
        if self.url is None:
            self.say(3, "error: %s: %s" % (step, detail))
        self.failed("%s: %s" % (step, detail))

    def failed(self, what):
        """exit 4: `what` failed after the comment was posted or reused."""
        self.say(4, "failed: %s; posted %s; wiki entry %s committed %s" % (what, self.url, self.link,
                                                                          self.commit or "none"))

    def guarded(self, step, call):
        """call()'s result; a gh or git failure or output of an unexpected shape is `error` for `step`."""
        try:
            return call()
        except set_status.Failure as error:
            self.error(step, last_line(error))
        except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError) as error:
            self.error(step, "unexpected output: " + esc(repr(error)))

    def git(self, step, *args):
        """git's stdout, run in the current folder; a failure is `error` for `step`, with git's last stderr line."""
        done = subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")
        if done.returncode != 0:
            self.error(step, last_line(done.stderr or done.stdout))
        return done.stdout

    def gh(self, step, *args):
        return self.guarded(step, lambda: set_status.gh(*args))

    def delivery_check(self, head=None):
        """(exit code, output lines) of delivery-check for the PR in the current folder."""
        if head is not None:
            # Keep the diagnostic's original entry alongside its displayed text for the train log key.
            output, stderr = [], StringIO()
            issue_cache, set_status.ISSUES = set_status.ISSUES, {}
            try:
                with redirect_stderr(stderr):
                    code = set_status.reported(
                        "delivery-check", lambda: delivery_check.check(
                            self.pr, expected_head=head, emit=output.append, capture_comments=self.capture_comments),
                        (KeyError, IndexError, TypeError, AttributeError))
            finally:
                set_status.ISSUES = issue_cache
            return code, output, last_line(stderr.getvalue() or "\n".join(output))
        command = [sys.executable, "-I", "-B", os.path.join(HERE, "delivery_check.py"), str(self.pr)]
        done = subprocess.run(command, capture_output=True, text=True, errors="replace")
        return done.returncode, done.stdout.splitlines(), last_line(done.stderr or done.stdout)

    def capture_comments(self, comments):
        self.delivery_comments = comment_snapshots(comments)

    def wiki_check(self, comment=None):
        """(exit code, output lines, last line) of exemption-wiki-check for the PR in the current folder."""
        options = ["--comments"]
        if comment is not None:
            digest, updated = comment.snapshot
            options = ["--comment", comment.url, "--sha256", digest, "--updated", updated]
            options.extend(value for link in comment.links for value in ("--link", link))
        done = subprocess.run([os.path.join(HERE, "exemption-wiki-check.sh"), str(self.pr), *options],
                              capture_output=True, text=True, errors="replace")
        return done.returncode, done.stdout.splitlines(), last_line(done.stderr or done.stdout)


def approval(quote, received):
    return '"%s", %s' % (quote, received)


def comment_body(quote, received, source, link, lines):
    """The exemption comment, in the installed record-exemption procedure's format."""
    return "\n".join([HEADING, "", "**Approval (product owner):**", "- " + approval(quote, received), "",
                      "**Source:** " + source, "", delivery_check.WIKI_ENTRY_LABEL + " " + link, "",
                      delivery_check.EXEMPT_LINES_LABEL, delivery_check.FENCE, *lines, delivery_check.FENCE, ""])


def parse_options(args):
    """(quote, received, source, lines) of record's options after the PR number, or None for bad arguments."""
    single, lines, index = {}, [], 0
    while index < len(args):
        if args[index] not in OPTIONS or index + 1 >= len(args):
            return None
        name, value = args[index], args[index + 1]
        if name == "--line":
            lines.append(value)
        elif name in single:
            return None
        else:
            single[name] = value
        index += 2
    return single.get("--quote"), single.get("--received"), single.get("--source"), lines


def argument_refusal(quote, received, source, lines):
    """The reason the options are refused before any call, or None."""
    if quote is None or not quote.strip():
        return "no quote"
    if '"' in quote or "\n" in quote or "\r" in quote:
        return QUOTE_CHARS
    if received is None:
        return "no received-by time"
    if not exemption_wiki_check.TIME.fullmatch(received):
        return "malformed time: %s; it must be received by HH:MM:SS EST" % esc(received)
    if not lines:
        return "no line"
    if source is None or not delivery_check.is_source_link(source):
        return "no source link"
    return None


def page_entries(text):
    return exemption_wiki_check.split_entries(text)[0]


def has_approval(entry, quote_value):
    """Whether the entry's whole **Quote:** field holds `quote_value`, `"<quote>", <received>`, as one of its approvals
    (a field may hold several, as DE-1's does)."""
    text = "\n".join(exemption_wiki_check.fields(entry).get("Quote", []))
    return quote_value in delivery_check.approval_quotes(text)


def field_text(entry, name):
    return "\n".join(exemption_wiki_check.fields(entry).get(name, [])).strip()


def spans_of(entry):
    """The `PR #<n>, task #<m>` pairs of the entry's **Spans:** field, in order."""
    return SPAN.findall(field_text(entry, "Spans"))


def block_of(entry):
    """(opening fence index, closing fence index) of the entry's exempt block: the first fence after the label, blank
    lines allowed between them, and the first closing fence after it."""
    start = label_index(entry, delivery_check.EXEMPT_LINES_FIELD)
    opening = next(index for index in range(start + 1, len(entry)) if entry[index].strip())
    close = next(index for index in range(opening + 1, len(entry)) if delivery_check.closes_fence(entry[index]))
    return opening, close


def exempt_of(entry):
    """The lines of the entry's exempt block, in order."""
    opening, close = block_of(entry)
    return entry[opening + 1:close]


def urls_of(entry):
    """The URLs of the entry's **PR comments:** field, in order."""
    return exemption_wiki_check.URL.findall(field_text(entry, "PR comments"))


def disagreement(copies):
    """(field, label) of the first copy whose Quote, Source or Until differs from the first copy's, or None; `copies`
    is [(label, entry lines)]."""
    for field in ("Quote", "Source", "Until"):
        for label, entry in copies[1:]:
            if field_text(entry, field) != field_text(copies[0][1], field):
                return field.lower(), label
    return None


def label_index(lines, name):
    """The index of the line that starts the field `name`, or None."""
    return next((index for index, line in enumerate(lines)
                 if (exemption_wiki_check.LABEL.fullmatch(line) or [None, None])[1] == name), None)


def field_end(lines, start):
    """The index after the field that starts at `start`: the next label's line, or the end."""
    return next((index for index in range(start + 1, len(lines)) if exemption_wiki_check.LABEL.fullmatch(lines[index])),
                len(lines))


def extended(lines, pairs, new_lines, urls):
    """The entry's lines with the `PR #<n>, task #<m>` `pairs`, the missing `new_lines` and the comment `urls` added, in
    the order given; whatever is already there is kept and never added twice."""
    lines = list(lines)
    spans = label_index(lines, "Spans")
    for pair in pairs:
        if pair not in lines[spans]:
            lines[spans] = lines[spans].rstrip() + ", " + pair
    opening, close = block_of(lines)
    lines[close:close] = [line for line in dict.fromkeys(new_lines) if line not in lines[opening + 1:close]]
    for url in urls:
        if url not in exemption_wiki_check.back_links(lines):
            comments = label_index(lines, "PR comments")
            last = field_end(lines, comments)
            while not lines[last - 1].strip():
                last -= 1
            lines.insert(last, "- " + url)
    return lines


def merged(copies):
    """One entry from `copies` ([entry lines], the first first): the first copy with the others' exempt lines, Spans
    pairs and PR comment URLs added, each in first-seen order."""
    entry = copies[0]
    for copy in copies[1:]:
        entry = extended(entry, spans_of(copy), exempt_of(copy), urls_of(copy))
    return entry


def fresh_entry(quote_value, source, pr, task, new_lines, url):
    """The lines of a new entry, in the page's field order, after its heading."""
    return ["", "**Quote:** " + quote_value, "", "**Source:** " + source, "", "**Spans:** PR #%d, task #%d" % (pr, task),
            "", delivery_check.EXEMPT_LINES_LABEL, delivery_check.FENCE, *new_lines, delivery_check.FENCE,
            "", "**Until:** " + UNTIL, "", "**PR comments:**",
            "- " + url]


def stamped(text, number, pr, task, quote_value, now):
    """`text` with its `Last changed` line set to `now` and one change-history row added for the entry."""
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if line.startswith("- Last changed: "):
            lines[index] = "- Last changed: " + now
            break
    start = next((index for index, line in enumerate(lines) if line == "## Change history"), None)
    if start is not None:
        end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
        rows = [index for index in range(start + 1, end) if lines[index].startswith("|")]
        if rows:
            lines.insert(rows[-1] + 1, "| %s | Recorded DE-%d for PR #%d (task #%d). | %s | %s | accepted |" % (
                now, number, pr, task, JUSTIFICATION, quote_value.replace("|", "\\|")))
    return "\n".join(lines)


def written(text, number, old, new):
    """`text` with the lines of DE-`number` replaced by `new` (`old` are its current lines; None: a new entry,
    appended at the end)."""
    if old is None:
        return text.rstrip("\n") + "\n\n## DE-%d\n" % number + "\n".join(new).rstrip("\n") + "\n"
    lines = text.split("\n")
    heading = "## DE-%d" % number
    at = next(index for index, line in enumerate(lines)
              if line == heading and lines[index + 1:index + 1 + len(old)] == old)
    lines[at + 1:at + 1 + len(old)] = new
    return "\n".join(lines)


def now_text():
    """The server's clock as the page writes it: date and minute, EST."""
    zone = datetime.timezone(datetime.timedelta(hours=-5))
    return datetime.datetime.now(zone).strftime("%Y-%m-%d %H:%M") + " EST"


def branch_page(run, branch):
    """The page's text on the open PR's branch, or None when the branch has none."""
    run.git("fetching " + esc(branch), "fetch", "-q", "origin", branch)
    if not run.git("reading " + esc(branch), "ls-tree", "FETCH_HEAD", "--", exemption_wiki_check.PAGE).strip():
        return None
    return run.git("reading " + esc(branch), "show", "FETCH_HEAD:" + exemption_wiki_check.PAGE)


def read_page():
    with open(exemption_wiki_check.PAGE, encoding="utf-8", newline="") as f:
        return f.read()


def record(pr, options):
    run = Run(pr)
    quote, received, source, lines = options
    reason = argument_refusal(quote, received, source, lines)
    if reason:
        run.refuse(reason)
    lines = list(dict.fromkeys(lines))
    data = run.gh("reading the PR", "pr", "view", str(pr), "--repo", set_status.REPOSITORY, "--json",
                  delivery_check.FIELDS)
    name, head = run.guarded("reading the PR", lambda: (data["headRefName"], data["headRefOid"]))
    unclean = run.git("checking the checkout", "status", "--porcelain").strip()
    if (unclean or run.git("checking the checkout", "branch", "--show-current").strip() != name
            or run.git("checking the checkout", "rev-parse", "HEAD").strip() != head):
        run.refuse("run in a clean checkout of PR #%d's branch %s at its head %s" % (pr, esc(name), head))
    for line in lines:
        if not delivery_check.ENTRY.fullmatch(line):
            run.refuse(NOT_EXEMPTABLE % esc(line))
    code, output, last = run.delivery_check()
    if code not in (0, 2):
        run.error("delivery-check", last)
    printed = {parsed[2] if (parsed := delivery_check.parse_report_line(line)) and parsed[0] == "exempt" else line
               for line in output}
    for line in lines:
        if line not in printed:
            run.refuse("delivery-check does not print this line at head %s: %s" % (head, esc(line)))
    task = run.guarded("reading the task", lambda: delivery_check.closed_task(data))
    record_lane = run.guarded("reading the task", lambda: delivery_check.LANE.search(set_status.issue(task)["body"]))
    lane = run.guarded("reading the task", lambda: record_lane.group(1))

    main_head = run.guarded("reading main's head",
                            lambda: set_status.gh("api", delivery_check.MAIN_HEAD)["commit"]["sha"])
    if not delivery_check.is_commit(main_head):
        run.error("reading main's head", "main's head %s isn't in this repository; fetch it" % main_head)
    owner = run.guarded("reading main's owner", lambda: delivery_check.main_owner_login(main_head))
    if owner is None:
        run.refuse("main's project.json names no productOwnerLogin")
    why = run.guarded("reading the question", lambda: answer_refusal(pr, task, owner, quote, received, source, lines))
    if why:
        run.refuse(NOT_ANSWER % (pr, why))
    comments = run.guarded("reading the comments", lambda: delivery_check.read_comments(pr))
    page = run.guarded("reading the page", read_page)
    here = page_entries(page)
    main_page = run.guarded("reading main's page", lambda: exemption_wiki_check.read_page(main_head))
    main_entries = page_entries(main_page or "")
    lacking = sorted(number for number in main_entries if number not in here)
    if lacking:
        run.refuse("the branch's wiki page lacks DE-%d from main; merge main first" % lacking[0])
    others = run.guarded("listing the open PRs", lambda: [(item["number"], item["headRefName"]) for item in set_status.gh(
        "pr", "list", "--repo", set_status.REPOSITORY, "--state", "open", "--limit", str(OPEN_LIMIT), "--json",
        "number,headRefName")])
    if len(others) >= OPEN_LIMIT:
        run.error("listing the open PRs", "the list reached its limit of %d" % OPEN_LIMIT)
    pages = [("this branch", here), ("main", main_entries)]
    for other, other_branch in others:
        if other != pr:
            pages.append((other_branch, page_entries(branch_page(run, other_branch) or "")))
    quote_value = approval(quote, received)
    found = next((number for _, entries in pages for number, entry in sorted(entries.items())
                  if has_approval(entry, quote_value)), None)
    copies = [(label, entries[found]) for label, entries in pages if found in entries]
    clash = disagreement(copies) if copies else None
    if clash:
        run.refuse("copies of DE-%d disagree on %s: %s" % (found, clash[0], esc(clash[1])))
    old = here.get(found)
    base = merged([entry for _, entry in copies]) if copies else None
    if base is not None and field_text(base, "Until") != UNTIL:
        run.refuse("DE-%d's Until doesn't cover PR #%d: %s; record the exemption under a new approval"
                   % (found, pr, esc(field_text(base, "Until"))))
    number = found or max([0, *(n for _, entries in pages for n in entries)]) + 1
    link = exemption_wiki_check.public_link(number)

    body = comment_body(quote, received, source, link, lines)
    reuse = next((comment for comment in comments if (comment["user"] or {}).get("login") == owner
                  and reusable(delivery_check.split_exemption(comment["body"] or ""), lines, approval(quote, received))
                  and link in delivery_check.wiki_links(comment["body"] or "", exact=True)), None)
    if reuse is not None:
        url = reuse["html_url"]
    else:
        url = run.guarded("posting the comment", lambda: post(pr, body))
    run.url, run.link = url, link

    if base is None:
        entry = fresh_entry(quote_value, source, pr, task, lines, url)
    else:
        entry = extended(base, ["PR #%d, task #%d" % (pr, task)], lines, [url])
    text = written(page, number, old, entry)
    if text != page:
        text = stamped(text, number, pr, task, quote_value, now_text())

        def write():
            with open(exemption_wiki_check.PAGE, "w", encoding="utf-8", newline="") as f:
                f.write(text)
        run.guarded("page write", write)
        run.git("commit", "add", "--", exemption_wiki_check.PAGE)
        run.git("commit", "commit", "-q", "-m", "[docs] Record delivery exemption DE-%d for PR #%d" % (number, pr),
                "-m", "Refs #%d\nLane: %s" % (task, lane))
        run.commit = run.git("commit", "rev-parse", "HEAD").strip()
        run.git("push", "push", "-q", "origin", "HEAD:" + name)
    code, output, last = run.delivery_check()
    if code not in (0, 2):
        run.failed("delivery-check read-back exited %d: %s" % (code, last))
    now = run.git("read-back", "rev-parse", "HEAD").strip()
    for line in lines:
        if line not in exempted(output):
            run.failed("delivery-check at head %s does not exempt %s" % (now, esc(line)))
    run.say(0, "%d lines exempt at head %s: %s -> %s" % (len(lines), now, url, link))


def github_time(value):
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


def answer_refusal(pr, task, owner, quote, received, source, lines):
    """Why `source` is not the product owner's answer on the exemption Question for PR #pr, whose first line is
    `quote`, that approves every line of `lines`, or None (#2324 criterion 9). All checks use one Question snapshot."""
    match = SOURCE_COMMENT.fullmatch(source)
    if not match or match.group(1).casefold() != set_status.REPOSITORY.casefold():
        return "not a question comment"
    number = int(match.group(2))
    try:
        question = delivery_check.read_question(number)
    except delivery_check.QuestionChanged as error:
        return str(error)
    if (question is None or question.kind != QUESTION_KIND
            or question.repository.casefold() != set_status.REPOSITORY.casefold()):
        return "not a question comment"
    title = re.escape(QUESTION_TITLE % (task, pr)) + r" \([0-9a-f]{8}\)"
    if not re.fullmatch(title, question.title or ""):
        return "wrong question"
    comment = next((found for found in question.comments if found["url"].endswith("#issuecomment-" + match.group(3))),
                   None)
    if comment is None:
        return "no answer" if not question.comments else "not a question comment"
    if (comment["author"] or {}).get("login") != owner:
        return "not by %s" % esc(owner)
    if comment["updatedAt"] != comment["createdAt"]:
        return "the answer was edited after it was posted; ask the product owner to post a new answer"
    answer = delivery_check.parse_answer(comment["body"])
    if answer is None:
        return "not an approval: reply with exactly approved or approved: followed by the approved lines"
    answer_quote, approved = answer
    if quote != answer_quote:
        return "quote not in the answer"
    answered = github_time(comment["createdAt"])
    expected = answered.astimezone(EST).strftime("received by %H:%M:%S EST")
    if received != expected:
        return "received time %s is not the answer's time %s" % (esc(received), expected)
    edited = question.last_edited
    if edited is not None and github_time(edited) > answered:
        return "the Question was edited after the answer"
    asked = delivery_check.question_entries(question.body)
    if approved is None:
        approved = asked
    for line in approved:
        if line not in asked:
            return "answer approves an unasked line: %s" % esc(line)
    for line in lines:
        if line not in asked:
            return "line not asked"
        if line not in approved:
            return "line not approved: %s" % esc(line)
    return None


def exempted(output):
    """The problem lines delivery-check's `output` prints as exempt, by whichever approved comment."""
    return {item[2] for item in map(delivery_check.parse_report_line, output) if item and item[0] == "exempt"}


def reusable(split, lines, approval_line):
    """Whether the parsed comment has the given lines and approval."""
    return split is not None and split[0] == lines and "- " + approval_line in split[1]


def post(pr, body):
    """The new comment's URL."""
    with tempfile.TemporaryDirectory(prefix="record-exemption-") as folder:
        path = os.path.join(folder, "body.md")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(body)
        return set_status.gh("api", "repos/%s/issues/%d/comments" % (set_status.REPOSITORY, pr), "-X", "POST", "-F",
                             "body=@" + path)["html_url"]


def verify_head(run):
    """The PR head against which delivery-check reports the entries."""
    data = run.gh("reading the PR", "pr", "view", str(run.pr), "--repo", set_status.REPOSITORY, "--json",
                  delivery_check.FIELDS)
    return run.guarded("reading the PR", lambda: data["headRefOid"])


def comment_snapshots(comments):
    """Index each comment's identity and digest by its URL."""
    return {comment["html_url"]: (comment.get("id"), delivery_check.comment_digest(comment))
            for comment in comments}


def owner_comments(run):
    """The product owner's exemption comments, in delivery-check order."""
    main_head = run.guarded("reading main's head",
                            lambda: set_status.gh("api", delivery_check.MAIN_HEAD)["commit"]["sha"])
    owner = run.guarded("reading main's owner", lambda: delivery_check.main_owner_login(main_head))
    comments = run.guarded("reading the comments", lambda: delivery_check.read_comments(run.pr))
    run.verification_comments = comment_snapshots(comments)
    # A candidate comment by another account is skipped (delivery-check prints it as ignored, #2324 criterion 7).
    found = [comment for comment in comments if owner is not None
             and delivery_check.split_exemption(comment["body"] or "") is not None
             and (comment["user"] or {}).get("login") == owner]
    if not found:
        run.refuse("no exemption comment by %s" % esc(owner))
    return found


def comment_format_problem(entries, missing, links):
    """The first format refusal in the parsed comment, if any."""
    if missing:
        return "no " + missing[0]
    for entry in entries:
        if not delivery_check.ENTRY.fullmatch(entry):
            return "not exemptable: " + esc(entry)
    if not links:
        return "no wiki entry link"
    for link in links:
        if not exemption_wiki_check.LINK.fullmatch(link):
            return "malformed wiki entry link: " + esc(link)
    return None


class CheckedComment(NamedTuple):
    url: str
    disposition: str
    refusal: str
    entries: list
    links: list
    snapshot: tuple


def comment_checks(run, head, printed):
    """Yield each comment's verification result, links and number of applied entries."""
    comments = owner_comments(run)
    owned = {comment["html_url"] for comment in comments}
    applied = unused = None
    for comment in comments:
        url = comment["html_url"]
        entries, missing = delivery_check.parse_exemption(comment["body"] or "")
        links = delivery_check.wiki_links(comment["body"] or "")
        snapshot = delivery_check.comment_digest(comment)
        reason = comment_format_problem(entries, missing, links)
        if reason:
            yield CheckedComment(url, "refused", "refused: comment %s: %s" % (url, reason), entries, links, snapshot), 0
            continue
        if printed is None:
            code, printed, last = run.delivery_check()
            if code not in (0, 2):
                run.error("delivery-check", last)
        if applied is None:
            claims = claimed_entries(printed)
            applied = {(source, entry) for kind, source, entry in claims if kind == "applied" and source in owned}
            unused = {(source, entry) for kind, source, entry in claims if kind == "unused"}
        covered = {entry for _, entry in applied}
        for entry in entries:
            if entry not in covered and (url, entry) not in unused:
                reason = "refused: comment %s: delivery-check at head %s does not exempt %s" % (url, head, esc(entry))
                yield CheckedComment(url, "refused", reason, entries, links, snapshot), 0
                break
        else:
            count = sum((url, entry) in applied for entry in entries)
            yield CheckedComment(url, "passed", None, entries, links, snapshot), count


def verify_comments(pr, printed, head=None, run=None):
    """Return the outcome and parsed links of each owner exemption comment."""
    run = run or Run(pr)
    return [result for result, _ in comment_checks(run, head or verify_head(run), printed)]


def verify(pr, *, results=False, printed=None, head=None, run=None):
    """Verify a PR, returning per-comment results for the train or reporting the CLI verdict."""
    if results:
        return verify_comments(pr, printed, head, run)
    run = Run(pr)
    head = verify_head(run)
    shown, total = [], 0
    for comment, count in comment_checks(run, head, None):
        if comment.disposition == "refused":
            run.say(2, comment.refusal)
        total += count
        shown.append("%s -> %s" % (comment.url, ", ".join(comment.links)))
    run.say(0, "%d lines exempt at head %s: %s" % (total, head, "; ".join(shown)))


class Verdict:
    """One PR's train result: its state (joins, drop or error), the lines it prints, its exemption log entries
    [(disposition, commit, comment URL, subject, reason)], its drop problems, the entries that need a product-owner exemption, and the PR
    data read for the --apply step."""

    def __init__(self, pr):
        self.pr, self.state, self.lines, self.log, self.problems, self.needs = pr, None, [], [], [], []
        self.data, self.head = None, None

    def say(self, text):
        self.lines.append("verify-train: PR #%d: %s" % (self.pr, text))

    def error(self, detail):
        self.state = "error"
        self.say("error: " + detail)


def stop_text(pr, stop):
    """A Stop's line without its `record-exemption: PR #<pr>: ` prefix."""
    prefix = "record-exemption: PR #%d: " % pr
    return stop.line[len(prefix):] if stop.line.startswith(prefix) else stop.line


def claimed_entries(output):
    """[(kind, url, entry)] of delivery-check's exempt and unused lines, in order; kind is applied or unused."""
    kinds = {"exempt": "applied", "unused": "unused"}
    return [(kinds[item[0]], item[1], item[2]) for item in map(delivery_check.parse_report_line, output)
            if item and item[0] in kinds]


def commit_of(text, head):
    """The first commit token in the text, or the PR head's first eight hex digits."""
    match = COMMIT.search(text)
    return match.group(1) if match else head[:8]


def refusal_log(output, head, refused, error=None):
    """The `refused` log entries of delivery-check's refused and ignored lines."""
    reasons = {}
    for url, entry, reason in filter(None, map(delivery_check.refusal_details, output)):
        reasons.setdefault((url, entry), []).append(reason)
    log = []
    for (url, entry), details in reasons.items():
        if entry is not None:
            details.extend(refused.get(url, ()))
        commit = head[:8] if entry is None else commit_of(entry, head)
        log.append(("refused", commit, url, entry, error or joined_reasons(details)))
    return log


def joined_reasons(reasons):
    return " ; ".join(dict.fromkeys(reasons))


class Refusal(NamedTuple):
    url: str
    line: str
    reason: str
    log_comment: bool = False


def changed_comments(original, observed):
    """Names from delivery-check's read whose body, timestamp or URL changed."""
    by_id = {identity: url for url, (identity, _) in observed.items() if identity is not None}
    changed = {}
    for url, (identity, digest) in original.items():
        current = by_id.get(identity, url)
        if current in observed and (current != url or observed[current][1] != digest):
            changed[url] = current
    return changed


def owner_checks(run, printed, claimed, head=None, original=None):
    """Return the verified comments, refusals and read errors in check order."""
    comments, diagnostics, errors = [], [], {}
    try:
        comments = verify(run.pr, results=True, printed=printed, head=head, run=run)
    except Stop as stop:
        line = stop_text(run.pr, stop)
        if stop.code == 3:
            errors[None] = line
        else:
            diagnostics.append(Refusal(None, line, line.removeprefix("refused: "), True))
    changed = changed_comments(original, run.verification_comments) if original else {}
    changed_urls = set(changed.values())
    comments = [comment for comment in comments if comment.url not in changed_urls
                and (not original or comment.url in original)]
    for url in changed:
        reason = exemption_wiki_check.CHANGED
        diagnostics.append(Refusal(url, "refused: comment %s: %s" % (url, reason), reason))
    for comment in comments:
        if comment.disposition == "refused":
            diagnostics.append(Refusal(comment.url, comment.refusal, comment.refusal.removeprefix("refused: ")))
    passed = [comment for comment in comments if comment.disposition == "passed"]
    for comment in passed or [None]:
        code, output, last = run.wiki_check(comment)
        if code not in (0, 2):
            errors.setdefault(comment.url if comment else None, "error: " + last)
        if code == 2:
            diagnostics.extend(wiki_diagnostics(output, comment))
    if not errors:
        verified = {comment.url: set(comment.entries) for comment in comments}
        missing = dict.fromkeys(url for _, url, entry in claimed
                                if url not in changed and entry not in verified.get(url, ()))
        for url in missing:
            reason = exemption_wiki_check.CHANGED if url in verified else exemption_wiki_check.MISSING_COMMENT
            diagnostics.append(Refusal(url, None, reason))
    return comments, diagnostics, errors


def wiki_diagnostics(output, comment):
    """Attribute a wiki result to the checked comment when its link or URL matches."""
    holders = wiki_holders([comment]) if comment is not None else {}
    for line in output:
        match = WIKI_REFUSAL.fullmatch(line)
        if not match:
            continue
        link, reason = match.groups()
        if reason in (exemption_wiki_check.CHANGED, exemption_wiki_check.MISSING_COMMENT):
            yield Refusal(link, line, reason)
        else:
            named = COMMENT_URL.search(reason)
            url = (comment.url if comment is not None and refuses(line, comment.url, holders)
                   else named.group(0) if named else None)
            yield Refusal(url, line, "%s: %s" % (link, reason), True)


def wiki_holders(comments):
    """Map wiki links to the comment URLs that held them during verification."""
    holders = {}
    for comment in comments:
        for link in comment.links or ["none"]:
            holders.setdefault(link or "(empty)", []).append(comment.url)
    return holders


def refuses(line, url, holders):
    """Whether a wiki refusal names this comment or, when it names only a link, this comment holds the link."""
    link, reason = WIKI_REFUSAL.fullmatch(line).groups()
    named = COMMENT_URL.search(reason)
    if named:
        return named.group(0) == url
    return url in holders.get(link, ())


def logged_entries(head, output, claimed, comments, diagnostics, errors):
    """The final entry log, applied entries and delivery problems restored after a refusal."""
    refused = {}
    for item in diagnostics:
        if item.url is not None:
            refused.setdefault(item.url, []).append(item.reason)
    error = next(iter(errors.values()), None)
    log = refusal_log(output, head, refused)
    represented = {(url, subject) for _, _, url, subject, _ in log}
    problems = dict.fromkeys(entry for kind, _, entry in claimed if kind == "applied")
    approved = {}
    for _, url, entry in claimed:
        if entry in problems and not (error or url in refused):
            approved.setdefault(entry, url)
    for _, url, entry in claimed:
        if (url, entry) in represented:
            continue
        represented.add((url, entry))
        if error or url in refused:
            log.append(("refused", commit_of(entry, head), url, entry, joined_reasons(refused.get(url, ()))))
        else:
            kind = "applied" if entry in approved else "unused"
            source = "approved " + url if kind == "applied" else url
            log.append((kind, commit_of(entry, head), url, entry, "%s (%s)" % (entry, source)))
    for comment in comments:
        url = comment.url
        if (error or url in refused) and exemption_wiki_check.CHANGED not in refused.get(url, ()):
            for entry in comment.entries:
                if (url, entry) not in represented:
                    represented.add((url, entry))
                    log.append(("refused", commit_of(entry, head), url, entry, joined_reasons(refused.get(url, ()))))
    for item in diagnostics:
        if item.log_comment:
            log.append(("refused", head[:8], item.url or "none", None, item.reason))
    if error:
        if None not in errors:
            log.extend(("refused", head[:8], comment.url, None, "") for comment in comments)
        log = [("refused", commit, url, entry, errors.get(url, error)) for _, commit, url, entry, _ in log]
    exempt = [(approved[entry], entry) for entry in problems if entry in approved]
    restored = [entry for entry in problems if entry not in approved]
    return log, exempt, restored, refused


def train_pr(pr):
    """The Verdict of one PR of the train (#2324): delivery-check, and verify and exemption-wiki-check for any claimed
    exemption, with the exemption log of its final disposition."""
    run, verdict = Run(pr), Verdict(pr)
    try:
        verdict.data = run.gh("reading the PR", "pr", "view", str(pr), "--repo", set_status.REPOSITORY, "--json",
                              delivery_check.FIELDS)
        verdict.head = run.guarded("reading the PR", lambda: verdict.data["headRefOid"])
    except Stop as stop:
        verdict.error(stop_text(pr, stop).replace("error: ", "", 1))
        return verdict
    head = verdict.head
    code, output, last = run.delivery_check(head)
    if code not in (0, 2):
        verdict.error(last)
        return verdict
    moved = next((reported for line in output if (reported := delivery_check.report_head(line)) and reported != head), None)
    if moved is not None:
        verdict.error("head moved from %s to %s" % (head, moved))
        return verdict
    claimed = claimed_entries(output)
    comments, diagnostics, errors = [], [], {}
    if claimed:
        comments, diagnostics, errors = owner_checks(run, output, claimed, head, run.delivery_comments)
    remaining = [line for line in output
                 if delivery_check.parse_report_line(line) is None and line != delivery_check.PASSED % (pr, head)]
    verdict.log, exempt, restored, refused = logged_entries(head, output, claimed, comments, diagnostics, errors)
    if errors:
        verdict.error(next(iter(errors.values())).removeprefix("error: "))
        return verdict
    shown = ["EXEMPT %s (approved %s)" % (entry, url) for url, entry in exempt]
    current = remaining + restored
    uncovered = dict.fromkeys(line for line in current if delivery_check.ENTRY.fullmatch(line))
    blocked = {url for disposition, _, url, entry, _ in verdict.log if disposition == "refused" and entry in uncovered}
    refusals = {}
    for item in diagnostics:
        if item.line is not None:
            refusals[item.line] = refusals.get(item.line, False) or item.url in blocked
    notes = [line for line, blocking in refusals.items() if not blocking]
    notes.extend(delivery_check.whole_comment_notes(output, current, refused))
    if not current:
        verdict.state = "joins"
        if exempt:
            verdict.say("joins: %d lines exempt at head %s" % (len(exempt), head))
        else:
            verdict.say("joins: no delivery problems (head %s)" % head)
        for line in shown:
            verdict.say(line)
        for line in notes:
            verdict.say("note: " + line)
        return verdict
    verdict.state = "drop"
    for line in shown:
        verdict.say(line)
    verdict.problems = current + [line for line, blocking in refusals.items() if blocking]
    for line in verdict.problems:
        verdict.say("drop: " + line)
    for line in notes:
        verdict.say("note: " + line)
    verdict.needs = list(uncovered)
    for line in verdict.needs:
        verdict.say("needs a product-owner exemption: " + line)
    return verdict


def item_facts(task):
    """(project id, item id, Status field) of the task's item on the tracker, from one aliased GraphQL read."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    data = status_write.call(set_status.gh, "api", "graphql", "-f", "query=" + ITEM_QUERY, "-f", "owner=" + owner,
                             "-f", "name=" + name, "-F", "number=%d" % task, "-f", "projectOwner=" + set_status.OWNER,
                             "-F", "projectNumber=%s" % set_status.PROJECT, "-f", "field=" + set_status.STATUS_FIELD)
    data = data["data"]
    items = [node for node in data["repository"]["issue"]["projectItems"]["nodes"]
             if str(node["project"]["number"]) == str(set_status.PROJECT)
             and node["project"]["owner"] == {"login": set_status.OWNER}]
    if not items:
        raise set_status.Failure("#%d isn't on project %s of %s" % (task, set_status.PROJECT, set_status.OWNER))
    project = data["board"]["projectV2"]
    return project["id"], items[0]["id"], project["field"]


def drop_comment(verdict, task, train):
    """Post the drop comment on the task issue unless a comment already holds its marker line."""
    marker = delivery_check.drop_marker(verdict.head, train, verdict.problems)
    key = (verdict.head, train, delivery_check.problem_key(verdict.problems))
    if any(key in delivery_check.read_drop_markers(comment["body"])
           for comment in delivery_check.read_comments(task)):
        return
    body = "\n".join(["Delivery check drops PR #%d from %s at head %s:" % (verdict.pr, train, verdict.head), ""]
                     + ["- " + problem for problem in verdict.problems] + ["", marker, ""])
    post(task, body)


def question_body(verdict, task):
    """The exemption Question's body, in the question template's sections, with the entries in one fenced block and
    the answer form at its end."""
    return "\n".join([
        "### Question", "", "Do you approve an exemption from these delivery-check lines of PR "
        "#%d (task #%d) at head %s?" % (verdict.pr, task, verdict.head),
        "", delivery_check.FENCE, *verdict.needs, delivery_check.FENCE, "",
        "### Why it matters", "", "Without an exemption the train leaves PR #%d out." % verdict.pr, "",
        "### Options", "",
        "1. **Approve**: the document-writer records the exemption. The PR joins the train only if no delivery-check problems remain.",
        "2. **Do not approve**: the commits are fixed. Consequence: the PR stays out of the train.", "",
        "Recommended default: none.", "", "### Synthetic example", "",
        "A PR whose inherited commit lacks its Refs line.", "", "### What it blocks", "", "#%d" % task, "",
        "### Earlier product-owner words", "", "none", "",
        "### Context", "", "- Task: #%d" % task, "- PR: #%d" % verdict.pr, "- Head: %s" % verdict.head, "",
        ANSWER_FORM, ""])


def open_question(parent, title):
    """The number of an open sub-issue of `parent` titled exactly `title`, or None."""
    page = 1
    while True:
        found = set_status.gh("api", "repos/%s/issues/%d/sub_issues?per_page=100&page=%d"
                              % (set_status.REPOSITORY, parent, page))
        for sub in found:
            if sub["title"] == title and sub["state"] == "open":
                return sub["number"]
        if len(found) < 100:
            return None
        page += 1


def file_question(verdict, task, record):
    """The exit code and message for a Question found, filed or left to the product owner."""
    parent = delivery_check.parent_number(record)
    title = "%s (%s)" % (QUESTION_TITLE % (task, verdict.pr), delivery_check.problem_key(verdict.needs))
    found = open_question(parent, title)
    if found is not None:
        return 0, "question #%d already open" % found
    milestone = record.get("milestone")
    if not milestone:
        return 2, "question not filed: task #%d has no milestone" % task
    labels = [label["name"] for label in record["labels"] if label["name"].startswith(("area:", "stream:"))]
    with tempfile.TemporaryDirectory(prefix="verify-train-") as folder:
        path = os.path.join(folder, "question.md")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(question_body(verdict, task))
        command = [os.path.join(HERE, "new-issue.sh"), title, path, "Asked", "--kind", QUESTION_KIND, "--parent",
                   str(parent), "--milestone", milestone["title"]]
        for label in labels:
            command += ["--label", label]
        done = subprocess.run(command, capture_output=True, text=True, errors="replace")
    created = re.search(r"^Created #([0-9]+):", done.stdout, re.M)
    refusal = done.stderr.partition("\n")[0]
    if (done.returncode == 2 and not created and refusal.endswith("only the product owner adds anything else")
            and refusal.startswith("new-issue: Question of #%d: the parent's iteration " % parent)):
        return 2, "question not filed: %s; the product owner adds it" % refusal
    if done.returncode != 0 or not created:
        raise set_status.Failure("new-issue.sh exited %d: %s" % (done.returncode, last_line(done.stderr or done.stdout)))
    return 0, "question #%s filed" % created.group(1)


def linked_task(pr):
    """Return the Task candidate from an unambiguous link to this repository."""
    references = pr["closingIssuesReferences"]
    if len(references) > 1:
        raise set_status.Failure("closing issues are ambiguous: " + ", ".join("#%d" % ref["number"] for ref in references))
    if references:
        ref = references[0]
        repository = ref["repository"]
        slug = "%s/%s" % (repository["owner"]["login"], repository["name"])
        if slug.casefold() != set_status.REPOSITORY.casefold():
            raise set_status.Failure("closing issue %s#%d is in another repository" % (slug, ref["number"]))
        return ref["number"]
    keywords = ["#" + (match.group("number") or match.group("url_number"))
                for match in delivery_check.closing_keywords(pr["body"])]
    if len(keywords) > 1:
        raise set_status.Failure("closing keywords are ambiguous and none is linked: " + ", ".join(keywords))
    if keywords:
        raise set_status.Failure("closing Task %s is not linked as a closing issue" % keywords[0])
    raise set_status.Failure("cannot set Not Ready: no closing Task")


def closing_task(verdict, *, linked=False):
    """The closing issue number and its REST record, with a Task type required before any write."""
    if linked:
        pr = set_status.gh("pr", "view", str(verdict.pr), "--repo", set_status.REPOSITORY,
                           "--json", delivery_check.FIELDS)
        try:
            task = linked_task(pr)
        except set_status.Failure as error:
            verdict.error(str(error))
            return None, None
    else:
        task = delivery_check.closed_task(verdict.data)
    if task is None:
        return None, None
    issue = delivery_check.read_issue(task)
    if "pull_request" in issue or (issue.get("type") or {}).get("name") != delivery_check.TASK_TYPE:
        verdict.error("closing issue #%d is not a Task" % task)
        return None, None
    return task, issue


def apply_drop(verdict, train, task, issue):
    """Write the drop comment, Not Ready and any Question for the validated Task."""
    drop_comment(verdict, task, train)
    project, item, field = item_facts(task)
    read = status_write.write_status(set_status.gh, project, item, field, DROP_STATUS)
    verdict.say("issue #%d set %s" % (task, read))
    if verdict.needs:
        _, message = file_question(verdict, task, issue)
        verdict.say(message)


def ask(pr):
    """File or find the same uncovered-entry Question without a train status or comment write."""
    run, verdict = Run(pr), train_pr(pr)
    if verdict.state == "error":
        run.say(3, verdict.lines[-1].split(": ", 2)[-1])
    if not verdict.needs:
        run.refuse("no uncovered exemptable delivery problems")
    task, issue = run.guarded("reading the task", lambda: closing_task(verdict))
    if verdict.state == "error":
        run.say(3, verdict.lines[-1].split(": ", 2)[-1])
    if task is None:
        run.refuse("no closing task")
    code, message = run.guarded("filing the question", lambda: file_question(verdict, task, issue))
    if code == 2:
        verdict.say(message)
        raise Stop(code, verdict.lines[-1])
    run.say(code, message)


def verify_train(prs, train, report=None):
    """Run the train's delivery-exemption step over `prs` (#2324); `train` is the --apply train name, or None (read
    only). The exit code: 0 every PR joins, 2 any drops, 3 any errored."""
    verdicts = [train_pr(pr) for pr in dict.fromkeys(prs)]
    expected_failures = (set_status.Failure, KeyError, IndexError, TypeError, AttributeError, ValueError, OSError)
    tasks = {}
    if train is not None:
        for verdict in verdicts:
            if verdict.data is None and verdict.state == "error":
                continue
            try:
                task, issue = closing_task(verdict, linked=True)
            except expected_failures as error:
                task = None
                verdict.error("cannot set Not Ready: " + last_line(error))
            if task is None:
                verdict.lines = verdict.lines[-1:]
            else:
                tasks[verdict.pr] = task, issue
    lines = [line for verdict in verdicts for line in verdict.lines]
    if train is not None:
        for verdict in verdicts:
            if verdict.state != "drop":
                continue
            verdict.lines = []
            try:
                apply_drop(verdict, train, *tasks[verdict.pr])
            except expected_failures as error:
                verdict.error("cannot set Not Ready: " + last_line(error))
            lines.extend(verdict.lines)
    logged = {}
    for verdict in verdicts:
        for disposition, commit, source, subject, reason in verdict.log:
            key = verdict.pr, commit, source, subject
            prior = logged.get(key)
            if prior is None or (disposition == "refused" and prior[0] != "refused"):
                logged[key] = disposition, [reason]
            elif prior[0] == disposition:
                prior[1].append(reason)
    for (pr, commit, source, entry), (disposition, reasons) in logged.items():
        subject = "comment" if entry is None else "entry " + esc(entry)
        lines.append("verify-train: exemption %s: PR #%d commit %s comment %s %s: %s"
                     % (disposition, pr, commit, esc(source), subject, esc(joined_reasons(reasons))))
    joined = ["#%d@%s" % (verdict.pr, verdict.head) for verdict in verdicts if verdict.state == "joins"]
    dropped = sum(verdict.state == "drop" for verdict in verdicts)
    errors = sum(verdict.state == "error" for verdict in verdicts)
    lines.append("verify-train: include: %s" % (" ".join(joined) or "none"))
    lines.append("verify-train: %d joined, %d dropped, %d errors" % (len(joined), dropped, errors))
    output = "\n".join(lines) + "\n"
    print(output, end="", flush=True)
    if report is not None:
        try:
            with open(report, "w", encoding="utf-8", newline="") as file:
                file.write("### Delivery exemptions (%s)\n\n%s" % (train or "review", output))
        except OSError as error:
            print("verify-train: error: report not written: %s: %s" % (esc(report), last_line(error.strerror or error)))
            return 3
    return 3 if errors else 2 if dropped else 0


def train_arguments(args):
    """(PR numbers, train name or None) of verify-train's arguments, or None for bad arguments."""
    train = None
    if len(args) >= 3 and args[-3:-1] == ["--apply", "--train"]:
        checked = subprocess.run(["git", "check-ref-format", "--branch", args[-1]],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if checked.returncode:
            return None
        args, train = args[:-3], args[-1]
    if not args or not all(NUMBER.fullmatch(arg) for arg in args):
        return None
    return [int(arg) for arg in args], train


def main(args):
    if args[:1] == ["verify-train"]:
        train_args, report = args[1:], None
        if len(train_args) >= 2 and train_args[-2] == "--report":
            train_args, report = train_args[:-2], train_args[-1]
        parsed = train_arguments(train_args)
        if parsed is None:
            print(USAGE)
            return 1
        return verify_train(*parsed, report=report)
    try:
        if len(args) == 2 and args[0] == "ask" and NUMBER.fullmatch(args[1]):
            ask(int(args[1]))
        if len(args) == 2 and args[0] == "verify" and NUMBER.fullmatch(args[1]):
            verify(int(args[1]))
        options = parse_options(args[2:]) if len(args) >= 2 and args[0] == "record" and NUMBER.fullmatch(args[1]) \
            else None
        if options is None:
            raise Stop(1, USAGE)
        record(int(args[1]), options)
    except Stop as stop:
        print(stop.line)
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
