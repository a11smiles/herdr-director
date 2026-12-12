"""Tests for ../provenance-locate. Each test runs the wrapper from a copy of the scripts it needs, built once in a temporary
tree beside a fixture .process/project.json (slug example/repo), inside a temporary git repository the test builds, with
the fake gh of provenance-check (fake-gh-provenance-check/) first on PATH and a fake model server (http.server on
127.0.0.1, a port chosen at run time, started by the test) as the chat endpoint. No test reaches any other host: the
proxy variables are cleared and the model name is test-model. The python3 the wrapper runs is this runner's own
interpreter.

Usage: python3 -I -B run_provenance_locate.py
"""
import ast
import errno
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest.mock
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
PROCESS = os.path.dirname(SCRIPTS)
CHECKOUT = os.path.dirname(PROCESS)
FAKE_GH = os.path.join(HERE, "fake-gh-provenance-check")
FIXTURE = os.path.join(PROCESS, "project", "tests", "provenance-claims", "pr-2346-body.md")
SLUG = "example/repo"
PROJECT = {"repository": {"host": "github", "slug": SLUG, "defaultBranch": "main"},
           "labels": {"type": ["enhancement", "bug", "debt"], "question": "question"}}
HEADER = ("provenance-locate: candidates only; the reviewer judges whether a span supports the sentence; "
          "authorship is not checked")
USAGE = "usage: provenance-locate (--pr <n> | --claims <file>) [--json] [--max-chars <n>] [--timeout <s>]"
PR = 7
MODEL = "test-model"
KEY = "sk-test-0123456789abcdef"
PROXIES = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY")
COPIED = [(".process/scripts", name) for name in ("provenance-locate", "provenance-locate.py", "provenance-check",
                                                 "provenance-check.py", "provenance-claims", "provenance-claims.py",
                                                 "commit-check.py", "set_status.py", "criteria.py", "train_project.py", "board.py",
                                                 "gh_process.py")] + [
    (".claude/scripts", name) for name in ("delivery_check.py", "start_task.py", "select_next.py",
                                          "resume_check.py", "set_status.py")]
DECISION_WORDS = ["approved", "approve", "instructed", "accepted", "authorized", "authorised", "ruled", "decided",
                  "exempted", "exempts", "agreed", "confirmed"]
SENTENCE_LINE = re.compile(r'^S([0-9]+) line ([0-9]+): "(.*)"$')
SUMMARY = re.compile(r"^([0-9]+) sentences, ([0-9]+) candidates, ([0-9]+) dropped, ([0-9]+) not run$")
SOURCE_LINE = re.compile(r"^=== SOURCE (.+) ===$", re.MULTILINE)
DOC = "Decision log.\nThe quarterly refactoring was reviewed by the team.\n"
BODY = "The product owner approved the quarterly refactoring.\n"
SENTENCE = "The product owner approved the quarterly refactoring."
PR_URL = "https://github.com/%s/pull/%d" % (SLUG, PR)

TREE = None
REPO = None
SCRATCH = None


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, HOME=SCRATCH,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
               GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), done.stderr))
    return done.stdout.strip()


def put(root, path, text):
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(text)


def build_repo(root):
    """One commit holding the searched folders; origin/main is that commit, and it is the head of every pull request."""
    git(root, "init", "-q", "-b", "main")
    put(root, ".process/doc.md", DOC)
    put(root, ".claude/notes.md", "unrelated notes\n")
    put(root, "wiki/page.md", "plain page\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    head = git(root, "rev-parse", "HEAD")
    git(root, "update-ref", "refs/remotes/origin/main", head)
    return {"H": head}


def build_tree(root):
    for folder, name in COPIED:
        os.makedirs(os.path.join(root, folder), exist_ok=True)
        source = os.path.join(CHECKOUT, folder, name)
        if os.path.exists(source):  # a missing provenance-locate is each test's own failure, not the module's
            shutil.copy2(source, os.path.join(root, folder, name))
    shutil.copytree(os.path.join(CHECKOUT, ".claude", "hooks", "lib"), os.path.join(root, ".claude", "hooks", "lib"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    with open(os.path.join(root, ".process", "project.json"), "w", encoding="utf-8") as f:
        json.dump(PROJECT, f)


def setUpModule():
    global TREE, REPO, SCRATCH
    SCRATCH = tempfile.mkdtemp(prefix="provenance-locate-")
    TREE = os.path.join(SCRATCH, "tree")
    os.mkdir(TREE)
    build_tree(TREE)
    root = os.path.join(SCRATCH, "repo")
    os.mkdir(root)
    REPO = {"root": root, **build_repo(root)}
    REPO["plain"] = os.path.join(SCRATCH, "plain")
    os.mkdir(REPO["plain"])


def tearDownModule():
    shutil.rmtree(SCRATCH, True)


def issue(body="", parent=None, comments=()):
    return {"kind": "issue", "state": "OPEN", "body": body, "labels": [], "parent": parent, "comments": list(comments)}


def pull(body="", closing=(), comments=()):
    return {"kind": "pr", "state": "OPEN", "body": body, "labels": [], "head": REPO["H"], "closing": list(closing),
            "comments": list(comments)}


def note(body, ident, created, number=PR):
    """A comment as the issue read lists it."""
    return {"body": body, "createdAt": created, "url": link(number, ident)}


def link(number, ident):
    return "https://github.com/%s/issues/%d#issuecomment-%d" % (SLUG, number, ident)


def completion(content):
    return {"raw": json.dumps({"choices": [{"message": {"content": content}}]})}


def spans(*pairs):
    """A model reply that lists (source id, text) spans."""
    return completion(json.dumps({"spans": [{"source": source, "text": text} for source, text in pairs]}))


def free_port():
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))
        return bound.getsockname()[1]


class Model:
    """The fake chat endpoint: records every request and answers from `replies` (the last one repeats). A reply is a dict
    with `raw` (the body text), optionally `status` (default 200), `delay` (seconds before it answers), `body_delay`
    (seconds between the headers and the body) and `location` (a redirect's Location header). `trickle` is
    (part, bytes, seconds): the status line and headers ("head") or the body ("body") go out that many bytes at a time, with
    that many seconds between the pieces, each piece small and each pause short."""

    def __init__(self, replies):
        self.replies, self.requests = list(replies), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                index = len(outer.requests)
                outer.requests.append({"method": self.command, "path": self.path, "body": json.loads(raw) if raw else None,
                                       "headers": {name.lower(): value for name, value in self.headers.items()},
                                       "at": time.monotonic()})
                reply = outer.replies[min(index, len(outer.replies) - 1)]
                time.sleep(reply.get("delay", 0))
                try:
                    data = reply["raw"].encode("utf-8")
                    part, size, pause = reply.get("trickle", (None, 0, 0))
                    if part == "head":
                        head = "HTTP/1.0 %d OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % (
                            reply.get("status", 200), len(data))
                        self.trickled(head.encode("utf-8"), size, pause)
                        self.wfile.write(data)
                        return
                    self.send_response(reply.get("status", 200))
                    self.send_header("Content-Type", "application/json")
                    if "location" in reply:
                        self.send_header("Location", reply["location"])
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    time.sleep(reply.get("body_delay", 0))
                    if part == "body":
                        self.trickled(data, size, pause)
                    else:
                        self.wfile.write(data)
                except OSError:  # the client gave up (a timeout test)
                    pass

            def trickled(self, data, size, pause):
                for start in range(0, len(data), size):
                    if start:
                        time.sleep(pause)
                    self.wfile.write(data[start:start + size])
                    self.wfile.flush()

            do_GET = do_POST  # a redirect that follows a 301, 302 or 303 turns the POST into a GET

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Result:
    def __init__(self, process, calls, requests):
        self.code, self.out, self.err = process.returncode, process.stdout, process.stderr
        self.calls, self.requests = calls, requests
        self.lines = self.out.splitlines()

    def json(self):
        try:
            return json.loads(self.out)
        except ValueError:
            raise AssertionError("stdout is not JSON:\n%s%s (exit %d)" % (self.out, self.err, self.code)) from None

    def sentences(self):
        """[(k, line, text)] of the S lines."""
        return [(int(m.group(1)), int(m.group(2)), m.group(3)) for m in map(SENTENCE_LINE.match, self.lines) if m]

    def summary(self):
        match = SUMMARY.match(self.lines[-1]) if self.lines else None
        if match is None:
            raise AssertionError("no summary line in:\n%s%s (exit %d)" % (self.out, self.err, self.code))
        return tuple(int(n) for n in match.groups())

    def under(self, prefix):
        """The lines that start with `prefix`."""
        return [line for line in self.lines if line.startswith(prefix)]


