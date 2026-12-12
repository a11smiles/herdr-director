"""List, for each owner-decision sentence of a pull request body, the passages of its sources that a model says may support it.
Run through provenance-locate. This docstring is the only definition of the selection rule, the request, the checks and the
exit codes. It is a locator, not a gate: nothing reads its output, and no model answer changes its exit code.

Usage: provenance-locate (--pr <n> | --claims <file>) [--json] [--max-chars <n>] [--timeout <s>]

Input, exactly one per run, as provenance-check reads it (its functions are loaded, not copied):
  --pr <n>         the pull request's body and head, read through provenance-check's Github (one gh call, rate limit
                   included), whose body provenance-claims lists with `--body-file` and `--head` (no gh call of its own);
                   the listing's `pr` is then set to <n>.
  --claims <file>  provenance-claims' JSON from a regular UTF-8 file, refused as provenance-check refuses it. With a `pr`
                   the body is that pull request's, which must match `body_sha256` (the body changed after listing is
                   exit 1). With `pr` null there is no body: the sentences offered are the distinct `sentence` values of
                   the claims, each with the `line` of its first claim, under the same rule below.
  --max-chars <n>  the input cap, a positive integer of characters (default 24000); --timeout <s>, the seconds each model
                   request may take, a positive number (default 120); --json, the output form below.
Both inputs, neither, a repeated or unknown flag, a missing value, a --max-chars that is not a positive integer, a
--timeout that is not a positive finite number, and a claims file that is missing, unreadable, not a regular file or not
UTF-8 print the usage line on stderr and exit 1 with no gh call. The checks run in the current folder's git repository.
The repository is `repository.slug` and the default branch `repository.defaultBranch` of ../project.json beside this
folder, as provenance-check reads them; a file that can't be read is exit 1. `origin/<defaultBranch>` below is that
branch's remote-tracking ref; one that does not resolve is exit 3.

Which sentences. The body is split into the sentences provenance-claims' claims use (its sentence splitter, loaded). A
sentence is selected when it holds the word `owner` (so `product owner` too) and a word of the constant DECISION_WORDS
(approved, approve, instructed, accepted, authorized, authorised, ruled, decided, exempted, exempts, agreed, confirmed),
each as a whole word (no letter, digit or `_` joined to either end; ASCII letters match in either case), and no claim of
kind `quote` starts inside the sentence. The sentences are numbered S1, S2, ... in body order. No sentence selected: the
summary line only (0 sentences), no model request, exit 0.

Which sources. For each sentence the candidate texts are, in provenance-check's search order, the pull request's own body
and comments, its closing issues and their parent chains, the issues and pull requests the claims reference (each body
and each comment, every one read once through provenance-check's Github), then the text files under .process/, .claude/
and wiki/ at `origin/<defaultBranch>` that hold the sentence's longest run of letters and digits (provenance-check's
Repository.texts, in path order). A source id is a comment's URL, an issue's or pull request's URL
(https://github.com/<slug>/issues/<n> or .../pull/<n>), or a file's `<path>`. A sentence is never a source for itself:
the pull request's own body is searched with the sentence's own span left out. Nothing is stopped at a first match.

Input cap. Texts are taken in this order: comments newest first by `createdAt`, then the bodies in the search order above,
then the files in path order. A text is added whole when the running total of characters stays within --max-chars; one
that does not fit is left out whole and the scan goes on, so nothing is cut. Each left-out source is named in the output.

The request. One request per sentence, `POST <PROVENANCE_LLM_URL>/v1/chat/completions` (a trailing `/` of the URL removed),
JSON `{"model": <PROVENANCE_LLM_MODEL>, "temperature": 0, "messages": [system, user]}`. The system message is the constant
SYSTEM_PROMPT. The user message is the sentence, then each kept source as `=== SOURCE <source id> ===` and its text. The
only settings are these environment variables; the script has no default server or model:
  PROVENANCE_LLM_URL    the server's http or https address. Unset or empty: no request is made (NOT-RUN no model
                        configured). Any other scheme or no host is exit 1 before any gh call, with a line that does not
                        repeat the value.
  PROVENANCE_LLM_MODEL  the model name sent as `model` (empty when unset).
  PROVENANCE_LLM_KEY    when set and not empty, sent as `Authorization: Bearer <key>`. It appears in no output, error
                        message, log or file: a failure reason is fixed text and a status code, never the exception, the
                        URL, a header or the reply body. Where the key appears in a string value of the output (a
                        sentence, a span, a source id, a reason) it is replaced there with `[removed]`, before the
                        output is rendered; numbers and the JSON syntax are never changed.
Requests go through urllib. --timeout is a total deadline for each request, from connecting to the last byte of the
reply. The proxy environment variables of urllib apply as usual. The key is added as an unredirected header, and no redirect is followed: a 301, 302, 303, 307 or 308 reply is NOT-RUN HTTP <code>, so the
key is sent to the configured address only.

What is kept. The reply must be a chat completion whose `choices[0].message.content` is a string. That content is JSON
`{"spans": [{"source": <source id>, "text": <words copied from that source>}]}`. A content that is not such an object
counts as one dropped `malformed`. Only the first 5 entries are considered; each further one is dropped `beyond 5`. A
considered entry is dropped as `malformed` unless it is an object with string `source` and `text`; as `empty` when its
text is empty after normalization; as `unknown source` when `source` is not an id sent in that request; as `not found`
unless provenance-check's Matcher finds the text in that source's text (exactly the three normalizations of
provenance-check, nothing else; the sentence's own span left out of the pull request's own body). Anything else is kept.
A kept span is shown with its source id; dropped text is never shown, only counted by reason.

Output. Text mode, to stdout:
  line 1            provenance-locate: candidates only; the reviewer judges whether a span supports the sentence; authorship is not checked
  per sentence      `S<k> line <n>: "<sentence>"` (whitespace collapsed, control characters removed, cut to 120 characters:
                    119 and `…` when longer), then `  CANDIDATE <source id> "<span>"` per kept span (cut to 200 the same
                    way), then `  LEFT-OUT <source id> (<n> characters)` per source the cap left out, then
                    `  NONE-FOUND (<d> dropped)` when the request ran and kept no span, or `  NOT-RUN <reason>` when it did not.
  last line         `<s> sentences, <c> candidates, <d> dropped, <r> not run`
With --json, stdout is one object, `json.dumps(..., ensure_ascii=False, indent=1)` and a newline: `header`, `pr`,
`sentences` (each `id`, `line`, `text` (whitespace collapsed, not cut), `candidates` [{`source`, `text`}], `dropped`,
`dropped_by` (a count per reason), `left_out` (source ids), `not_run` (the reason or null)) and `summary` (`sentences`,
`candidates`, `dropped`, `not_run`).
NOT-RUN reasons: `no model configured`; `connection refused`; `connection failed`; `timed out after <s>s`; `HTTP <code>`;
`reply is not a chat completion`. The run goes on with the next sentence.

Authorship. GitHub shows the product owner and the agents under the same login, so who wrote a text is not checked. The
first output line says so.

gh. Every gh call is provenance-check's (set_status.gh), the first one included (the pull request read under --pr):
a rate limit, the gate's exit 75 or GitHub's text, ends the run with exit 75 whichever call meets it, a missing issue is
a missing source, and every issue or pull request is read once. The calls are one per distinct issue or pull request
read: the pull request, its closing issues and their parents, and the issues the claims reference.

Exit codes:
  0    the run finished, whatever the model did (a sentence the model could not be asked about is NOT-RUN)
  1    bad arguments, claims input or URL scheme, or an unreadable ../project.json (one line on stderr)
  3    a gh or git call failed, returned output of the wrong shape, or the head is not in this repository
  75   rate limited
  130  interrupted by SIGINT or SIGTERM, with no traceback and the running gh or git call killed. The first statements
       install the handlers, before every other import, as provenance-check does.
"""
import _signal
from os import _exit

INTERRUPTED = 130
running = []


def interrupt(number, frame):
    try:
        for process in running:
            process.kill()
    finally:
        _exit(INTERRUPTED)


# First statements of the script, before any other import and before provenance-claims and provenance-check load, so a
# signal while the script loads exits 130 too. `_signal` is the builtin behind `signal`, which would load more first.
# provenance-check, loaded last, installs its own handlers and tracks every gh and git process, which ends the run the
# same way.
_signal.signal(_signal.SIGINT, interrupt)
_signal.signal(_signal.SIGTERM, interrupt)

import collections  # noqa: E402
import http.client  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import socket  # noqa: E402
import ssl  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unicodedata  # noqa: E402
import urllib.error  # noqa: E402
import urllib.parse  # noqa: E402
import urllib.request  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))
HEADER = ("provenance-locate: candidates only; the reviewer judges whether a span supports the sentence; "
          "authorship is not checked")
USAGE = "usage: provenance-locate (--pr <n> | --claims <file>) [--json] [--max-chars <n>] [--timeout <s>]"
DECISION_WORDS = ("approved", "approve", "instructed", "accepted", "authorized", "authorised", "ruled", "decided",
                  "exempted", "exempts", "agreed", "confirmed")
SYSTEM_PROMPT = (
    'You find the words of some source texts that support one sentence. You are given the sentence and several '
    'sources, each introduced by a line === SOURCE <source id> ===. Reply with JSON only, no other text, in exactly '
    'this form: {"spans": [{"source": "<source id>", "text": "<exact words copied from that source>"}]}. Give at most 5 '
    'spans. Copy the text of each span from its source character for character: never paraphrase, never join words '
    'from different places, never change a character. Use the source id exactly as it is shown. Reply '
    '{"spans": []} when nothing in the sources supports the sentence.')