def sources_sent(request):
    return SOURCE_LINE.findall(request["body"]["messages"][1]["content"])


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="case-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.log = os.path.join(self.root, "gh.log")
        self.state_path = os.path.join(self.root, "state.json")

    def env(self, **extra):
        env = dict(os.environ, PATH=os.pathsep.join([FAKE_GH, self.bin, os.environ.get("PATH", "")]),
                   FAKE_GH_STATE=self.state_path, FAKE_GH_LOG=self.log, HOME=SCRATCH, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1")
        for name in ("FAKE_GH_HANG", "FAKE_GH_PID", "FAKE_GH_BODY_CHANGED", "PROVENANCE_LLM_URL", "PROVENANCE_LLM_MODEL",
                     "PROVENANCE_LLM_KEY", *PROXIES):
            env.pop(name, None)
        env.update(extra)
        return env

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def wrapper(self):
        path = os.path.join(TREE, ".process", "scripts", "provenance-locate")
        if not os.path.exists(path):
            self.fail("provenance-locate is missing: %s" % path)
        return path

    def listing(self, body, pr, head):
        """The claims document the copied provenance-claims lists for `body`, with `pr` and `head` set."""
        path = os.path.join(self.root, "body.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        done = subprocess.run([sys.executable, "-I", "-B", os.path.join(TREE, ".process", "scripts", "provenance-claims.py"),
                               "--body-file", path], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        document = json.loads(done.stdout)
        document["pr"], document["head"] = pr, head
        return document

    def start_model(self, replies):
        model = Model(replies)
        self.addCleanup(model.close)
        return model

    def state(self, items, **extra):
        data = {"slug": SLUG, "items": {str(number): value for number, value in items.items()}}
        data.update(extra)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def run_case(self, body=BODY, comments=(), items=None, closing=(), replies=None, url="model", key=None, args=(),
                 mode="pr", pr=PR, state=None, env=None, as_json=False, cwd=None, timeout=60):
        """Runs the wrapper on the pull request `pr` (read through the fake gh, holding `body` and `comments`, plus
        `items`), by `--pr` or by a claims file (`mode` "claims"; `pr` None lists a body file: no pull request). `replies`
        starts the fake model, whose address is PROVENANCE_LLM_URL unless `url` is given (a string, or None: unset)."""
        if os.path.exists(self.log):
            os.remove(self.log)
        everything = {} if pr is None else {pr: pull(body, closing, comments)}
        everything.update(items or {})
        self.state(everything, **(state or {}))
        model = self.start_model(replies) if replies is not None else None
        if url == "model":
            url = model.url if model else None
        settings = {"PROVENANCE_LLM_MODEL": MODEL}
        if url is not None:
            settings["PROVENANCE_LLM_URL"] = url
        if key is not None:
            settings["PROVENANCE_LLM_KEY"] = key
        settings.update(env or {})
        if mode == "pr":
            arguments = [self.wrapper(), "--pr", str(pr)]
        else:
            path = os.path.join(self.root, "claims.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.listing(body, pr, REPO["H"] if pr is not None else None), f)
            arguments = [self.wrapper(), "--claims", path]
        arguments += list(args) + (["--json"] if as_json else [])
        process = subprocess.run(arguments, cwd=cwd or REPO["root"], env=self.env(**settings), capture_output=True,
                                 text=True, timeout=timeout)
        return Result(process, self.calls(), model.requests if model else [])


def comment_with(text, ident=1, created="2026-11-20T10:00:00Z"):
    return note("Chat log: the owner said, %s then left." % text, ident, created)


class SelectionTests(Case):
    """Criterion 2: which sentences."""

    def test_pr_2346_fixture_selects_both_sentences(self):
        with open(FIXTURE, encoding="utf-8") as f:
            body = f.read()
        result = self.run_case(body, pr=2346, args=["--max-chars", "1000"])
        self.assertEqual(result.code, 0, result.err)
        promotion = ("Promotion: **explicitly authorized by the product owner after review of the completed matrix and "
                     "isolated aggregate result**.")
        self.assertEqual(result.sentences(), [
            (1, 6, promotion[:119] + "…"),
            (2, 16, "Culprit PRs: none confirmed; the owner accepted the recorded stream exceptions.")])

    def test_an_owner_sentence_with_a_quote_claim_is_not_selected(self):
        body = 'The owner instructed: "ship it now".\n\nThe owner accepted the plan.\n'
        result = self.run_case(body)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.sentences(), [(1, 3, "The owner accepted the plan.")])

    def test_a_body_with_no_such_sentence_prints_0_sentences_and_makes_no_request(self):
        body = "The plan is done.\n\nThe owner is away.\n\nThe team approved the plan.\n"
        result = self.run_case(body, replies=[spans()])
        self.assertEqual((result.code, result.lines), (0, [HEADER, "0 sentences, 0 candidates, 0 dropped, 0 not run"]),
                         result.err)
        self.assertEqual(result.requests, [])

    def test_words_must_be_whole_words_and_case_is_ignored_for_ascii(self):
        body = ("The ownership approved the plan.\n\nThe owner disapproved the plan.\n\nThe OWNER Agreed to the plan.\n\n"
                "The owners approved the plan.\n\nThe owner_ approved the plan.\n\nThe product owner exempts the plan.\n")
        result = self.run_case(body)
        self.assertEqual(result.sentences(), [(1, 5, "The OWNER Agreed to the plan."),
                                              (2, 11, "The product owner exempts the plan.")])

    def test_every_decision_word_selects_a_sentence(self):
        body = "\n\n".join("The owner %s it." % word for word in DECISION_WORDS) + "\n"
        result = self.run_case(body)
        self.assertEqual([text for _, _, text in result.sentences()],
                         ["The owner %s it." % word for word in DECISION_WORDS])

    def test_a_claims_file_without_a_pr_offers_the_sentences_of_its_claims(self):
        body = "The owner approved the plan in #9.\n\nThe owner approved a thing with no claim.\n"
        result = self.run_case(body, mode="claims", pr=None, items={9: issue("plan text")})
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.sentences(), [(1, 1, "The owner approved the plan in #9.")])

    def test_a_body_changed_after_the_claims_were_listed_is_exit_1(self):
        result = self.run_case(mode="claims", state={"changed_body": {str(PR): BODY + "More.\n"}},
                               env={"FAKE_GH_BODY_CHANGED": "1"})
        self.assertEqual((result.code, result.out), (1, ""), result.err)
        self.assertIn("changed after the claims were listed", result.err)


class SourceTests(Case):
    """Criterion 3: the sources, their ids and the input cap."""

    def test_the_sources_are_comments_newest_first_then_bodies_then_files(self):
        items = {5: issue("closing issue body", parent=4, comments=[note("issue five note", 30, "2026-11-23T10:00:00Z", 5)]),
                 4: issue("parent issue body"), 9: issue("referenced issue body")}
        comments = [note("older note", 10, "2026-11-20T10:00:00Z"), note("newer note", 20, "2026-11-22T10:00:00Z")]
        body = "%s\n\nSee #9 for context.\n" % SENTENCE
        result = self.run_case(body, comments=comments, items=items, closing=[5], replies=[spans()])
        self.assertEqual(result.code, 0, result.err)
        base = "https://github.com/%s/" % SLUG
        self.assertEqual(sources_sent(result.requests[0]), [
            link(5, 30), link(PR, 20), link(PR, 10), PR_URL, base + "issues/5", base + "issues/4", base + "issues/9",
            ".process/doc.md"])

    def test_the_cap_leaves_out_whole_sources_and_names_each(self):
        comments = [note("o" * 40, 10, "2026-11-20T10:00:00Z"), note("m" * 40, 20, "2026-11-21T10:00:00Z"),
                    note("n" * 40, 30, "2026-11-22T10:00:00Z")]
        result = self.run_case(comments=comments, replies=[spans()], args=["--max-chars", "90"])
        self.assertEqual(sources_sent(result.requests[0]), [link(PR, 30), link(PR, 20)])
        self.assertEqual(result.under("  LEFT-OUT"), [
            "  LEFT-OUT %s (40 characters)" % link(PR, 10), "  LEFT-OUT %s (%d characters)" % (PR_URL, len(BODY)),
            "  LEFT-OUT .process/doc.md (%d characters)" % len(DOC)])

    def test_a_text_that_does_not_fit_is_skipped_and_the_scan_goes_on(self):
        comments = [note("o" * 15, 10, "2026-11-20T10:00:00Z"), note("m" * 50, 20, "2026-11-21T10:00:00Z"),
                    note("n" * 80, 30, "2026-11-22T10:00:00Z")]
        result = self.run_case(comments=comments, replies=[spans()], args=["--max-chars", "100"], as_json=True)
        self.assertEqual(sources_sent(result.requests[0]), [link(PR, 30), link(PR, 10)])
        self.assertEqual(result.json()["sentences"][0]["left_out"], [link(PR, 20), PR_URL, ".process/doc.md"])

    def test_a_file_without_the_longest_word_of_the_sentence_is_not_a_source(self):
        result = self.run_case(replies=[spans()])
        self.assertEqual(sources_sent(result.requests[0]), [PR_URL, ".process/doc.md"])

    def test_the_default_cap_is_24000_characters(self):
        comments = [note("c" * 20000, 10, "2026-11-20T10:00:00Z"), note("d" * 4000, 20, "2026-11-21T10:00:00Z")]
        result = self.run_case(comments=comments, replies=[spans()])
        self.assertEqual(sources_sent(result.requests[0])[:2], [link(PR, 20), link(PR, 10)])
        self.assertEqual(result.under("  LEFT-OUT")[0], "  LEFT-OUT %s (%d characters)" % (PR_URL, len(BODY)))
        comments = [note("c" * 20001, 10, "2026-11-20T10:00:00Z"), note("d" * 4000, 20, "2026-11-21T10:00:00Z")]
        result = self.run_case(comments=comments, replies=[spans()])
        self.assertEqual(sources_sent(result.requests[0])[:2], [link(PR, 20), PR_URL])
        self.assertEqual(result.under("  LEFT-OUT")[0], "  LEFT-OUT %s (20001 characters)" % link(PR, 10))

    def test_the_selected_sentence_never_supports_itself(self):
        body = "%s\n\nA plain sentence about nothing.\n" % SENTENCE
        reply = spans((PR_URL, SENTENCE))
        result = self.run_case(body, replies=[reply], as_json=True)
        sentence = result.json()["sentences"][0]
        self.assertEqual((sentence["candidates"], sentence["dropped_by"]), ([], {"not found": 1}))
        reply = spans((PR_URL, "A plain sentence about nothing."))
        result = self.run_case(body, replies=[reply], as_json=True)
        self.assertEqual(result.json()["sentences"][0]["candidates"], [{"source": PR_URL,
                                                                        "text": "A plain sentence about nothing."}])