OWNER = re.compile(r"(?<!\w)(?ai:owner)(?!\w)")
DECISION = re.compile(r"(?<!\w)(?ai:%s)(?!\w)" % "|".join(DECISION_WORDS))
TIMEOUT = re.compile(r"[0-9]+(?:\.[0-9]+)?")
FLAGS_WITH_VALUE = ("--pr", "--claims", "--max-chars", "--timeout")
DEFAULT_MAX_CHARS = 24000
DEFAULT_TIMEOUT = 120.0
MAX_SPANS = 5
SENTENCE_WIDTH = 120
SPAN_WIDTH = 200
MAX_REPLY = 8 * 1024 * 1024
CHUNK = 64 * 1024
ENDPOINT = "/v1/chat/completions"
NO_MODEL = "no model configured"
NOT_A_COMPLETION = "reply is not a chat completion"
TIMEOUTS = (socket.timeout, TimeoutError)  # one class from Python 3.10; two before

# provenance-claims first and provenance-check last: each installs its own signal handlers when it loads, and the one
# that tracks every gh and git process must be the one left in place.


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


claims = load("provenance_locate_claims", "provenance-claims.py")
check = load("provenance_locate_check", "provenance-check.py")

Source = collections.namedtuple("Source", "id text own")
Sentence = collections.namedtuple("Sentence", "line text span")
Settings = collections.namedtuple("Settings", "number path as_json max_chars timeout url model key")


def renamed(message):
    """provenance-check's own words for a refusal or failure, said as this script's."""
    if message == check.USAGE:
        return USAGE
    prefix = "provenance-check:"
    return "provenance-locate:" + message[len(prefix):] if message.startswith(prefix) else message


def arguments(argv):
    """(pr number or None, claims file or None, whether --json, the cap, the timeout), or Refused."""
    values, rest, as_json = {}, list(argv), False
    while rest:
        flag = rest.pop(0)
        if flag == "--json" and not as_json:
            as_json = True
        elif flag in FLAGS_WITH_VALUE and flag not in values and rest:
            values[flag] = rest.pop(0)
        else:
            raise check.Refused(USAGE)
    pr, path = values.get("--pr"), values.get("--claims")
    if (pr is None) == (path is None) or (pr is not None and not check.NUMBER.fullmatch(pr)):
        raise check.Refused(USAGE)
    cap, seconds = values.get("--max-chars"), values.get("--timeout")
    if cap is not None and not check.NUMBER.fullmatch(cap):
        raise check.Refused(USAGE)
    if seconds is not None and (not TIMEOUT.fullmatch(seconds) or not 0 < float(seconds) < math.inf):
        raise check.Refused(USAGE)
    return (int(pr) if pr is not None else None, path, as_json, int(cap) if cap is not None else DEFAULT_MAX_CHARS,
            float(seconds) if seconds is not None else DEFAULT_TIMEOUT)