class RequestTests(Case):
    """Criterion 4: the request."""

    def test_one_post_per_sentence_with_the_fixed_fields(self):
        body = "The owner approved the first plan.\n\nThe owner approved the second plan.\n"
        result = self.run_case(body, replies=[spans()])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(result.requests), 2)
        prompt = system_prompt()
        for request in result.requests:
            self.assertEqual((request["method"], request["path"]), ("POST", "/v1/chat/completions"))
            self.assertEqual(request["body"]["temperature"], 0)
            self.assertEqual(request["body"]["model"], MODEL)
            self.assertEqual([m["role"] for m in request["body"]["messages"]], ["system", "user"])
            self.assertEqual(request["body"]["messages"][0]["content"], prompt)
            self.assertEqual(request["headers"]["content-type"], "application/json")
            self.assertNotIn("authorization", request["headers"])
        self.assertIn("The owner approved the first plan.", result.requests[0]["body"]["messages"][1]["content"])
        self.assertIn("The owner approved the second plan.", result.requests[1]["body"]["messages"][1]["content"])

    def test_the_system_prompt_asks_for_json_spans_copied_exactly(self):
        prompt = system_prompt()
        for words in ('{"spans": [{"source": "<source id>", "text": "<exact words copied from that source>"}]}',
                      "at most 5", "character for character", '{"spans": []}'):
            self.assertIn(words, prompt)

    def test_the_key_is_sent_as_a_bearer_token_and_appears_in_no_output(self):
        comment = comment_with("approve the refactoring now")
        for as_json in (False, True):
            scenarios = {
                "kept": ([spans((link(PR, 1), "approve the refactoring now"))], "model"),
                "dropped": ([spans((link(PR, 1), "a made up passage " + KEY))], "model"),
                "unauthorized": ([{"status": 401, "raw": "bad key " + KEY}], "model"),
                "refused": ([spans()], "http://127.0.0.1:%d" % free_port()),
            }
            for name, (replies, url) in scenarios.items():
                with self.subTest(name=name, as_json=as_json):
                    result = self.run_case(comments=[comment], replies=replies, url=url, key=KEY, as_json=as_json)
                    self.assertEqual(result.code, 0, result.err)
                    self.assertNotIn(KEY, result.out)
                    self.assertNotIn(KEY, result.err)
                    if url == "model":
                        self.assertEqual(result.requests[0]["headers"]["authorization"], "Bearer " + KEY)

    def test_a_redirect_is_not_followed_and_the_key_goes_nowhere_else(self):
        elsewhere = self.start_model([spans()])
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                before = len(elsewhere.requests)
                first = self.start_model([{"status": status, "raw": "", "location": elsewhere.url + "/v1/chat/completions"}])
                result = self.run_case(url=first.url, key=KEY)
                self.assertEqual(result.code, 0, result.err)
                self.assertEqual(first.requests[0]["headers"]["authorization"], "Bearer " + KEY)
                self.assertEqual(elsewhere.requests[before:], [])
                self.assertEqual(result.under("  NOT-RUN"), ["  NOT-RUN HTTP %d" % status])
                self.assertNotIn(KEY, result.out)
                self.assertNotIn(KEY, result.err)

    def test_an_empty_key_is_not_sent(self):
        result = self.run_case(replies=[spans()], env={"PROVENANCE_LLM_KEY": ""})
        self.assertNotIn("authorization", result.requests[0]["headers"])

    def test_a_trailing_slash_and_a_path_prefix_of_the_url_are_kept_apart(self):
        model = self.start_model([spans()])
        for suffix, path in (("/", "/v1/chat/completions"), ("/prefix", "/prefix/v1/chat/completions")):
            with self.subTest(suffix=suffix):
                before = len(model.requests)
                result = self.run_case(url=model.url + suffix)
                self.assertEqual(result.code, 0, result.err)
                self.assertEqual(result.requests, [])
                self.assertEqual(model.requests[before]["path"], path)

    def test_a_url_scheme_other_than_http_is_exit_1_with_no_gh_call_and_no_echo(self):
        for url in ("ftp://127.0.0.1/model", "file:///etc/hosts", "127.0.0.1", "http://", "//127.0.0.1"):
            with self.subTest(url=url):
                result = self.run_case(url=url)
                self.assertEqual((result.code, result.out, result.calls), (1, "", []), result.err)
                self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
                self.assertNotIn(url, result.err)

    def test_https_is_accepted(self):
        result = self.run_case(url="https://127.0.0.1:%d" % free_port())
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("NOT-RUN", result.out)


class KeptTests(Case):
    """Criterion 5: what is kept."""

    def run_replies(self, *replies, comments=None, **kwargs):
        comments = comments if comments is not None else [comment_with("approve the refactoring now")]
        return self.run_case(comments=comments, replies=list(replies), as_json=True, **kwargs)

    def sentence(self, result):
        self.assertEqual(result.code, 0, result.err)
        return result.json()["sentences"][0]

    def test_a_real_span_is_kept(self):
        result = self.run_replies(spans((link(PR, 1), "approve the refactoring now")))
        sentence = self.sentence(result)
        self.assertEqual(sentence["candidates"], [{"source": link(PR, 1), "text": "approve the refactoring now"}])
        self.assertEqual((sentence["dropped"], sentence["dropped_by"], sentence["not_run"]), (0, {}, None))

    def test_a_span_that_differs_by_one_word_is_dropped_not_found_and_never_shown(self):
        result = self.run_replies(spans((link(PR, 1), "approve the refactoring later")))
        sentence = self.sentence(result)
        self.assertEqual((sentence["candidates"], sentence["dropped_by"]), ([], {"not found": 1}))
        self.assertNotIn("later", result.out)

    def test_an_invented_source_id_is_dropped_unknown_source(self):
        result = self.run_replies(spans((link(PR, 99), "approve the refactoring now")))
        self.assertEqual(self.sentence(result)["dropped_by"], {"unknown source": 1})

    def test_a_source_not_sent_because_of_the_cap_is_unknown_source(self):
        result = self.run_replies(spans((link(PR, 1), "approve the refactoring now")), args=["--max-chars", "5"])
        self.assertEqual(self.sentence(result)["dropped_by"], {"unknown source": 1})

    def test_malformed_content_is_dropped_malformed(self):
        for content in ("not json", "[]", '{"spans": "x"}', '{"other": []}', "null"):
            with self.subTest(content=content):
                sentence = self.sentence(self.run_replies(completion(content)))
                self.assertEqual((sentence["candidates"], sentence["dropped_by"], sentence["not_run"]),
                                 ([], {"malformed": 1}, None))

    def test_a_malformed_entry_is_dropped_and_the_others_are_considered(self):
        entries = [{"source": link(PR, 1)}, {"text": "x"}, "text", {"source": 3, "text": "x"},
                   {"source": link(PR, 1), "text": "approve the refactoring now"}]
        sentence = self.sentence(self.run_replies(completion(json.dumps({"spans": entries}))))
        self.assertEqual((len(sentence["candidates"]), sentence["dropped_by"]), (1, {"malformed": 4}))

    def test_an_empty_text_is_dropped_empty(self):
        sentence = self.sentence(self.run_replies(spans((link(PR, 1), ""), (link(PR, 1), " \n "))))
        self.assertEqual(sentence["dropped_by"], {"empty": 2})

    def test_only_the_first_five_spans_are_considered(self):
        words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf"]
        comment = note("Notes: " + " ".join(words) + " end.", 1, "2026-11-20T10:00:00Z")
        sentence = self.sentence(self.run_replies(spans(*[(link(PR, 1), word) for word in words]), comments=[comment]))
        self.assertEqual([c["text"] for c in sentence["candidates"]], words[:5])
        self.assertEqual((sentence["dropped"], sentence["dropped_by"]), (2, {"beyond 5": 2}))

    def test_matching_normalizes_quotes_emphasis_and_whitespace_and_nothing_else(self):
        comment = note("The owner said it’s “fine”,\n  **really**, and it_is ok.", 1, "2026-11-20T10:00:00Z")
        good = ['it\'s "fine", really, and it_is ok', "owner said it's"]
        bad = ["THE OWNER said", "it's “fine” really"]
        sentence = self.sentence(self.run_replies(spans(*[(link(PR, 1), text) for text in good + bad]),
                                                  comments=[comment]))
        self.assertEqual([c["text"] for c in sentence["candidates"]], good)
        self.assertEqual(sentence["dropped_by"], {"not found": 2})


class OutputTests(Case):
    """Criterion 6: the text and JSON output."""

    def run_fixture(self, **kwargs):
        comment = comment_with("approve the refactoring now")
        reply = spans((link(PR, 1), "approve the refactoring now"), (link(PR, 1), "an invented passage"))
        return self.run_case(comments=[comment], replies=[reply], **kwargs)

    def test_the_text_output(self):
        result = self.run_fixture()
        self.assertEqual(result.out, "\n".join([
            HEADER, 'S1 line 1: "%s"' % SENTENCE, '  CANDIDATE %s "approve the refactoring now"' % link(PR, 1),
            "1 sentences, 1 candidates, 1 dropped, 0 not run"]) + "\n")
        self.assertEqual((result.code, result.err), (0, ""))

    def test_the_json_output_is_the_same_facts_as_one_object(self):
        result = self.run_fixture(as_json=True)
        document = {"header": HEADER, "pr": PR, "sentences": [{
            "id": "S1", "line": 1, "text": SENTENCE,
            "candidates": [{"source": link(PR, 1), "text": "approve the refactoring now"}], "dropped": 1,
            "dropped_by": {"not found": 1}, "left_out": [], "not_run": None}],
            "summary": {"sentences": 1, "candidates": 1, "dropped": 1, "not_run": 0}}
        self.assertEqual(result.json(), document)
        self.assertEqual(result.out, json.dumps(document, ensure_ascii=False, indent=1) + "\n")

    def test_a_one_character_key_leaves_the_json_numbers_and_syntax_intact(self):
        result = self.run_fixture(key="1", as_json=True)
        self.assertEqual(result.code, 0, result.err)
        document = result.json()
        self.assertEqual(document["sentences"][0]["line"], 1)
        self.assertEqual(document["pr"], PR)
        self.assertEqual(document["summary"], {"sentences": 1, "candidates": 1, "dropped": 1, "not_run": 0})
        self.assertEqual(document["sentences"][0]["dropped"], 1)

    def test_a_one_character_key_leaves_the_text_numbers_intact(self):
        result = self.run_fixture(key="1")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.sentences(), [(1, 1, SENTENCE)])
        self.assertEqual(result.summary(), (1, 1, 1, 0))

    def test_a_key_inside_a_sentence_or_a_span_is_removed_from_the_text_and_the_json(self):
        body = "The product owner approved the refactoring %s today.\n" % KEY
        text = "approve the refactoring %s now" % KEY
        comment = comment_with(text)
        for as_json in (False, True):
            with self.subTest(as_json=as_json):
                result = self.run_case(body, comments=[comment], replies=[spans((link(PR, 1), text))], key=KEY,
                                       as_json=as_json)
                self.assertEqual(result.code, 0, result.err)
                self.assertNotIn(KEY, result.out)
                self.assertIn("[removed]", result.out)
                if as_json:
                    self.assertEqual(result.json()["summary"]["candidates"], 1)
                else:
                    self.assertEqual(result.summary(), (1, 1, 0, 0))

    def test_long_sentences_and_spans_are_collapsed_and_cut_with_an_ellipsis(self):
        sentence = "The owner approved " + "a very long plan that goes on " * 6 + "and\non."
        span = "q" * 300
        comment = note(span, 1, "2026-11-20T10:00:00Z")
        result = self.run_case(sentence + "\n", comments=[comment], replies=[spans((link(PR, 1), span))])
        collapsed = " ".join(sentence.split())
        self.assertEqual(result.sentences(), [(1, 1, collapsed[:119] + "…")])
        self.assertEqual(result.under("  CANDIDATE"), ['  CANDIDATE %s "%s…"' % (link(PR, 1), "q" * 199)])
        full = self.run_case(sentence + "\n", comments=[comment], replies=[spans((link(PR, 1), span))], as_json=True)
        self.assertEqual(full.json()["sentences"][0]["text"], " ".join(sentence.split()))

    def test_none_found_names_the_dropped_count(self):
        result = self.run_case(replies=[spans((link(PR, 9), "x"), (link(PR, 8), "y"))])
        self.assertEqual(result.under("  NONE-FOUND"), ["  NONE-FOUND (2 dropped)"])
        self.assertEqual(result.summary(), (1, 0, 2, 0))

    def test_a_control_character_in_a_span_is_not_printed(self):
        text = "bell\x07 and escape\x1b[31m"
        comment = note(text, 1, "2026-11-20T10:00:00Z")
        result = self.run_case(comments=[comment], replies=[spans((link(PR, 1), text))])
        self.assertNotIn("\x07", result.out)
        self.assertNotIn("\x1b", result.out)
        self.assertEqual(len(result.under("  CANDIDATE")), 1)