def endpoint(base):
    """The chat completions URL of PROVENANCE_LLM_URL, None when it is unset or empty, or Refused for a bad one."""
    if not base:
        return None
    try:
        parts = urllib.parse.urlsplit(base)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:
        valid = False
    if not valid:
        raise check.Refused("provenance-locate: PROVENANCE_LLM_URL must be an http or https address with a host")
    return base.rstrip("/") + ENDPOINT


def settings(argv, environ):
    number, path, as_json, cap, seconds = arguments(argv)
    return Settings(number, path, as_json, cap, seconds, endpoint(environ.get("PROVENANCE_LLM_URL", "")),
                    environ.get("PROVENANCE_LLM_MODEL", ""), environ.get("PROVENANCE_LLM_KEY") or None)


def is_decision(text):
    return OWNER.search(text) is not None and DECISION.search(text) is not None


def body_sentences(text, slug):
    """[(start, end)] of the sentences of a body, as provenance-claims' claims find them."""
    fences, inline = claims.code_spans(text)
    pairs = claims.quote_pairs(text, fences + inline)
    protected = claims.Intervals(claims.merged([(a, b) for a, b, _, _ in pairs] + inline
                                               + [(a, b) for a, b, _, _ in claims.links(text, slug)]))
    return claims.sentences(text, protected)


def selected_from_body(checker, slug):
    quotes = [claim["start"] for claim in checker.claims if claim["kind"] == "quote"]
    found = []
    for start, end in body_sentences(checker.body, slug):
        text = checker.body[start:end]
        trimmed = text.strip()
        if trimmed and is_decision(trimmed) and not any(start <= place < end for place in quotes):
            first = start + len(text) - len(text.lstrip())
            found.append(Sentence(checker.body.count("\n", 0, first) + 1, trimmed, (first, first + len(trimmed))))
    return found


def selected_from_claims(checker):
    lines = {}
    for claim in checker.claims:
        lines.setdefault(claim["sentence"], claim["line"])
    quoted = {claim["sentence"] for claim in checker.claims if claim["kind"] == "quote"}
    return [Sentence(line, text, None) for text, line in lines.items() if text not in quoted and is_decision(text)]


def selected(checker, slug):
    return selected_from_claims(checker) if checker.body is None else selected_from_body(checker, slug)


def item_url(slug, item):
    return "https://github.com/%s/%s/%d" % (slug, "pull" if item.kind == "pr" else "issues", item.number)


def github_sources(checker, slug):
    """The comments (newest first), then the bodies, of the pull request, its closing issues and their parents, and the
    issues the claims reference. A source with no text is not one."""
    items, seen = [], set()
    for item in [*checker.own_items(), *checker.closing_items(), *checker.referenced_items()]:
        if item.number not in seen:
            seen.add(item.number)
            items.append(item)
    comments = sorted((c for item in items for c in item.comments if c.body), key=lambda c: c.created_at, reverse=True)
    return ([Source(c.url, c.body, False) for c in comments]
            + [Source(item_url(slug, item), item.body, item.number == checker.pr) for item in items if item.body])


def within_cap(sources, limit):
    """([sources kept], [sources left out]): each text whole while the total stays within the limit."""
    kept, left, total = [], [], 0
    for source in sources:
        if total + len(source.text) <= limit:
            kept.append(source)
            total += len(source.text)
        else:
            left.append(source)
    return kept, left


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: its reply is an HTTP error, so the key never goes to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


class NotRun(Exception):
    """The request could not be made or answered; the reason is fixed text."""


class Deadline:
    """The seconds one request may take in all, counted from its creation and never reset."""

    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def left(self):
        """The seconds remaining; socket.timeout, which NotRun reports as a timeout, when there are none."""
        remaining = self.end - time.monotonic()
        if remaining <= 0:
            raise socket.timeout("timed out")
        return remaining


LOOKUPS = {}  # (host, port) -> (thread, found): the one lookup in flight for that name
LOOKUPS_LOCK = threading.Lock()