class NeverBlocksTests(Case):
    """Criterion 7: a model that fails never fails the run."""

    def test_an_unset_or_empty_url_is_not_run_no_model_configured(self):
        for url in (None, ""):
            with self.subTest(url=url):
                result = self.run_case(url=url)
                self.assertEqual(result.code, 0, result.err)
                self.assertEqual(result.under("  NOT-RUN"), ["  NOT-RUN no model configured"])
                self.assertEqual(result.summary(), (1, 0, 0, 1))

    def test_a_refused_connection_is_not_run(self):
        result = self.run_case(url="http://127.0.0.1:%d" % free_port())
        self.assertEqual((result.code, result.under("  NOT-RUN")), (0, ["  NOT-RUN connection refused"]), result.err)

    def test_an_http_error_is_not_run_with_its_code(self):
        result = self.run_case(replies=[{"status": 503, "raw": "busy"}])
        self.assertEqual((result.code, result.under("  NOT-RUN")), (0, ["  NOT-RUN HTTP 503"]), result.err)

    def test_a_reply_that_is_not_a_chat_completion_is_not_run(self):
        for raw in ("not json", "[]", "{}", '{"choices": []}', '{"choices": [{"message": {"content": 5}}]}',
                    '{"choices": [{"message": {}}]}'):
            with self.subTest(raw=raw):
                result = self.run_case(replies=[{"raw": raw}])
                self.assertEqual((result.code, result.under("  NOT-RUN")),
                                 (0, ["  NOT-RUN reply is not a chat completion"]), result.err)

    def test_a_reply_slower_than_the_timeout_is_not_run_and_the_next_sentence_runs(self):
        body = "The owner approved the first plan.\n\nThe owner approved the second plan.\n"
        comment = note("Chat: we approve the second plan.", 1, "2026-11-20T10:00:00Z")
        slow = {"raw": spans()["raw"], "delay": 3}
        result = self.run_case(body, comments=[comment], replies=[slow, spans((link(PR, 1), "approve the second plan"))],
                               args=["--timeout", "1"], timeout=30)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.under("  NOT-RUN"), ["  NOT-RUN timed out after 1s"])
        self.assertEqual(result.under("  CANDIDATE"), ['  CANDIDATE %s "approve the second plan"' % link(PR, 1)])
        self.assertEqual(result.summary(), (2, 1, 0, 1))

    REFERENCING = "The owner approved the plan in #9.\n"  # two gh calls: the PR read, then the referenced issue

    def test_a_gh_failure_is_exit_3(self):
        for fail_after in (0, 1):
            with self.subTest(fail_after=fail_after):
                result = self.run_case(self.REFERENCING, items={9: issue("plan text")}, replies=[spans()],
                                       state={"fail_after": fail_after, "fail": {"stderr": "gh: boom"}})
                self.assertEqual((result.code, result.out), (3, ""), result.err)
                self.assertNotIn("Traceback", result.err)

    def test_a_rate_limit_is_exit_75_on_every_gh_call(self):
        # Every gh call is set_status.gh's, so the gate's exit status 75 and GitHub's rate-limit text both end the run,
        # on the first call (the PR read) and on a later one (the referenced issue).
        gate = {"code": 75, "stderr": "gh-gate: wait until 12:00"}
        text = {"code": 1, "stderr": "gh: API rate limit exceeded for user ID 1."}
        for fail in (gate, text):
            for fail_after in (0, 1):
                with self.subTest(fail=fail, fail_after=fail_after):
                    result = self.run_case(self.REFERENCING, items={9: issue("plan text")}, replies=[spans()],
                                           state={"fail_after": fail_after, "fail": fail})
                    self.assertEqual((result.code, result.out), (75, ""), result.err)

    def test_a_folder_that_is_not_a_repository_is_exit_3(self):
        result = self.run_case(replies=[spans()], cwd=REPO["plain"])
        self.assertEqual((result.code, result.out), (3, ""), result.err)

    def test_an_unreadable_project_file_is_exit_1(self):
        path = os.path.join(TREE, ".process", "project.json")
        with open(path, encoding="utf-8") as f:
            original = f.read()

        def restore():
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)

        self.addCleanup(restore)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{")
        result = self.run_case(replies=[spans()])
        self.assertEqual((result.code, result.out), (1, ""), result.err)

    def test_it_is_not_a_gate(self):
        for relative in (".process/project.json", ".process/scripts/ready-check", ".process/scripts/ready-check.py",
                         ".process/definitions/definition-of-ready.md", ".process/scripts/provenance-check.py"):
            with open(os.path.join(CHECKOUT, relative), encoding="utf-8") as f:
                self.assertNotIn("provenance-locate", f.read(), relative)


class Proxy:
    """A fake HTTP proxy on 127.0.0.1 that answers a CONNECT a few bytes at a time, then goes silent, and records when each
    connection came."""

    REPLY = b"HTTP/1.1 200 Connection established\r\nProxy-Agent: fake\r\n\r\n"

    def __init__(self, size, pause):
        self.size, self.pause, self.arrivals, self.stopped = size, pause, [], threading.Event()
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.settimeout(0.2)
        self.url = "http://127.0.0.1:%d" % self.listener.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while not self.stopped.is_set():
            try:
                connection, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.arrivals.append(time.monotonic())
            threading.Thread(target=self.answer, args=(connection,), daemon=True).start()

    def answer(self, connection):
        with connection:
            try:
                asked = b""
                while b"\r\n\r\n" not in asked:
                    more = connection.recv(4096)
                    if not more:
                        return
                    asked += more
                for start in range(0, len(self.REPLY), self.size):
                    if start:
                        time.sleep(self.pause)
                    connection.sendall(self.REPLY[start:start + self.size])
                self.stopped.wait(3)
            except OSError:  # the client gave up (a timeout test)
                pass

    def close(self):
        self.stopped.set()
        self.listener.close()


class TotalDeadlineTests(Case):
    """--timeout is one deadline for each request, from connecting to the last byte of the reply, not a limit on each
    socket read: a server that keeps sending small pieces can't hold a sentence past it."""

    TWO = "The owner approved the first plan.\n\nThe owner approved the second plan.\n"
    SECOND = "approve the second plan"
    LIMIT = 2.5  # seconds from one sentence's request to the next one's: the trickled sentence ends at 1s

    def two_sentences(self, first, **more):
        comment = note("Chat: we approve the second plan.", 1, "2026-11-20T10:00:00Z")
        replies = [first, spans((link(PR, 1), self.SECOND))] if first is not None else None
        return self.run_case(self.TWO, comments=[comment], replies=replies, args=["--timeout", "1"], timeout=30, **more)

    def assert_gap(self, arrivals):
        self.assertEqual(len(arrivals), 2, "the next sentence made no request")
        self.assertLess(arrivals[1] - arrivals[0], self.LIMIT)

    def assert_first_timed_out_and_second_ran(self, result):
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.under("  NOT-RUN"), ["  NOT-RUN timed out after 1s"])
        self.assertEqual(result.under("  CANDIDATE"), ['  CANDIDATE %s "%s"' % (link(PR, 1), self.SECOND)])
        self.assertEqual(result.summary(), (2, 1, 0, 1))
        self.assert_gap([request["at"] for request in result.requests])

    def test_a_reply_trickled_past_the_timeout_is_not_run_and_the_next_sentence_runs(self):
        # The headers come at once and the body in small pieces, each pause 0.3s, about 3s in all.
        result = self.two_sentences({"raw": spans()["raw"], "trickle": ("body", 6, 0.3)})
        self.assert_first_timed_out_and_second_ran(result)

    def test_a_status_line_and_headers_trickled_past_the_timeout_are_not_run(self):
        result = self.two_sentences({"raw": spans()["raw"], "trickle": ("head", 6, 0.3)})
        self.assert_first_timed_out_and_second_ran(result)

    def test_the_headers_and_the_body_together_pass_the_timeout_though_each_fits_in_it(self):
        result = self.two_sentences({"raw": spans()["raw"], "delay": 0.6, "body_delay": 0.6})
        self.assert_first_timed_out_and_second_ran(result)

    def test_a_proxy_connect_reply_trickled_past_the_timeout_is_not_run_and_the_next_sentence_runs(self):
        proxy = Proxy(5, 0.3)
        self.addCleanup(proxy.close)
        result = self.two_sentences(None, url="https://127.0.0.1:%d" % free_port(), env={"https_proxy": proxy.url})
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.under("  NOT-RUN"), ["  NOT-RUN timed out after 1s"] * 2)
        self.assertEqual(result.summary(), (2, 0, 0, 2))
        self.assert_gap(proxy.arrivals)


def load_script():
    """provenance-locate.py loaded as a module, its signal handlers (installed as it loads) put back."""
    saved = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        spec = importlib.util.spec_from_file_location("provenance_locate_under_test",
                                                      os.path.join(TREE, ".process", "scripts", "provenance-locate.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for number, handler in saved.items():
            signal.signal(number, handler)
    return module


class InProcessDeadlineTests(Case):
    """The script's own completion(request, 1) against the fake model, with the standard library's name lookup, connect and
    send replaced for the test only: each phase of a request spends the one second, and the next request is not affected."""

    @classmethod
    def setUpClass(cls):
        cls.script = load_script()

    def setUp(self):
        super().setUp()
        proxies = unittest.mock.patch("urllib.request.getproxies", return_value={})  # the runner's proxy is not used
        proxies.start()
        self.addCleanup(proxies.stop)
        self.model = self.start_model([completion("fine")])

    def request(self, base=None):
        return urllib.request.Request((base or self.model.url) + "/v1/chat/completions", data=b"{}", method="POST",
                                      headers={"Content-Type": "application/json"})

    def assert_timed_out_within_the_second(self, base=None):
        started = time.monotonic()
        with self.assertRaises(self.script.NotRun) as caught:
            self.script.completion(self.request(base), 1)
        self.assertEqual(str(caught.exception), "timed out after 1s")
        self.assertLess(time.monotonic() - started, 1.3)

    def assert_next_request_runs(self):
        self.assertEqual(self.script.completion(self.request(), 1), "fine")

    def test_connection_attempts_share_the_budget(self):
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", self.model.server.server_address[1]))
        limits = []

        def connect(sock, target):
            limits.append(sock.gettimeout())
            time.sleep(min(0.6, limits[-1]))
            raise ConnectionRefusedError() if limits[-1] >= 0.6 else socket.timeout("timed out")

        with unittest.mock.patch("socket.getaddrinfo", return_value=[address] * 3):
            with unittest.mock.patch.object(socket.socket, "connect", connect):
                self.assert_timed_out_within_the_second()
        self.assertEqual(len(limits), 2)
        self.assertGreater(limits[0], 0.9)
        self.assertLess(limits[1], 0.5)
        self.assert_next_request_runs()

    def test_an_address_that_times_out_early_falls_back_to_the_next_address(self):
        port = self.model.server.server_address[1]
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))] * 2
        real = socket.socket.connect
        attempts = []

        def connect(sock, target):
            attempts.append(target)
            if len(attempts) == 1:  # the operating system gives up long before the budget does
                raise socket.timeout("timed out")
            return real(sock, target)

        with unittest.mock.patch("socket.getaddrinfo", return_value=addresses):
            with unittest.mock.patch.object(socket.socket, "connect", connect):
                try:
                    content = self.script.completion(self.request(), 5)
                except self.script.NotRun as reason:
                    content = "NOT-RUN " + str(reason)
        self.assertEqual(content, "fine")
        self.assertEqual(len(attempts), 2)

    def test_an_address_whose_socket_cannot_be_built_falls_back_to_the_next_address(self):
        port = self.model.server.server_address[1]
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))] * 2
        real = socket.socket.__init__
        built = []

        def construct(sock, *arguments, **keywords):
            if keywords.get("fileno") is None and len(arguments) < 4:  # a new client socket, not one the fake server accepted
                built.append(arguments)
                if len(built) == 1:  # a host without support for the first address's family
                    raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
            return real(sock, *arguments, **keywords)

        with unittest.mock.patch("socket.getaddrinfo", return_value=addresses):
            with unittest.mock.patch.object(socket.socket, "__init__", construct):
                try:
                    content = self.script.completion(self.request(), 5)
                except self.script.NotRun as reason:
                    content = "NOT-RUN " + str(reason)
        self.assertEqual(content, "fine")
        self.assertEqual(len(built), 2)

    def test_sending_spends_the_budget(self):
        real = socket.socket.sendall

        def sendall(sock, data, *rest):
            limit = sock.gettimeout()
            if limit is None:  # the fake server's own sockets
                return real(sock, data, *rest)
            time.sleep(min(0.7, limit))
            if limit < 0.7:
                raise socket.timeout("timed out")
            return real(sock, data, *rest)

        with unittest.mock.patch.object(socket.socket, "sendall", sendall):  # the headers and the body go in two calls
            self.assert_timed_out_within_the_second()
        self.assert_next_request_runs()

    def test_the_tls_handshake_spends_the_budget(self):
        silent = socket.socket()  # accepts the connection and never answers the handshake
        self.addCleanup(silent.close)
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        real = socket.socket.connect

        def connect(sock, target):
            time.sleep(0.6)
            return real(sock, target)

        with unittest.mock.patch.object(socket.socket, "connect", connect):
            self.assert_timed_out_within_the_second("https://127.0.0.1:%d" % silent.getsockname()[1])
        self.assert_next_request_runs()

    def test_name_resolution_is_bounded_and_the_abandoned_lookup_does_not_touch_the_next_request(self):
        real = socket.getaddrinfo

        def slow(*arguments, **more):
            time.sleep(1.5)  # still running when the next request starts, which then waits for it within its own second
            return real(*arguments, **more)

        with unittest.mock.patch("socket.getaddrinfo", slow):
            self.assert_timed_out_within_the_second()
        self.assert_next_request_runs()

    def test_a_stalled_lookup_is_reused_so_timed_out_requests_do_not_pile_up_threads(self):
        real = socket.getaddrinfo
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def stalled(*arguments, **more):
            calls.append(arguments)
            release.wait()
            return real(*arguments, **more)

        with unittest.mock.patch("socket.getaddrinfo", stalled):
            for _ in range(3):
                with self.assertRaises(self.script.NotRun) as caught:
                    self.script.completion(self.request(), 0.2)
                self.assertEqual(str(caught.exception), "timed out after 0.2s")
            self.assertEqual(len(calls), 1)
            release.set()
            self.assert_next_request_runs()