def resolve(host, port, deadline):
    """socket.getaddrinfo, which has no timeout, abandoned when the deadline comes first. There is at most one lookup
    thread per host and port: a request that finds one in flight waits for it, within its own deadline, instead of
    starting another, so a stalled resolver never piles up threads. The finishing lookup removes its entry, so a later
    request looks up afresh. The abandoned lookup holds no socket; a daemon thread never delays the exit."""
    key = (host, port)
    with LOOKUPS_LOCK:
        if key not in LOOKUPS:
            found = []

            def look():
                try:
                    found.append((socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM), None))
                except Exception as error:
                    found.append((None, error))
                finally:
                    with LOOKUPS_LOCK:
                        del LOOKUPS[key]

            thread = threading.Thread(target=look, daemon=True)
            LOOKUPS[key] = (thread, found)
            thread.start()
        thread, found = LOOKUPS[key]
    thread.join(deadline.left())
    if not found:
        raise socket.timeout("timed out")
    addresses, error = found[0]
    if error is not None:
        raise error
    return addresses


class Budgeted:
    """A socket whose every blocking call first sets its timeout to what the request's deadline has left."""

    deadline = None

    def send(self, *arguments):
        self.settimeout(self.deadline.left())
        return super().send(*arguments)

    def sendall(self, *arguments):
        self.settimeout(self.deadline.left())
        return super().sendall(*arguments)

    def recv(self, *arguments):
        self.settimeout(self.deadline.left())
        return super().recv(*arguments)

    def recv_into(self, *arguments):
        self.settimeout(self.deadline.left())
        return super().recv_into(*arguments)


class DeadlineSocket(Budgeted, socket.socket):
    pass


class DeadlineSSLSocket(Budgeted, ssl.SSLSocket):
    def do_handshake(self, *arguments):
        self.settimeout(self.deadline.left())
        return super().do_handshake(*arguments)

    def read(self, *arguments):
        self.settimeout(self.deadline.left())
        return super().read(*arguments)


def bound(kind, deadline):
    """A subclass of `kind` whose instances all spend `deadline`."""
    return type(kind.__name__, (kind,), {"deadline": deadline})


def connect_within(deadline, address):
    """socket.create_connection with the name lookup and every address attempt spending the deadline."""
    host, port = address
    failure, spending = None, bound(DeadlineSocket, deadline)
    for family, kind, protocol, _, target in resolve(host, port, deadline):
        sock = None
        try:  # building the socket fails too (EAFNOSUPPORT for an address family the host lacks): go on to the next address
            sock = spending(family, kind, protocol)
            sock.settimeout(deadline.left())
            sock.connect(target)
            return sock
        except OSError as error:  # a timed-out attempt too: the next deadline.left() raises when the budget is spent
            if sock is not None:
                sock.close()
            failure = error
    raise failure or OSError("name lookup returned no address")


class Connecting:
    """An http.client connection that connects through connect_within."""

    deadline = None

    def __init__(self, *arguments, **keywords):
        super().__init__(*arguments, **keywords)
        self._create_connection = lambda address, timeout, source: connect_within(self.deadline, address)


class DeadlineHTTPConnection(Connecting, http.client.HTTPConnection):
    pass


class DeadlineHTTPSConnection(Connecting, http.client.HTTPSConnection):
    pass


class DeadlineHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def http_open(self, request):
        return self.do_open(bound(DeadlineHTTPConnection, self.deadline), request)


class DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPS through urllib's default context (certificates checked, HTTP/1.1 offered) whose TLS sockets spend the deadline."""

    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def https_open(self, request):
        context = ssl.create_default_context()
        context.set_alpn_protocols(["http/1.1"])
        context.sslsocket_class = bound(DeadlineSSLSocket, self.deadline)
        return self.do_open(bound(DeadlineHTTPSConnection, self.deadline), request, context=context)