class ArgumentTests(Case):
    """Criteria 2 and 4: the arguments."""

    def test_bad_arguments_print_the_usage_and_make_no_gh_call_and_no_request(self):
        bad = ([], ["--json"], ["--pr", "7", "--claims", "x"], ["--pr"], ["--pr", "x"], ["--pr", "0"],
               ["--pr", "7", "--pr", "7"], ["--bogus"], ["--claims"], ["--pr", "7", "--json", "--json"],
               ["--pr", "7", "--max-chars", "0"], ["--pr", "7", "--max-chars", "1.5"], ["--pr", "7", "--max-chars", "-3"],
               ["--pr", "7", "--max-chars"], ["--pr", "7", "--max-chars", "5", "--max-chars", "5"],
               ["--pr", "7", "--timeout", "0"], ["--pr", "7", "--timeout", "abc"], ["--pr", "7", "--timeout", "-1"],
               ["--pr", "7", "--timeout", "nan"], ["--pr", "7", "--timeout", "inf"], ["--pr", "7", "--timeout"],
               ["--pr", "7", "--timeout", "2", "--timeout", "2"])
        model = self.start_model([spans()])
        for args in bad:
            with self.subTest(args=args):
                if os.path.exists(self.log):
                    os.remove(self.log)
                process = subprocess.run([self.wrapper(), *args], cwd=REPO["root"], env=self.env(
                    PROVENANCE_LLM_URL=model.url), capture_output=True, text=True)
                self.assertEqual((process.returncode, process.stdout, process.stderr), (1, "", USAGE + "\n"))
                self.assertEqual(self.calls(), [])
        self.assertEqual(model.requests, [])

    def test_a_claims_file_that_is_missing_is_the_usage_error(self):
        process = subprocess.run([self.wrapper(), "--claims", os.path.join(self.root, "missing.json")], cwd=REPO["root"],
                                 env=self.env(), capture_output=True, text=True)
        self.assertEqual((process.returncode, process.stdout, process.stderr), (1, "", USAGE + "\n"))


class SignalTests(Case):
    """Criterion 7: 130 and no traceback."""

    def interrupted(self, signal_number):
        self.state({PR: pull(BODY)})
        document = self.listing(BODY, PR, REPO["H"])
        path = os.path.join(self.root, "claims.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        pid_file = os.path.join(self.root, "gh.pid")
        process = subprocess.Popen([self.wrapper(), "--claims", path], cwd=REPO["root"],
                                   env=self.env(FAKE_GH_HANG="1", FAKE_GH_PID=pid_file), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        while not os.path.exists(pid_file) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(pid_file), "gh was never called")
        time.sleep(0.2)
        process.send_signal(signal_number)
        try:
            out, err = process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            self.fail("the run did not end")
        with open(pid_file) as f:
            child = int(f.read())
        time.sleep(0.3)
        try:
            os.kill(child, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        if alive:
            os.kill(child, signal.SIGKILL)
        self.assertEqual((process.returncode, out), (130, ""), err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(alive, "the running gh call was left running")

    def test_sigint_during_a_slow_gh_call_is_exit_130_with_no_traceback_and_kills_gh(self):
        self.interrupted(signal.SIGINT)

    def test_sigterm_during_a_slow_gh_call_is_exit_130_too(self):
        self.interrupted(signal.SIGTERM)


def script_source():
    with open(os.path.join(SCRIPTS, "provenance-locate.py"), encoding="utf-8") as f:
        return f.read()


def constant(name):
    """The value of the module-level constant `name` in provenance-locate.py, read without running the script."""
    for node in ast.parse(script_source()).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("provenance-locate.py has no constant %s" % name)


def system_prompt():
    return constant("SYSTEM_PROMPT")


class DocstringTests(unittest.TestCase):
    """Criterion 1: the module docstring is the definition; the wrapper is the form of ready-check's."""

    def docstring(self):
        return script_source().split('"""')[1]

    def test_it_names_every_exit_code_the_header_the_variables_and_the_output_words(self):
        text = self.docstring()
        for code in ("0 ", "1 ", "3 ", "75 ", "130 "):
            self.assertRegex(text, r"(?m)^  %s" % re.escape(code))
        for word in (HEADER, "--json", "--max-chars", "--timeout", "PROVENANCE_LLM_URL", "PROVENANCE_LLM_MODEL",
                     "PROVENANCE_LLM_KEY", "NOT-RUN", "NONE-FOUND", "CANDIDATE", "LEFT-OUT", "origin/<defaultBranch>",
                     "/v1/chat/completions", "SYSTEM_PROMPT", "DECISION_WORDS"):
            self.assertIn(word, text)

    def test_the_decision_words_are_one_constant_holding_the_twelve_words(self):
        self.assertEqual(list(constant("DECISION_WORDS")), DECISION_WORDS)
        for word in DECISION_WORDS:
            self.assertIn(word, self.docstring())

    def test_the_wrapper_execs_the_script_with_isolated_python(self):
        with open(os.path.join(SCRIPTS, "provenance-locate"), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "#!/usr/bin/env bash")
        self.assertEqual(lines[-1], 'exec python3 -I -B "$(dirname "$0")/provenance-locate.py" "$@"')
        self.assertTrue(os.access(os.path.join(SCRIPTS, "provenance-locate"), os.X_OK))

    def test_the_handlers_are_installed_before_any_other_import(self):
        lines = script_source().split('"""', 2)[2].splitlines()
        code = [line for line in lines if line.strip() and not line.startswith("#")]
        self.assertEqual(code[0], "import _signal")
        installed = [i for i, line in enumerate(code) if line.startswith("_signal.signal(")]
        imports = [i for i, line in enumerate(code) if line.startswith("import ") and i > 0]
        self.assertEqual(len(installed), 2)
        self.assertLess(max(installed), min(imports))


class PortabilityTests(unittest.TestCase):
    """Criterion 9: no machine, address, port or kit term in the new files."""

    FILES = (".process/scripts/provenance-locate", ".process/scripts/provenance-locate.py",
             ".process/scripts/tests/run_provenance_locate.py")

    def texts(self):
        for relative in self.FILES:
            with open(os.path.join(CHECKOUT, relative), encoding="utf-8") as f:
                yield relative, f.read()

    def test_no_address_host_or_fixed_port_is_named(self):
        address = re.compile(r"(?<![0-9.])[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?![0-9])")
        port = re.compile(r"://[^/\s\"'`%]+:[0-9]+")
        for relative, text in self.texts():
            with self.subTest(file=relative):
                self.assertEqual([a for a in address.findall(text) if a != "127.0.0.1"], [])
                self.assertEqual(port.findall(text), [])
                self.assertNotIn("local" + "host", text)

    def test_no_portability_term_appears(self):
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
            terms = json.load(f)["portability"]["terms"]
        for relative, text in self.texts():
            for term in terms:
                with self.subTest(file=relative, term=term):
                    self.assertNotIn(term, text)

    def test_the_project_file_names_no_model_server(self):
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("PROVENANCE_LLM", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