def read_within(reply, deadline):
    """The reply's first MAX_REPLY + 1 bytes (or all of it), read in chunks with the deadline checked before each."""
    chunks, size = [], 0
    while size <= MAX_REPLY:
        deadline.left()
        chunk = reply.read(min(CHUNK, MAX_REPLY + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


def completion(request, timeout):
    """The content of the chat completion, or NotRun. No reason repeats an exception, header, URL or reply body. The
    timeout is one deadline for the whole request, from connecting to the last byte of the reply."""
    deadline = Deadline(timeout)
    opener = urllib.request.build_opener(NoRedirect, DeadlineHTTPHandler(deadline), DeadlineHTTPSHandler(deadline))
    try:
        with opener.open(request) as reply:
            raw = read_within(reply, deadline)
    except urllib.error.HTTPError as error:
        error.close()
        raise NotRun("HTTP %d" % error.code) from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            raise NotRun("connection refused") from None
        if isinstance(error.reason, TIMEOUTS):
            raise NotRun("timed out after %gs" % timeout) from None
        raise NotRun("connection failed") from None
    except TIMEOUTS:
        raise NotRun("timed out after %gs" % timeout) from None
    except (OSError, http.client.HTTPException, ValueError):
        raise NotRun("connection failed") from None
    try:
        content = json.loads(raw.decode("utf-8"))["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        raise NotRun(NOT_A_COMPLETION) from None
    if not isinstance(content, str):
        raise NotRun(NOT_A_COMPLETION)
    return content


def ask(config, sentence, sources):
    """The model's content for one sentence and the sources sent with it, or NotRun."""
    flat = " ".join(sentence.text.split())
    user = "\n\n".join(["Sentence:\n" + flat] + ["=== SOURCE %s ===\n%s" % (s.id, s.text) for s in sources])
    payload = {"model": config.model, "temperature": 0,
               "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]}
    request = urllib.request.Request(config.url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    if config.key:
        request.add_unredirected_header("Authorization", "Bearer " + config.key)
    return completion(request, config.timeout)


def judge(content, sources, excluded):
    """([kept {source, text}], {reason: count}) of the spans the model returned for the sources sent."""
    texts = {source.id: source for source in sources}
    dropped = {}

    def drop(reason, count=1):
        dropped[reason] = dropped.get(reason, 0) + count

    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        data = None
    entries = data.get("spans") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return [], {"malformed": 1}
    kept = []
    for entry in entries[:MAX_SPANS]:
        if not isinstance(entry, dict) or not isinstance(entry.get("source"), str) or not isinstance(entry.get("text"), str):
            drop("malformed")
        elif not check.normalize(entry["text"])[0].strip():
            drop("empty")
        elif entry["source"] not in texts:
            drop("unknown source")
        elif not check.Matcher({"kind": "quote", "text": entry["text"]}).spans(
                texts[entry["source"]].text, excluded if texts[entry["source"]].own else ()):
            drop("not found")
        else:
            kept.append({"source": entry["source"], "text": entry["text"]})
    if len(entries) > MAX_SPANS:
        drop("beyond %d" % MAX_SPANS, len(entries) - MAX_SPANS)
    return kept, dropped


def locate_sentence(number, sentence, base, checker, config):
    """The result of one sentence: its sources are chosen, the model is asked, and its spans are checked."""
    matcher = check.Matcher({"kind": "quote", "text": sentence.text})
    files = [Source(path, text, False) for path, text in checker.repo.texts(matcher)]
    sent, left = within_cap(base + files, config.max_chars)
    sizes = {source.id: len(source.text) for source in left}
    result = {"id": "S%d" % number, "line": sentence.line, "text": " ".join(sentence.text.split()), "candidates": [],
              "dropped": 0, "dropped_by": {}, "left_out": list(sizes), "not_run": None}
    if config.url is None:
        result["not_run"] = NO_MODEL
        return result, sizes
    try:
        content = ask(config, sentence, sent)
    except NotRun as reason:
        result["not_run"] = str(reason)
        return result, sizes
    result["candidates"], result["dropped_by"] = judge(content, sent, [sentence.span] if sentence.span else [])
    result["dropped"] = sum(result["dropped_by"].values())
    return result, sizes


def remover(key):
    """A function that replaces the key with `[removed]` in a string; no key: the string as it is."""
    return (lambda text: text.replace(key, "[removed]")) if key else (lambda text: text)


def shown(text, width, hide):
    """The text on one line, control characters removed, the key hidden, cut to the width with an ellipsis."""
    flat = hide("".join(c for c in " ".join(text.split()) if unicodedata.category(c) != "Cc"))
    return flat if len(flat) <= width else flat[:width - 1] + "…"


def summary_of(results):
    return {"sentences": len(results), "candidates": sum(len(r["candidates"]) for r in results),
            "dropped": sum(r["dropped"] for r in results), "not_run": sum(r["not_run"] is not None for r in results)}


def render_text(results, sizes, hide):
    lines = [HEADER]
    for index, result in enumerate(results):
        lines.append('%s line %d: "%s"' % (result["id"], result["line"], shown(result["text"], SENTENCE_WIDTH, hide)))
        lines.extend('  CANDIDATE %s "%s"' % (hide(c["source"]), shown(c["text"], SPAN_WIDTH, hide))
                     for c in result["candidates"])
        lines.extend("  LEFT-OUT %s (%d characters)" % (hide(source), sizes[index][source])
                     for source in result["left_out"])
        if result["not_run"] is not None:
            lines.append("  NOT-RUN " + hide(result["not_run"]))
        elif not result["candidates"]:
            lines.append("  NONE-FOUND (%d dropped)" % result["dropped"])
    total = summary_of(results)
    lines.append("%d sentences, %d candidates, %d dropped, %d not run" % (
        total["sentences"], total["candidates"], total["dropped"], total["not_run"]))
    return "\n".join(lines) + "\n"


def hidden(result, hide):
    """The result with the key hidden in its string values (the text, the sources, the left-out ids, the reason)."""
    return dict(result, text=hide(result["text"]),
                candidates=[{"source": hide(c["source"]), "text": hide(c["text"])} for c in result["candidates"]],
                left_out=[hide(source) for source in result["left_out"]],
                not_run=None if result["not_run"] is None else hide(result["not_run"]))


def render_json(pr, results, hide):
    document = {"header": HEADER, "pr": pr, "sentences": [hidden(r, hide) for r in results],
                "summary": summary_of(results)}
    return json.dumps(document, ensure_ascii=False, indent=1) + "\n"


def listed_claims(github, number):
    """The claims document of pull request `number`, whose body and head are read through provenance-check's Github (a
    rate limit there is always seen) and listed by provenance-claims from a body file, which makes no gh call."""
    item = github.item(number)
    if item is None or item.kind != "pr":
        raise check.Unreadable("provenance-check: PR #%d can't be read" % number)
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "body.md")
        try:
            with open(path, "wb") as f:
                f.write(item.body.encode("utf-8"))
        except UnicodeEncodeError:
            raise check.Unreadable("provenance-check: the body of PR #%d is not valid text" % number) from None
        done = subprocess.run([sys.executable, "-I", "-B", check.CLAIMS_SCRIPT, "--body-file", path, "--head", item.head],
                              capture_output=True)
    if done.returncode != 0:
        raise check.Unreadable("provenance-check: " + done.stderr.decode("utf-8", "replace").strip())
    try:
        document = json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        raise check.Unreadable("provenance-check: provenance-claims printed output that is not JSON") from None
    document["pr"] = number
    return document


def locate(delivery, config, slug, branch, question):
    """(the pull request number of the claims, the result of each selected sentence, the sizes of its left-out sources)."""
    failures = delivery.set_status
    github = check.Github(slug, failures.gh, failures)
    document = check.validate(listed_claims(github, config.number) if config.number is not None
                              else check.read_claims_file(config.path))
    checker = check.Checker(document, github, check.Repository(delivery, branch), slug, question)
    checker.prepare(read_pull_request=True)
    found = selected(checker, slug)
    base = github_sources(checker, slug) if found else []
    located = [locate_sentence(number, sentence, base, checker, config) for number, sentence in enumerate(found, 1)]
    return document["pr"], [result for result, _ in located], [sizes for _, sizes in located]


def guarded(delivery, config, slug, branch, question):
    """locate, with set_status's failures turned into provenance-check's."""
    failures = delivery.set_status
    try:
        return locate(delivery, config, slug, branch, question)
    except failures.RateLimited as error:
        raise check.RateLimited(" ".join(str(error).split())) from None
    except failures.Failure as error:
        raise check.Unreadable("provenance-check: " + " ".join(str(error).split())) from None


def main(argv, environ):
    try:
        config = settings(argv, environ)
        slug, branch, question = check.project()
        pr, results, sizes = guarded(check.load_delivery(), config, slug, branch, question)
    except check.Refused as refused:
        print(renamed(str(refused)), file=sys.stderr)
        return 1
    except check.RateLimited as limited:
        print("provenance-locate: rate limited: %s" % limited, file=sys.stderr)
        return 75
    except check.Unreadable as unreadable:
        print(renamed(str(unreadable)), file=sys.stderr)
        return 3
    hide = remover(config.key)
    output = render_json(pr, results, hide) if config.as_json else render_text(results, sizes, hide)
    sys.stdout.flush()
    sys.stdout.buffer.write(output.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
