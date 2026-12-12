"""Tests for ../provenance-claims. Each test runs the wrapper with a fake gh (fake-gh-provenance-claims/) first on PATH,
so no test calls the tracker; the fake counts its calls in a log, and a --pr run that makes a second call fails. The
python3 the wrapper runs is this runner's own interpreter. Bodies are synthetic except the fixture, a copy of a real
train PR body kept under .process/project/tests/provenance-claims/ because it names this project (the portability
check skips project/). Expectations that hold the repository slug read it from ../project.json at run time.

Usage: python3 -I -B run_provenance_claims.py
"""
import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
PROCESS = os.path.dirname(SCRIPTS)
CHECKOUT = os.path.dirname(PROCESS)
WRAPPER = os.path.join(SCRIPTS, "provenance-claims")
MODULE = os.path.join(SCRIPTS, "provenance-claims.py")
FAKE_GH = os.path.join(HERE, "fake-gh-provenance-claims")
FIXTURE = os.path.join(PROCESS, "project", "tests", "provenance-claims", "pr-2346-body.md")
FIXTURE_SHA256 = "a265e86bedf844c922e3435a6961a0dcf5a9bcb5d4b49110adf769c15731eaf8"
FIXTURE_BYTES = 14642
with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as _project:
    SLUG = json.load(_project)["repository"]["slug"]
USAGE = "usage: provenance-claims (--pr <n> | --body-file <path> [--head <sha>])"
KEYS = ["pr", "head", "body_sha256", "claims"]
CLAIM_KEYS = ["id", "kind", "text", "start", "end", "line", "sentence", "role"]
OWN_KEYS = {"sha": ["pr"], "ref": [], "url": ["target", "comment"], "quote": ["attributed"], "ruling": ["name", "word"]}
H = "abcdef1234567"
H2 = "0123456789abcdef0123456789abcdef01234567"
BASELINE_SHA = "8c28c85f87e0f9305043a290b5e417ce86ee5272"
EM = "—"
EN = "–"
#: What the docstring allows: after a sentence's stop, a space, a tab, a carriage return or a line feed; in a blank line
#: or after a closing fence's marks, a space, a tab or a carriage return (a line feed ends the line itself).
STOP_FOLLOWERS = " \t\r\n"
BLANK_LINE_CHARACTERS = " \t\r"
LINE_FEED = "\n"
#: Every character `str.isspace` is true of, read from the interpreter and not written out: the docstring says that no
#: other whitespace character counts, so each one outside the allowed set is tried.
WHITESPACE = tuple(chr(code) for code in range(0x110000) if chr(code).isspace())
NOT_A_STOP_FOLLOWER = tuple(c for c in WHITESPACE if c not in STOP_FOLLOWERS)
NOT_A_BLANK_LINE = tuple(c for c in WHITESPACE if c not in BLANK_LINE_CHARACTERS and c != LINE_FEED)


def load(name, path):
    if not os.path.exists(path):
        raise AssertionError("missing: " + path)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.log = os.path.join(self.root, "gh.log")
        self.out = os.path.join(self.root, "gh.out")

    def env(self, **extra):
        env = dict(os.environ, PATH=os.pathsep.join([FAKE_GH, self.bin, os.environ.get("PATH", "")]),
                   FAKE_GH_LOG=self.log, FAKE_GH_OUT=self.out)
        for name in ("FAKE_GH_RC", "FAKE_GH_STDERR", "FAKE_GH_HANG", "FAKE_GH_PID", "FAKE_GH_SIGNAL"):
            env.pop(name, None)
        env.update(extra)
        return env

    def finish(self, process, seconds=20):
        """(stdout, stderr) of a started process; a process that does not end in time fails the test on its own
        assertion (never a TimeoutExpired error) and is killed."""
        try:
            return process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise self.failureException("the process did not end within %d seconds" % seconds) from None

    def run_wrapper(self, args, env, cwd=None, wrapper=WRAPPER):
        if not os.path.exists(wrapper):
            return subprocess.CompletedProcess(args, 127, b"", b"missing: " + wrapper.encode())
        process = subprocess.Popen([wrapper, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd)
        stdout, stderr = self.finish(process, 60)
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)

    def run_script(self, args, **extra):
        return self.run_wrapper(args, self.env(**extra))

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def write(self, text, name="body.md"):
        path = os.path.join(self.root, name)
        with open(path, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    def listing(self, text, *extra):
        """Run --body-file on text; return (parsed output, raw stdout bytes). Checks what holds for every body."""
        body = text if isinstance(text, bytes) else text.encode("utf-8")
        result = self.run_script(["--body-file", self.write(body), *extra])
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        self.assertEqual(self.calls(), [])
        return self.check(result.stdout, body.decode("utf-8")), result.stdout

    def check(self, stdout, body):
        try:
            text = stdout.decode("utf-8")
            data = json.loads(text)
        except ValueError as error:
            self.fail("stdout is not UTF-8 JSON: %s: %r" % (error, stdout[:80]))
        self.assertEqual(text, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=False) + "\n")
        self.assertEqual(list(data), KEYS)
        self.assertEqual(data["body_sha256"], hashlib.sha256(body.encode("utf-8")).hexdigest())
        previous = -1
        for number, claim in enumerate(data["claims"], 1):
            self.assertEqual(list(claim), CLAIM_KEYS + OWN_KEYS[claim["kind"]], claim)
            self.assertEqual(claim["id"], "C%d" % number)
            self.assertEqual(body[claim["start"]:claim["end"]], claim["text"])
            self.assertGreaterEqual(claim["start"], previous)
            previous = claim["start"]
            self.assertEqual(claim["line"], body.count("\n", 0, claim["start"]) + 1)
            self.assertEqual(claim["sentence"], claim["sentence"].strip())
            self.assertIn(claim["text"], claim["sentence"])
        return data

    def claims(self, text, *extra):
        return self.listing(text, *extra)[0]["claims"]

    def triples(self, text):
        return [(c["kind"], c["role"], c["text"]) for c in self.claims(text)]

    def only(self, text, kind):
        found = [c for c in self.claims(text) if c["kind"] == kind]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def scratch_kit(self, commit_check="", project=None, name="kit"):
        """A scratch copy of the kit, in a folder of this name, whose commit-check.py is the given source after it
        defines SHA (the script under test loads it before main() runs) and whose project.json is `project` (text)
        when given. Returns the wrapper's path."""
        scripts = os.path.join(self.root, name, "scripts")
        os.makedirs(scripts)
        for path in (WRAPPER, MODULE):
            shutil.copy2(path, scripts)
        if project is None:
            shutil.copy2(os.path.join(PROCESS, "project.json"), os.path.join(self.root, name))
        else:
            with open(os.path.join(self.root, name, "project.json"), "w", encoding="utf-8") as f:
                f.write(project)
        with open(os.path.join(scripts, "commit-check.py"), "w", encoding="utf-8") as f:
            f.write("import os, re, signal, time\nSHA = re.compile(%r)\n%s"
                    % (r"(?<![0-9A-Za-z_-])[0-9a-f]{7,40}(?![0-9A-Za-z_-])", commit_check))
        return os.path.join(scripts, "provenance-claims")

    def serve(self, body, number=7, head=H, **overrides):
        data = {"body": body, "headRefOid": head, "number": number}
        data.update(overrides)
        with open(self.out, "w", encoding="utf-8") as f:
            json.dump(data, f)


class WrapperAndDefinition(Base):
    """Criterion 1: the wrapper line, and a docstring that defines the script."""

    def test_wrapper_is_the_one_exec_line_and_executable(self):
        self.assertTrue(os.access(WRAPPER, os.X_OK))
        with open(WRAPPER, encoding="utf-8") as f:
            lines = [line.rstrip("\n") for line in f if line.strip() and not line.startswith("#")]
        self.assertEqual(lines, ['exec python3 -I -B "$(dirname "$0")/provenance-claims.py" "$@"'])

    def test_docstring_defines_every_kind_role_word_and_exit_code(self):
        module = load("provenance_claims_doc", MODULE)
        doc = module.__doc__
        self.assertIn("Usage:", doc)
        for token in ("Usage: " + USAGE.split(": ", 1)[1], "sha", "ref", "url", "quote", "ruling", "head", "base", "included", "main-baseline",
                      "closing", "baseline", "exemption", "other", "attributed", "fails on main", "received by",
                      "discussion_r", "issuecomment", "body_sha256", "ensure_ascii", "Precedence", "sentence",
                      "130", "Exit codes"):
            self.assertIn(token, doc)
        for word in module.ATTRIBUTION_WORDS + tuple(module.CLOSING_KEYWORDS):
            self.assertIn(word, doc)

    def test_the_word_list_is_one_constant(self):
        module = load("provenance_claims_words", MODULE)
        self.assertEqual(module.ATTRIBUTION_WORDS,
                         ("product owner", "owner", "received by", "instructed", "approved", "ruling"))
        self.assertEqual(sorted(module.CLOSING_KEYWORDS), sorted(
            ["close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved"]))

    def test_sha_is_the_commit_check_object_and_the_delivery_check_rule(self):
        module = load("provenance_claims_sha", MODULE)
        commit_check = load("commit_check_for_provenance", os.path.join(SCRIPTS, "commit-check.py"))
        self.assertIs(module.SHA, commit_check.SHA)
        with open(os.path.join(CHECKOUT, ".claude", "scripts", "delivery_check.py"), encoding="utf-8") as f:
            rule = re.search(r"^SHA = re\.compile\((r?\"[^\n]*\")\)$", f.read(), re.MULTILINE)
        self.assertIsNotNone(rule)
        self.assertEqual(module.SHA.pattern, ast.literal_eval(rule.group(1)))

    def test_included_line_agrees_with_the_train_line_of_pr_metadata(self):
        module = load("provenance_claims_included", MODULE)
        metadata = load("pr_metadata_for_provenance", os.path.join(SCRIPTS, "pr-metadata.py"))
        with open(FIXTURE, encoding="utf-8") as f:
            lines = f.read().splitlines()
        found = 0
        for line in lines:
            ours, theirs = module.INCLUDED.match(line), metadata.TRAIN_LINE.match(line)
            self.assertEqual(ours is not None, theirs is not None, line)
            if ours:
                found += 1
                self.assertEqual((ours.group(1), ours.group(2)), theirs.groups())
        self.assertEqual(found, 3)
        self.assertIsNone(module.INCLUDED.match("* #12 %s %s" % (EM, H)))


class Arguments(Base):
    """Criterion 2 and 6: exactly one input per run; every bad argument or body file exits 1 with the usage line."""

    def refuse(self, args):
        result = self.run_script(args)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b"", (USAGE + "\n").encode()), args)
        self.assertEqual(self.calls(), [], args)

    def test_bad_arguments_print_usage_and_make_no_call(self):
        good = self.write("x")
        for args in ([], ["--pr"], ["--pr", "abc"], ["--pr", "0"], ["--pr", "07"], ["--pr", "-3"], ["--pr", "1.5"],
                     ["--pr", "٣"], ["--pr", ""], ["--pr", "1", "--pr", "2"], ["--pr", "1", "--pr", "1"],
                     ["--pr", "1", "--body-file", good], ["--body-file", good, "--pr", "1"],
                     ["--body-file", good, "--body-file", good], ["--body-file"], ["--body-file", ""],
                     ["--bogus"], ["--help"], ["-h"], ["7"], ["--pr", "7", "extra"], ["--pr", "7", "--bogus"],
                     ["--body-file", good, "extra"], ["--body-file", good, "--bogus", "x"],
                     ["--body-file", good, "--head"], ["--body-file", good, "--head", ""],
                     ["--body-file", good, "--head", "ABCDEF1"], ["--body-file", good, "--head", "abc123"],
                     ["--body-file", good, "--head", "a" * 41], ["--body-file", good, "--head", "not-a-sha"],
                     ["--body-file", good, "--head", H, "--head", H], ["--pr", "7", "--head", H],
                     ["--head", H, "--body-file", good, "--head", H], ["--head", H], ["--body-file=" + good],
                     ["--pr=7"]):
            with self.subTest(args=args):
                self.refuse(args)

    def test_stdin_dash_is_refused_even_when_a_file_named_dash_exists(self):
        self.refuse(["--body-file", "-"])
        self.write("The owner said \"go\".\n", "-")
        result = self.run_wrapper(["--body-file", "-"], self.env(), cwd=self.root)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b"", (USAGE + "\n").encode()))

    def test_missing_directory_unreadable_and_non_utf8_files_are_refused(self):
        self.refuse(["--body-file", os.path.join(self.root, "absent.md")])
        self.refuse(["--body-file", self.root])
        self.refuse(["--body-file", os.devnull])
        self.refuse(["--body-file", self.write(b"caf\xe9 \xff\xfe", "latin.md")])
        self.refuse(["--body-file", self.write(b"\xed\xa0\x80", "surrogate.md")])
        locked = self.write("x", "locked.md")
        os.chmod(locked, 0)
        if os.access(locked, os.R_OK):
            self.skipTest("this user reads a mode 000 file")
        self.refuse(["--body-file", locked])

    def test_head_is_recorded_with_a_body_file_and_null_otherwise(self):
        data, _ = self.listing("x")
        self.assertEqual((data["pr"], data["head"], data["claims"]), (None, None, []))
        data, _ = self.listing("x", "--head", H2)
        self.assertEqual((data["pr"], data["head"]), (None, H2))
        data, _ = self.listing("x", "--head", "abcdef1")
        self.assertEqual(data["head"], "abcdef1")


class Output(Base):
    """Criterion 4: the shape, the bytes and the determinism of the output."""

    def test_empty_whitespace_only_and_claimless_bodies_list_nothing(self):
        for body in ("", " \n\t\r\n  ", "No provenance here, only words.\n"):
            with self.subTest(body=body):
                data, raw = self.listing(body)
                expected = {"pr": None, "head": None, "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
                            "claims": []}
                self.assertEqual(raw.decode(), json.dumps(expected, ensure_ascii=False, indent=1) + "\n")
                self.assertIn('"claims": []', raw.decode())

    def test_two_runs_are_byte_identical(self):
        body = "Head: `%s`\nThe owner said \"keep %s going\" on 2026-11-20. See #5 and Q-x-y: approve.\n" % (H, EM)
        path = self.write(body)
        first = self.run_script(["--body-file", path]).stdout
        second = self.run_script(["--body-file", path]).stdout
        self.assertGreater(len(first), 100)
        self.assertEqual(first, second)

    def test_output_ends_in_exactly_one_newline_and_keeps_non_ascii_raw(self):
        _, raw = self.listing("The owner said “keep %s going”.\n" % EM)
        self.assertTrue(raw.endswith(b"}\n"))
        self.assertFalse(raw.endswith(b"\n\n"))
        self.assertIn(EM.encode("utf-8"), raw)
        self.assertNotIn(b"\\u", raw)

    def test_multibyte_body_slices_back_exactly_by_code_point(self):
        body = ("Déjà vu %s \U0001F600 the owner said “naïve %s café”. "
                "See #5 and %s.\n" % (EM, EM, H))
        data, _ = self.listing(body)
        by = {c["kind"]: c for c in data["claims"]}
        self.assertEqual(by["ref"]["start"], body.index("#5"))
        self.assertEqual(by["sha"]["start"], body.index(H))
        self.assertEqual(by["quote"]["text"], "naïve %s café" % EM)
        self.assertEqual(by["quote"]["start"], body.index("naïve"))
        self.assertEqual(data["body_sha256"], hashlib.sha256(body.encode("utf-8")).hexdigest())

    def test_crlf_bom_and_a_final_line_without_newline(self):
        body = "﻿Head: `%s`\r\nBase: %s\r\n\r\nThe owner said \"keep going\" (received by 09:05 EST).\r\n- #5 %s %s" % (
            H, H2, EM, H)
        got = self.triples(body)
        self.assertEqual(got[0], ("sha", "head", H))
        self.assertEqual(got[1], ("sha", "base", H2))
        self.assertIn(("quote", None, "keep going"), got)
        self.assertIn(("sha", "included", H), got)
        self.assertIn(("ref", "included", "#5"), got)
        data, _ = self.listing(body)
        self.assertEqual([c["line"] for c in data["claims"]][:2], [1, 2])

    def test_a_long_body_is_listed(self):
        body = ("filler words. " * 20000) + "\nHead: " + H + "\n"
        data, _ = self.listing(body)
        self.assertEqual([(c["kind"], c["role"]) for c in data["claims"]], [("sha", "head")])

    def test_ids_follow_start_and_a_quote_precedes_the_claims_inside_it(self):
        data, _ = self.listing("The owner said \"see %s #5\" and %s.\n" % (H, H2))
        self.assertEqual([(c["id"], c["kind"]) for c in data["claims"]],
                         [("C1", "quote"), ("C2", "sha"), ("C3", "ref"), ("C4", "sha")])


class Shas(Base):
    """Criterion 3, sha: the shared pattern, the all-digits rule and the roles."""

    def test_roles_by_line(self):
        body = ("Head: `%s`\n- Base: %s\n- #12 %s `%s`\n* #13 %s %s\nSee %s here.\n"
                "gate: baseline (fails on main `%s`): x\nfails on main %s\n") % (
            H, H2, EM, "1111111a", EM, "2222222b", "3333333c", "4444444d", "5555555e")
        data, _ = self.listing(body)
        got = [(c["role"], c["text"], c["pr"]) for c in data["claims"] if c["kind"] == "sha"]
        self.assertEqual(got, [("head", H, None), ("base", H2, None), ("included", "1111111a", 12),
                               ("other", "2222222b", None), ("other", "3333333c", None),
                               ("main-baseline", "4444444d", None), ("main-baseline", "5555555e", None)])

    def test_head_and_base_need_the_line_start_and_take_only_the_first_sha(self):
        got = self.triples("Head: %s and %s\nNot Head: %s\nHeads: %s\nBase:%s\n  Head: %s\n" % (
            H, H2, "aaaaaaa", "bbbbbbb", "ccccccc", "ddddddd"))
        self.assertEqual(got, [("sha", "head", H), ("sha", "other", H2), ("sha", "other", "aaaaaaa"),
                               ("sha", "other", "bbbbbbb"), ("sha", "base", "ccccccc"), ("sha", "head", "ddddddd")])

    def test_main_baseline_needs_the_phrase_directly_before(self):
        got = self.triples("fails on main %s, and %s fails on main elsewhere, fails on main now %s\n" % (
            H, H2, "9999999a"))
        self.assertEqual(got, [("sha", "main-baseline", H), ("sha", "other", H2), ("sha", "other", "9999999a")])

    def test_lengths_case_and_joined_characters(self):
        for body in ("ABCDEF1", "abcdef", "a" * 41, "abcdef1-x", "x-abcdef1", "abcdef1_x", "_abcdef1", "abcdef1x",
                     "Abcdef1", "abcdeF1", "abcdefg1", "sql-295922e6", "1234567", "12345678901234567890",
                     "0000000", "9" * 40):
            with self.subTest(body=body):
                self.assertEqual(self.claims("x %s y\n" % body), [])

    def test_boundaries_that_are_shas(self):
        for body, text in (("abcdef1", "abcdef1"), ("a" * 40, "a" * 40), ("(abcdef1)", "abcdef1"),
                           ("`abcdef1`", "abcdef1"), ("1234567a", "1234567a"), ("abcdef1.", "abcdef1"),
                           ("x/abcdef1", "abcdef1"), ("a1b2c3d4e5f6", "a1b2c3d4e5f6"), ("deadbeef", "deadbeef")):
            with self.subTest(body=body):
                self.assertEqual(self.triples(body + "\n"), [("sha", "other", text)])

    def test_a_sha_inside_code_stays_a_claim(self):
        self.assertEqual(self.triples("Run `git show %s`.\n" % H), [("sha", "other", H)])

    def test_duplicates_are_each_listed(self):
        data, _ = self.listing("%s then %s\n" % (H, H))
        self.assertEqual([(c["id"], c["start"]) for c in data["claims"]], [("C1", 0), ("C2", len(H) + 6)])

    def test_a_sha_inside_a_repository_link_is_not_a_separate_claim(self):
        url = "https://github.com/%s/commit/%s" % (SLUG, H)
        self.assertEqual(self.triples("See %s now\n" % url), [("url", None, url)])
        url = "https://github.com/%s/pull/5#issuecomment-%s" % (SLUG, "1234567890")
        self.assertEqual(self.triples("See %s now\n" % url), [("url", None, url)])

    def test_a_sha_in_another_hosts_link_is_still_a_sha(self):
        got = self.triples("https://example.com/%s\n" % H)
        self.assertEqual(got, [("sha", "other", H)])


class Refs(Base):
    """Criterion 3, ref: what a number reference is, and the roles with their precedence."""

    def test_plain_references_and_every_closing_keyword(self):
        for word in ("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved",
                     "Closes", "FIXED", "Resolves:"):
            with self.subTest(word=word):
                self.assertEqual(self.triples("%s #5\n" % word), [("ref", "closing", "#5")])
        self.assertEqual(self.triples("See #5 and (#6), #7.\n"),
                         [("ref", "other", "#5"), ("ref", "other", "#6"), ("ref", "other", "#7")])

    def test_a_closing_keyword_takes_spaces_tabs_and_one_colon_before_the_reference(self):
        """Docstring: spaces or tabs, and one colon, may stand between the keyword and the number."""
        for body in ("Closes:#10", "closed:#10", "fixes:#10", "Closes: #10", "Closes :#10", "Closes #10",
                     "Closes : #10", "Closes\t:\t#10", "Fixes :\t#10", "FIXED  #10", "(Closes:#10)", "x,closes #10"):
            with self.subTest(body=body):
                self.assertEqual(self.triples(body + "\n"), [("ref", "closing", "#10")])
        for body in ("Closes::#10", "Closes:: #10", "Closes: :#10", "Closes\n#10", "Closes:\n#10", "Closes;#10",
                     "Closes(#10)", "Closes - #10", "Closes the #10", "Closes\u00a0#10"):
            with self.subTest(body=body):
                self.assertEqual(self.triples(body + "\n"), [("ref", "other", "#10")])

    def test_look_alike_keywords_are_not_closing(self):
        for body in ("enclose #5", "closes the issue #5", "disclosed #5", "closing #5", "fix  see #5", "prefixes #5",
                     "xresolves #5", "xresolved #5", "unresolved #5"):
            with self.subTest(body=body):
                self.assertEqual(self.triples(body + "\n"), [("ref", "other", "#5")])

    def test_a_closing_keyword_is_followed_by_one_reference_only(self):
        self.assertEqual(self.triples("Closes #5, #6\n"), [("ref", "closing", "#5"), ("ref", "other", "#6")])

    def test_included_baseline_and_exemption_roles(self):
        body = ("- #12 %s %s %s closing issue #99; ready.\n"
                "`gate`: baseline (fails on main %s): `T.x` %s #2150.\n"
                "baseline: `T.y` %s #2151.\n"
                "baseline: `T.z` - #2152.\n"
                "A delivery exemption covers #2153.\n"
                "Exemptions: see #2154.\n") % (EM, "abcdef1", EM, "bcdef12", EM, EN)
        got = [(c["role"], c["text"]) for c in self.claims(body) if c["kind"] == "ref"]
        self.assertEqual(got, [("included", "#12"), ("other", "#99"), ("baseline", "#2150"), ("baseline", "#2151"),
                               ("baseline", "#2152"), ("exemption", "#2153"), ("exemption", "#2154")])

    def refs(self, body):
        return [(c["role"], c["text"]) for c in self.claims(body) if c["kind"] == "ref"]

    def test_baseline_needs_the_marker_before_the_dash_and_the_dash_before_the_number(self):
        body = "%s #5\nbaseline #6\n- #7 baseline\nbaseline #8 %s\nbaseline pre-existing #9\n" % (EM, EM)
        self.assertEqual(self.refs(body), [("other", "#5"), ("other", "#6"), ("other", "#7"), ("other", "#8"),
                                           ("other", "#9")])

    def test_every_reference_after_a_baseline_results_dash_is_baseline(self):
        for body, expected in (
                ("| `x` | 18:57:29 | 972.14 | BASELINE %s #2164, #2175 |\n" % EM, ["#2164", "#2175"]),
                ("pnpm test fails on main %s #1998\n" % EM, ["#1998"]),
                ("PNPM TEST FAILS ON MAIN %s #1998\n" % EM, ["#1998"]),
                ("baseline %s #1, #2 and #3\n" % EN, ["#1", "#2", "#3"]),
                ("baseline - #1, #2\n", ["#1", "#2"]),
                ("Baseline: `T.x` %s see #8 or #9\n" % EM, ["#8", "#9"]),
                ("baseline%s#4, #5\n" % EM, ["#4", "#5"]),
                ("baseline %ssee #6\n" % EM, ["#6"])):
            with self.subTest(body=body):
                self.assertEqual(self.refs(body), [("baseline", number) for number in expected])

    def test_only_the_references_after_the_dash_on_a_baseline_line_are_baseline(self):
        self.assertEqual(self.refs("see #4 baseline #5 %s #6\n" % EM),
                         [("other", "#4"), ("other", "#5"), ("baseline", "#6")])
        self.assertEqual(self.refs("baseline of #7 %s #8, #9\nnext line %s #10\n" % (EM, EM)),
                         [("other", "#7"), ("baseline", "#8"), ("baseline", "#9"), ("other", "#10")])
        self.assertEqual(self.refs("baseline 2026-11-20 pre-existing #11\n"), [("other", "#11")])

    def test_a_line_with_neither_word_stays_other(self):
        for body in ("result %s #2164, #2175\n" % EM, "failed on main %s #5, #6\n" % EM,
                     "fails on mainline %s #5, #6\n" % EM, "fail on main %s #5\n" % EM,
                     "baselines %s #5\n" % EM, "rebaseline %s #5\n" % EM):
            with self.subTest(body=body):
                self.assertEqual([role for role, _ in self.refs(body)], ["other"] * len(self.refs(body)))
                self.assertTrue(self.refs(body))

    def test_a_closing_keyword_and_an_included_line_keep_their_own_role_on_a_baseline_line(self):
        self.assertEqual(self.refs("baseline %s closes #2, #3\n" % EM), [("closing", "#2"), ("baseline", "#3")])
        self.assertEqual(self.refs("- #12 %s %s baseline %s #13\n" % (EM, H, EM)),
                         [("included", "#12"), ("baseline", "#13")])

    def test_the_exemption_word_applies_to_its_sentence_only(self):
        got = [(c["role"], c["text"]) for c in self.claims("An exemption holds. See #5. Then #6 and exemption #7\n")
               if c["kind"] == "ref"]
        self.assertEqual(got, [("other", "#5"), ("exemption", "#6"), ("exemption", "#7")])

    def test_precedence_included_then_closing_then_baseline_then_exemption(self):
        self.assertEqual(self.triples("- #5 %s %s closes #6 exemption\n" % (EM, H))[0:3],
                         [("ref", "included", "#5"), ("sha", "included", H), ("ref", "closing", "#6")])
        got = self.triples("baseline x %s closes #6 exemption\n" % EM)
        self.assertEqual(got, [("ref", "closing", "#6")])
        got = self.triples("baseline x %s #6 exemption\n" % EM)
        self.assertEqual(got, [("ref", "baseline", "#6")])

    def test_look_alikes_are_not_references(self):
        for body in ("#0", "#012", "#12abc", "a#12", "PR#12", "#", "##12", "&#12;", "#-5", "# 5", "5#", "#12_x",
                     "https://example.com/x#12", "[x](https://example.com/page#34)"):
            with self.subTest(body=body):
                self.assertEqual([c for c in self.claims(body + "\n") if c["kind"] == "ref"], [])

    def test_duplicates_are_each_listed(self):
        self.assertEqual(self.triples("#5 and #5\n"), [("ref", "other", "#5"), ("ref", "other", "#5")])

    def test_a_reference_inside_a_link_to_this_repository_is_not_separate(self):
        url = "https://github.com/%s/pull/9#12" % SLUG
        self.assertEqual(self.triples("%s\n" % url), [("url", None, url)])


class Urls(Base):
    """Criterion 3, url: comment links and other links in this repository."""

    def base(self):
        return "https://github.com/%s" % SLUG

    def test_comment_links(self):
        for tail, target, comment in (("pull/2126#issuecomment-7022409272", 2126, 7022409272),
                                      ("issues/5#issuecomment-1", 5, 1),
                                      ("pull/8#discussion_r-55", 8, 55), ("pull/8#discussion_r55", 8, 55)):
            with self.subTest(tail=tail):
                url = self.base() + "/" + tail
                claim = self.only("See %s ok\n" % url, "url")
                self.assertEqual((claim["text"], claim["role"], claim["target"], claim["comment"]),
                                 (url, None, target, comment))

    def test_other_links_in_this_repository_have_no_comment(self):
        for tail, target in (("pull/7", 7), ("issues/7", 7), ("pull/7#issue-9", 7), ("pull/7/files", 7),
                             ("actions/runs/99", None), ("", None), ("pull/7#issuecomment-", 7),
                             ("pull/7#issuecomment-x", 7), ("issues/5#comment-1", 5)):
            with self.subTest(tail=tail):
                url = (self.base() + "/" + tail) if tail else self.base()
                claim = self.only("See %s ok\n" % url, "url")
                self.assertEqual((claim["text"], claim["target"], claim["comment"]), (url, target, None))

    def test_every_form_that_reaches_this_repository_is_a_link_to_it(self):
        for prefix in ("http://github.com/%s", "https://www.github.com/%s", "http://www.github.com/%s",
                       "https://GITHUB.com/%s", "https://GitHub.Com/%s", "https://WWW.github.com/%s",
                       "HTTPS://github.com/%s", "https://github.com/%s"):
            for slug in (SLUG, SLUG.upper(), SLUG.swapcase()):
                for tail, target, comment in (("pull/6#issuecomment-1", 6, 1), ("issues/6#discussion_r2", 6, 2),
                                              ("pull/7", 7, None), ("", None, None)):
                    with self.subTest(prefix=prefix, slug=slug, tail=tail):
                        url = (prefix % slug) + ("/" + tail if tail else "")
                        claim = self.only("See %s ok\n" % url, "url")
                        self.assertEqual((claim["text"], claim["role"], claim["target"], claim["comment"]),
                                         (url, None, target, comment))

    def test_look_alikes_of_this_repository_are_not_claims_in_any_form(self):
        owner, name = SLUG.split("/")
        for host in ("http://github.com", "https://www.github.com", "https://GITHUB.com"):
            for slug in (SLUG + "-x", SLUG + "x", SLUG[:-1], owner + "/" + name[1:], "x" + SLUG, SLUG[1:],
                         owner + "x/" + name, SLUG.upper() + "-X"):
                with self.subTest(host=host, slug=slug):
                    self.assertEqual([c for c in self.claims("See %s/%s/pull/1 ok\n" % (host, slug))
                                      if c["kind"] == "url"], [])
        for url in ("https://www.www.github.com/%s/pull/1" % SLUG, "https://wwwgithub.com/%s/pull/1" % SLUG,
                    "ftp://github.com/%s/pull/1" % SLUG, "https://github.com.example/%s/pull/1" % SLUG,
                    "https://xgithub.com/%s/pull/1" % SLUG):
            with self.subTest(url=url):
                self.assertEqual([c for c in self.claims("See %s ok\n" % url) if c["kind"] == "url"], [])

    def test_trailing_punctuation_and_wrapping_are_not_part_of_the_link(self):
        url = self.base() + "/pull/2126#issuecomment-7022409272"
        for before, after in (("(", ")."), ("<", ">"), ("", "."), ("", ","), ("[x](", ")"), ("", " ."), ("", ";"),
                              ("", "?"), ("`", "`")):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.only("See %s%s%s ok\n" % (before, url, after), "url")["text"], url)

    def test_characters_glued_to_a_link_are_not_part_of_it(self):
        for tail, target, comment in (("pull/6#issuecomment-1", 6, 1), ("issues/6#discussion_r2", 6, 2),
                                      ("pull/7/files", 7, None)):
            url = self.base() + "/" + tail
            for before, after in (("**", "**"), ("_", "_"), ("*", "*"), ("~~", "~~"), ("|", "|"), ("", "…"),
                                  ("", "—x"), ("", "。"), ("{", "}"), ("", "\u00a0x"), ("", "\u2003x"), ("", "\u3000x"),
                                  ("", "”"), ("", "…x"), ("", "）"), ("", "、x"), ("", "\u200bx"), ("", "|x"),
                                  ("", "**…"), ("", "}x"), ("", "_*"), ("**_", "_**")):
                with self.subTest(tail=tail, before=before, after=after):
                    claim = self.only("See %s%s%s ok\n" % (before, url, after), "url")
                    self.assertEqual((claim["text"], claim["target"], claim["comment"]), (url, target, comment))

    def test_the_comment_id_ends_at_the_first_non_digit(self):
        for tail, comment in (("pull/6#issuecomment-12abc", 12), ("pull/6#discussion_r-5y", 5),
                              ("issues/6#issuecomment-007x", 7)):
            with self.subTest(tail=tail):
                claim = self.only("See %s/%s ok\n" % (self.base(), tail), "url")
                self.assertEqual((claim["text"], claim["target"], claim["comment"]),
                                 ("%s/%s" % (self.base(), tail), 6, comment))

    def test_a_link_with_user_info_or_a_port_reaches_this_repository(self):
        for host in ("user@github.com", "user:secret@www.github.com", "GitHub.com:443", "github.com:80",
                     "me@github.com:8443", "github.com:123456", "github.com:"):
            for scheme in ("https", "http"):
                for tail, target, comment in (("pull/6#issuecomment-1", 6, 1), ("pull/7", 7, None), ("", None, None)):
                    with self.subTest(host=host, scheme=scheme, tail=tail):
                        url = "%s://%s/%s" % (scheme, host, SLUG) + ("/" + tail if tail else "")
                        claim = self.only("See %s ok\n" % url, "url")
                        self.assertEqual((claim["text"], claim["target"], claim["comment"]), (url, target, comment))

    def test_user_info_and_ports_do_not_make_other_hosts_this_repository(self):
        for url in ("https://github.com@evil.example/%s/pull/1" % SLUG, "https://user@evil.example/%s/pull/1" % SLUG,
                    "https://evil.example:443/%s/pull/1" % SLUG, "https://user@github.com.example/%s/pull/1" % SLUG,
                    "https://user@api.github.com/%s/pull/1" % SLUG, "https://github.com:443x/%s/pull/1" % SLUG,
                    "https://us/er@github.com/%s/pull/1" % SLUG):
            with self.subTest(url=url):
                self.assertEqual([c for c in self.claims("See %s ok\n" % url) if c["kind"] == "url"], [])

    def test_links_that_are_not_to_this_repository_are_not_claims(self):
        for url in ("https://github.com/other-org/other/pull/1#issuecomment-5", "https://github.com/%s-x/pull/1" % SLUG,
                    "https://github.com/x%s/pull/1" % SLUG, "https://gitlab.com/%s/pull/1" % SLUG,
                    "https://github.com/%s.git" % SLUG,
                    "https://api.github.com/repos/%s/issues/5" % SLUG, "github.com/%s/pull/1" % SLUG):
            with self.subTest(url=url):
                self.assertEqual([c for c in self.claims("See %s ok\n" % url) if c["kind"] == "url"], [])

    def test_duplicates_are_each_listed(self):
        url = self.base() + "/pull/1"
        self.assertEqual(len([c for c in self.claims("%s %s\n" % (url, url)) if c["kind"] == "url"]), 2)


class Quotes(Base):
    """Criterion 3, quote: delimiters, the attribution words, the nearest time, and code."""

    def test_straight_and_curly_quotes_list_the_text_inside(self):
        self.assertEqual(self.triples('The owner said "keep going" today.\n'), [("quote", None, "keep going")])
        self.assertEqual(self.triples("The owner said “keep going” today.\n"), [("quote", None, "keep going")])

    def test_every_attribution_word_counts_and_whole_words_only(self):
        for word in ("product owner", "owner", "received by", "instructed", "approved", "ruling", "Owner",
                     "PRODUCT OWNER"):
            with self.subTest(word=word):
                self.assertEqual(self.triples('It %s: "keep going".\n' % word), [("quote", None, "keep going")])
        for word in ("owners", "ownership", "unapproved", "rulings", "instruction", "receivedby"):
            with self.subTest(word=word):
                self.assertEqual(self.claims('It %s: "keep going".\n' % word), [])

    def test_a_quote_needs_the_word_in_its_own_sentence(self):
        self.assertEqual(self.claims('The owner is here. Then "keep going" happened.\n'), [])
        self.assertEqual(self.claims('The owner is here.\n\n"keep going" said someone.\n'), [])
        self.assertEqual(self.claims('- The owner.\n- "keep going"\n'), [])
        for body in ('- The owner\n- "keep going"\n', '* The owner\n* "keep going"\n', '1. The owner\n2. "keep going"\n',
                     '1) The owner\n2) "keep going"\n', '# The owner\n"keep going" said someone\n'):
            with self.subTest(body=body):
                self.assertEqual(self.claims(body), [])

    def test_an_abbreviation_does_not_end_the_sentence(self):
        for abbreviation in ("i.e.", "e.g.", "etc.", "vs.", "I.E.", "E.g.", "Etc.", "VS."):
            with self.subTest(abbreviation=abbreviation):
                body = 'The product owner, %s Joshua, said "x".\n' % abbreviation
                self.assertEqual(self.triples(body), [("quote", None, "x")])
                self.assertEqual(self.only(body, "quote")["sentence"], body.strip())
        self.assertEqual(self.triples('The owner (cats, dogs, etc. and more) said "x".\n'), [("quote", None, "x")])

    def test_a_full_stop_that_only_ends_an_abbreviation_look_alike_still_ends_the_sentence(self):
        for word in ("not.", "tetc.", "devs.", "ie.", "eg.", "x.i.e.", "x.etc."):
            with self.subTest(word=word):
                self.assertEqual(self.claims('The owner is %s Then "x" happened.\n' % word), [])

    def test_a_full_stop_inside_a_quote_does_not_end_the_sentence(self):
        data, _ = self.listing('The owner was: "nothing is failing. make sure you follow it, do not fail". Later.\n')
        self.assertEqual(data["claims"][0]["text"], "nothing is failing. make sure you follow it, do not fail")
        self.assertEqual(data["claims"][0]["sentence"],
                         'The owner was: "nothing is failing. make sure you follow it, do not fail".')

    def test_received_by_with_and_without_seconds_and_an_inline_date(self):
        for text, expected in (
                ('Owner, received by 16:45:53 EST on 2026-11-20: "go".', "2026-11-20 16:45:53 EST"),
                ('Owner, received by 16:45 EST on 2026-11-20: "go".', "2026-11-20 16:45 EST"),
                ('Owner, received by 9:05 UTC on 2026-01-02: "go".', "2026-01-02 9:05 UTC"),
                ('2026-11-18 and 2026-11-19.\n\nOwner, received by 16:45:53 EST: "go".', "2026-11-19 16:45:53 EST"),
                ('2026-11-18.\n\nOwner, received by 16:45 EST: "go".', "2026-11-18 16:45 EST"),
                ('2026-11-18. Owner, received by 16:45 EST: "go".', "2026-11-18 16:45 EST"),
                ('Owner, received by 16:45 EST: "go".', "16:45 EST"),
                ('Owner, RECEIVED  BY 16:45 EST ON 2026-11-20: "go".', "2026-11-20 16:45 EST"),
                ('Owner, received by 16:45 est: "go".', "16:45 est"),
                ('The owner, received by 12:30:15 est on 2026-01-02: "x"', "2026-01-02 12:30:15 est"),
                ('The owner, received by 12:30 Est on 2026-01-02: "x"', "2026-01-02 12:30 Est"),
                ('2026-01-01.\n\nOwner, received by 8:05 cEsT: "go".', "2026-01-01 8:05 cEsT"),
                ('Owner, received by 8:05 abcde: "go".', "8:05 abcde"),
                ('Owner, received by 8:05 abcdef: "go".', None),
                ('Owner, received by 12:30 on 2026-01-02: "x"', "2026-01-02"),
                ('Owner, received by 12:30 ON 2026-01-02: "x"', "2026-01-02"),
                ('Owner, received by 12:30 On: "x" on 2026-01-02', "2026-01-02"),
                ('Owner, received by 16:45 EST: "go". Later 2026-11-21.', "16:45 EST"),
                ('On 2026-11-20 the owner said "go".', "2026-11-20"),
                ('The owner said "go" on 2026-11-20.', "2026-11-20"),
                ('The owner said "go".', None),
                ('Received by the owner: "go" at noon.', None),
                ('Owner, received by 16:45 on 2026-11-20: "go".', "2026-11-20"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.only(text + "\n", "quote")["attributed"], expected)

    def test_the_nearest_time_in_the_sentence_wins_and_a_tie_goes_to_the_earlier(self):
        filler = " and then, after a good deal of other talk that goes on for quite a while, "
        body = 'On 2026-11-01 the owner said "a"%ssaid "b" received by 10:00 EST on 2026-11-02.\n' % filler
        got = [(c["text"], c["attributed"]) for c in self.claims(body)]
        self.assertEqual(got, [("a", "2026-11-01"), ("b", "2026-11-02 10:00 EST")])
        self.assertEqual(self.only('The owner: On 2026-11-01 "x" On 2026-11-02.\n', "quote")["attributed"],
                         "2026-11-01")

    def test_a_time_in_another_sentence_is_not_the_attribution(self):
        self.assertIsNone(self.only('On 2026-11-20 it began. The owner said "go".\n', "quote")["attributed"])

    def test_quotes_in_code_are_not_claims(self):
        for body in ('The owner said `"keep going"` today.\n', 'The owner said ``a "keep going" b`` today.\n',
                     'The owner said:\n```\n"keep going"\n```\n', 'The owner said:\n~~~\n"keep going"\n~~~\n',
                     'The owner said:\n````text\n"keep going"\n```\n````\n', 'The owner said:\n```\n"keep going"\n',
                     'The owner said `“keep going”` today.\n', '  ```\n  "keep going" owner\n  ```\n'):
            with self.subTest(body=body):
                self.assertEqual([c for c in self.claims(body) if c["kind"] == "quote"], [])

    def test_code_closed_before_the_quote_and_unmatched_backticks_do_not_hide_it(self):
        self.assertEqual(self.triples('```\ncode\n```\nThe owner said "keep going".\n'), [("quote", None, "keep going")])
        self.assertEqual(self.triples('A stray ` tick. The owner said "keep going".\n'), [("quote", None, "keep going")])

    def test_a_quote_may_wrap_one_line_but_not_a_paragraph(self):
        self.assertEqual(self.triples('The owner said "keep\ngoing" today.\n'), [("quote", None, "keep\ngoing")])
        self.assertEqual(self.claims('The owner said "keep\n\ngoing" today.\n'), [])

    def test_unbalanced_nested_empty_and_stray_quotes(self):
        for body, expected in (('The owner said "keep going.\n', []), ('The owner said keep going".\n', []),
                               ('The owner said "".\n', []), ('The owner said " ".\n', []),
                               ('The owner said "a" and "b.\n', ["a"]),
                               ('The owner said "a" "b" "c.\n', ["a", "b"]),
                               ("The owner said “a “b” c”.\n", ["b"]),
                               ("The owner said “keep going.\n", []), ("The owner said keep going”.\n", []),
                               ("The owner said “a” and \"b\".\n", ["a", "b"]),
                               ("The owner said 'keep going'.\n", []), ("The owner said ‘keep going’.\n", [])):
            with self.subTest(body=body):
                self.assertEqual([c["text"] for c in self.claims(body)], expected)

    def test_a_quote_over_a_sha_lists_both(self):
        got = self.triples('The owner said "see %s now".\n' % H)
        self.assertEqual(got, [("quote", None, "see %s now" % H), ("sha", "other", H)])

    def test_duplicates_are_each_listed(self):
        self.assertEqual(len(self.claims('The owner said "go" and "go".\n')), 2)


class Rulings(Base):
    """Criterion 3, ruling: Q-<name>: <word> tokens."""

    def test_rulings_record_name_and_word(self):
        data, _ = self.listing("Q-docs-carry: approve and Q-a1: reject-all, Q-x: ok.\nQ-y2-z: yes\n")
        got = [(c["text"], c["name"], c["word"], c["role"]) for c in data["claims"] if c["kind"] == "ruling"]
        self.assertEqual(got, [("Q-docs-carry: approve", "docs-carry", "approve", None),
                               ("Q-a1: reject-all", "a1", "reject-all", None), ("Q-x: ok", "x", "ok", None),
                               ("Q-y2-z: yes", "y2-z", "yes", None)])

    def test_look_alikes_are_not_rulings(self):
        for body in ("q-docs: approve", "Q-docs approve", "Q-: approve", "XQ-docs: approve", "Q-docs:approve",
                     "Q-docs: 123", "Q--a: b", "Q docs: approve", "-Q-docs: approve", "Q-docs:\napprove"):
            with self.subTest(body=body):
                self.assertEqual([c for c in self.claims(body + "\n") if c["kind"] == "ruling"], [])

    def test_a_ruling_inside_a_link_is_not_separate(self):
        url = "https://github.com/%s/pull/9#Q-a: b" % SLUG
        self.assertEqual([c["kind"] for c in self.claims("%s\n" % url)], ["url"])


class Guards(Base):
    """One test per guard the other tests left unpinned, each found by deleting or weakening the guard."""

    def quotes(self, body):
        return [(c["text"], c["attributed"]) for c in self.claims(body) if c["kind"] == "quote"]

    def test_an_included_line_has_the_em_dash_only(self):
        for dash in ("-", EN):
            with self.subTest(dash=dash):
                self.assertEqual(self.triples("- #12 %s abcdef1\n" % dash),
                                 [("ref", "other", "#12"), ("sha", "other", "abcdef1")])

    def test_a_time_inside_the_quote_is_ignored(self):
        self.assertEqual(self.quotes('The owner said "received by 10:00 EST on 2026-01-02" later.\n'),
                         [("received by 10:00 EST on 2026-01-02", None)])

    def test_a_tie_between_two_times_goes_to_the_earlier(self):
        self.assertEqual(self.quotes('On 2026-01-01 owner "x" owner received by 12:30 EST\n'), [("x", "2026-01-01")])

    def test_a_quote_is_listed_before_a_claim_that_starts_where_it_does(self):
        self.assertEqual(self.triples('The owner said "abcdef1 is the head".\n'),
                         [("quote", None, "abcdef1 is the head"), ("sha", "other", "abcdef1")])

    def test_a_backtick_fence_with_a_backtick_in_its_info_string_is_not_a_fence(self):
        self.assertEqual(self.quotes('``` a`b\nowner: "x"\n'), [("x", None)])
        self.assertEqual(self.quotes('~~~ a`b\nowner: "x"\n'), [])

    def test_a_fence_closes_only_with_a_mark_run_at_least_as_long(self):
        self.assertEqual(self.quotes('````\n```\nowner: "y"\n````\n'), [])
        self.assertEqual(self.quotes('~~~~\n~~~\nowner: "y"\n~~~~\n'), [])
        self.assertEqual(self.quotes('````\n```\n````\nowner: "z"\n'), [("z", None)])

    def test_a_heading_line_ends_the_sentence(self):
        self.assertEqual(self.quotes('The owner spoke\n# Title "x"\n'), [])

    def test_a_question_mark_and_an_exclamation_mark_end_the_sentence(self):
        for mark in ("?", "!"):
            with self.subTest(mark=mark):
                self.assertEqual(self.quotes('Did the owner ask%s "x" was said\n' % mark), [])

    def test_a_blank_line_ends_the_sentence(self):
        self.assertEqual(self.quotes('The owner\n\n"x"\n'), [])

    def test_a_curly_quote_does_not_span_a_blank_line(self):
        self.assertEqual(self.quotes("owner “a\n\nb”\n"), [])

    def test_each_backtick_run_pairs_with_the_next_run_of_its_length(self):
        self.assertEqual(self.quotes('owner `a` "x" `b`\n'), [("x", None)])

    def test_inline_code_does_not_cross_a_blank_line(self):
        self.assertEqual(self.quotes('owner `a\n\nb` "x"\n'), [])

    SEPARATORS = (" ", " ", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\r")

    def test_only_a_line_feed_ends_a_line_so_a_fence_needs_its_own_line(self):
        """Docstring: only a line feed ends a line. A mark run after a Unicode separator is not at a line start."""
        for separator in self.SEPARATORS:
            with self.subTest(separator=repr(separator)):
                self.assertEqual(self.quotes('a%s~~~\nowner "x"\n~~~\nowner "y"' % separator), [("x", None)])
                self.assertEqual(self.quotes('~~~\nowner "x"\nb%s~~~\nowner "y"\n~~~\n' % separator), [])

    def test_a_line_that_is_not_blank_by_space_tab_or_cr_does_not_end_a_code_span(self):
        for line in NOT_A_BLANK_LINE:
            with self.subTest(line=repr(line)):
                self.assertEqual(self.quotes('`a\n%s\nowner "x"\nb`' % line), [])
        for line in (" ", "\t", "\r", " \t \r"):
            with self.subTest(line=repr(line)):
                self.assertEqual(self.quotes('`a\n%s\nowner "x"\nb`' % line), [("x", None)])

    def refused_slug(self, project):
        wrapper = self.scratch_kit(project=project, name="kit%d" % len(os.listdir(self.root)))
        return self.run_wrapper(["--body-file", self.write("x")], self.env(), wrapper=wrapper)

    def test_a_repository_slug_that_is_not_owner_slash_name_is_refused(self):
        for slug in ("nowhere", "a/b/c", "a/", "/b", "a /b", "a/ b", "", "a\tb/c"):
            with self.subTest(slug=slug):
                result = self.refused_slug(json.dumps({"repository": {"slug": slug}}))
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                self.assertEqual(len(result.stderr.decode("utf-8").splitlines()), 1, result.stderr)
                self.assertIn("project.json", result.stderr.decode("utf-8"))
        self.assertEqual(self.refused_slug(json.dumps({"repository": {"slug": "o/n"}})).returncode, 0)


class Pinned(Base):
    """Round 4: one test per guard that deleting or weakening it left unnoticed, with the input that tells them apart."""

    def quotes(self, body):
        return [(c["text"], c["attributed"]) for c in self.claims(body) if c["kind"] == "quote"]

    def refs(self, body):
        return [(c["role"], c["text"]) for c in self.claims(body) if c["kind"] == "ref"]

    def kit_run(self, project, name):
        wrapper = self.scratch_kit(project=project, name=name)
        return self.run_wrapper(["--body-file", self.write("x")], self.env(), wrapper=wrapper), wrapper

    def assert_refused_project(self, result, label):
        self.assertEqual((result.returncode, result.stdout), (1, b""), label)
        lines = result.stderr.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1, (label, result.stderr))
        self.assertIn("project.json", lines[0], label)

    def test_a_project_file_that_is_missing_or_unreadable_is_refused(self):
        result, wrapper = self.kit_run('{"repository": {"slug": "o/n"}}', "missing")
        self.assertEqual(result.returncode, 0)
        project = os.path.join(os.path.dirname(os.path.dirname(wrapper)), "project.json")
        os.chmod(project, 0)
        if os.access(project, os.R_OK):
            os.remove(project)
            result = self.run_wrapper(["--body-file", self.write("x")], self.env(), wrapper=wrapper)
            self.assert_refused_project(result, "missing")
            self.skipTest("this user reads a mode 000 file")
        self.assert_refused_project(self.run_wrapper(["--body-file", self.write("x")], self.env(), wrapper=wrapper),
                                    "unreadable")
        os.chmod(project, 0o600)
        os.remove(project)
        self.assert_refused_project(self.run_wrapper(["--body-file", self.write("x")], self.env(), wrapper=wrapper),
                                    "missing")

    def test_a_project_file_without_a_repository_object_with_a_slug_is_refused(self):
        for number, project in enumerate(("{}", '{"repository": []}', '{"repository": "x"}', '{"repository": 5}',
                                          '{"repository": null}', '{"repository": {}}', "[]", "not json", "",
                                          '{"repository": {"slug": 5}}', '{"repository": {"slug": null}}')):
            with self.subTest(project=project):
                result, _ = self.kit_run(project, "project%d" % number)
                self.assert_refused_project(result, project)

    def test_a_ruling_inside_a_sha_is_dropped_whichever_starts_first(self):
        self.assertEqual(self.triples("Q-a: deadbee\n"), [("sha", "other", "deadbee")])

    def test_a_cut_just_after_a_quote_a_code_span_or_a_link_is_a_cut(self):
        link = "https://github.com/%s/pull/1" % SLUG
        for protected in ('"x"', "`c`", link):
            for after in ('\n\n"y"', '\n# H "y"', '\n- "y"'):
                with self.subTest(protected=protected, after=after):
                    got = self.quotes("The owner said %s%s\n" % (protected, after))
                    self.assertEqual(got, [("x", None)] if protected == '"x"' else [])

    def test_a_sentence_end_inside_a_quote_after_a_nested_span_is_not_a_cut(self):
        link = "https://github.com/%s/pull/1" % SLUG
        for body in ('The owner said "see %s now. more" ok. Then.\n' % link,
                     'The owner said "see `a` now. more" ok. Then.\n'):
            with self.subTest(body=body):
                quote = [c for c in self.claims(body) if c["kind"] == "quote"][0]
                self.assertEqual(quote["sentence"], body.split(" ok.")[0] + " ok.")

    def test_an_indented_run_of_four_or_a_run_of_two_does_not_open_a_fence(self):
        for body in ('    ~~~\nowner "x"\n    ~~~\n', '~~\nowner "x"\n~~\n'):
            with self.subTest(body=body):
                self.assertEqual(self.quotes(body), [("x", None)])
        self.assertEqual(self.quotes('   ~~~\nowner "x"\n   ~~~\n'), [])

    def test_a_fence_closes_with_up_to_three_spaces_and_trailing_blanks_of_its_own_mark_only(self):
        for body in ('```\n    ```\nowner "x"\n', '```\n     ```\nowner "x"\n', '~~~\n```\nowner "x"\n',
                     '```\n~~~\nowner "x"\n', '```\n``` x\nowner "x"\n'):
            with self.subTest(body=body):
                self.assertEqual(self.quotes(body), [])
        for closing in ("```", " ```", "   ```", "``` ", "```\t", "```\r", "``` \t \r", "````"):
            with self.subTest(closing=closing):
                self.assertEqual(self.quotes('```\ncode\n%s\nowner "x"\n' % closing), [("x", None)])

    def test_a_backtick_span_does_not_pair_across_a_fence(self):
        self.assertEqual(self.quotes('`owner "x"\n```\ncode\n```\n`\n'), [("x", None)])

    def test_a_quote_keeps_the_spaces_inside_its_marks(self):
        self.assertEqual(self.quotes('owner said " x "\n'), [(" x ", None)])
        self.assertEqual(self.quotes("owner said “ x ”\n"), [(" x ", None)])

    def test_an_attribution_word_may_have_any_whitespace_inside(self):
        for word in ("received  by", "received\tby", "received\nby", "product\towner"):
            with self.subTest(word=repr(word)):
                self.assertEqual(self.quotes('It was %s: "x".\n' % word), [("x", None)])

    def test_a_plus_bullet_and_a_six_hash_heading_end_a_sentence(self):
        for body in ('The owner said\n+ "x"\n', 'The owner said\n+\t"x"\n', 'The owner said\n###### "x"\n',
                     '###### The owner\n"x"\n'):
            with self.subTest(body=body):
                self.assertEqual(self.quotes(body), [])
        self.assertEqual(self.quotes('The owner said\n####### "x"\n'), [("x", None)])

    def test_a_line_of_blanks_or_a_crlf_blank_line_ends_a_sentence(self):
        for body in ('The owner\n \n"x"\n', 'The owner\n\t\n"x"\n', 'The owner\r\n\r\n"x"\r\n', 'The owner\n\r\n"x"\n'):
            with self.subTest(body=body):
                self.assertEqual(self.quotes(body), [])

    def test_a_line_of_spaces_tabs_and_carriage_returns_in_any_order_ends_a_code_span(self):
        for line in (" \r ", "\r \t\r", "\t\r\t", "\r\r"):
            with self.subTest(line=repr(line)):
                self.assertEqual(self.quotes('`a\n%s\nowner "x"\nb`' % line), [("x", None)])

    def test_a_received_by_time_needs_its_own_word_boundaries_and_widths(self):
        for body, expected in (('owner "x" xreceived by 10:00 EST.', None), ('owner "x" received by 123:00 EST.', None),
                               ('owner "x" received by 10:00 ONT.', "10:00 ONT"),
                               ('owner "x" received by 10:00 E.', None), ('owner "x" received by 10:00 ET.', "10:00 ET"),
                               ('owner "x" received by 10:00 EST on 2026-01-023.', "10:00 EST"),
                               ('On 2026-01-023 owner "x".', None), ('2026-01-023 owner "x" received by 10:00 EST', "10:00 EST"),
                               ('12026-01-02. owner "x" received by 10:00 EST', "10:00 EST"),
                               ('owner "x" Son 2026-01-02', None), ('owner "x" on 2026-01-02', "2026-01-02"),
                               ('owner "x" received by 10:00 EST on 2026-01-02', "2026-01-02 10:00 EST")):
            with self.subTest(body=body):
                self.assertEqual(self.quotes(body + "\n"), [("x", expected)])

    def test_a_head_or_base_line_takes_a_star_bullet_and_the_words_as_written(self):
        self.assertEqual(self.triples("* Head: %s\n" % H), [("sha", "head", H)])
        self.assertEqual(self.triples("- Base: %s\n" % H), [("sha", "base", H)])
        for word in ("HEAD", "head", "BASE", "base"):
            with self.subTest(word=word):
                self.assertEqual(self.triples("%s: %s\n" % (word, H)), [("sha", "other", H)])

    def test_the_main_baseline_phrase_takes_a_tab_any_case_and_starts_on_a_word(self):
        self.assertEqual(self.triples("fails on main\t%s\n" % H), [("sha", "main-baseline", H)])
        self.assertEqual(self.triples("FAILS ON MAIN %s\n" % H), [("sha", "main-baseline", H)])
        self.assertEqual(self.triples("fails on main\n%s\n" % H), [("sha", "other", H)])
        self.assertEqual(self.triples("xfails on main %s\n" % H), [("sha", "other", H)])
        self.assertEqual(self.triples("x fails on main %s\n" % H), [("sha", "main-baseline", H)])

    def test_the_main_baseline_phrase_at_the_very_start_of_a_body_that_ends_in_a_word_character(self):
        self.assertEqual(self.triples("fails on main %s" % H), [("sha", "main-baseline", H)])

    def test_an_included_line_needs_spaces_a_line_start_and_a_number_without_a_zero(self):
        for body, expected in (("- #12%s%s" % (EM, H), [("ref", "other", "#12"), ("sha", "other", H)]),
                               ("- #12 %s%s" % (EM, H), [("ref", "other", "#12"), ("sha", "other", H)]),
                               ("- #12%s %s" % (EM, H), [("ref", "other", "#12"), ("sha", "other", H)]),
                               ("- #0 %s %s" % (EM, H), [("sha", "other", H)]),
                               ("text - #12 %s %s" % (EM, H), [("ref", "other", "#12"), ("sha", "other", H)]),
                               ("- #12 %s 1234567" % EM, [("ref", "other", "#12")]),
                               ("  - #12 %s %s" % (EM, H), [("ref", "included", "#12"), ("sha", "included", H)])):
            with self.subTest(body=body):
                self.assertEqual(self.triples(body + "\n"), expected)

    def test_a_number_after_a_slash_is_not_a_reference_and_one_inside_a_link_is_the_links(self):
        for body in ("path/#12", "https://example.com/#12"):
            with self.subTest(body=body):
                self.assertEqual(self.refs(body + "\n"), [])
        url = "https://github.com/%s/issues/9?x=#12" % SLUG
        self.assertEqual(self.triples("See %s ok\n" % url), [("url", None, url)])
        self.assertEqual(self.triples("See %s and %s ok\n" % (H, url)), [("sha", "other", H), ("url", None, url)])
        self.assertEqual(self.triples("See %s and %s ok\n" % (url, H)), [("url", None, url), ("sha", "other", H)])

    def test_an_unmatched_colon_at_the_end_of_the_body_is_not_before_a_reference_at_its_start(self):
        self.assertEqual(self.refs("#5 and closes:"), [("other", "#5")])

    def test_a_link_to_a_slug_with_a_regex_character_needs_that_character(self):
        wrapper = self.scratch_kit(project='{"repository": {"slug": "o.x/n.y"}}', name="dotkit")
        body = "See https://github.com/o.x/n.y/pull/1 and https://github.com/oax/nby/pull/1 and https://github.com/o+x/n.y/pull/1\n"
        result = self.run_wrapper(["--body-file", self.write(body)], self.env(), wrapper=wrapper)
        self.assertEqual(result.returncode, 0, result.stderr)
        got = [c["text"] for c in self.check(result.stdout, body)["claims"] if c["kind"] == "url"]
        self.assertEqual(got, ["https://github.com/o.x/n.y/pull/1"])

    def test_a_sentence_end_inside_inline_code_is_not_a_cut(self):
        body = 'The owner said `a. b` "x".\n'
        self.assertEqual(self.quotes(body), [("x", None)])

    def test_a_link_ends_before_a_trailing_colon_and_exclamation_mark_and_keeps_a_tilde(self):
        url = "https://github.com/%s/pull/7" % SLUG
        for tail in (":", "!", "!!", ":!"):
            with self.subTest(tail=tail):
                self.assertEqual(self.only("See %s%s ok\n" % (url, tail), "url")["text"], url)
        self.assertEqual(self.only("See %s/~x ok\n" % url, "url")["text"], url + "/~x")

    def test_a_ruling_name_word_and_gap(self):
        for body, expected in (("Q-a: b-c", ["Q-a: b-c"]), ("Q-a:\tb", ["Q-a:\tb"]), ("Q-a:  b", ["Q-a:  b"]),
                               ("Q-a: b1", []), ("Q-a: b-", ["Q-a: b"]), ("Q-a: b--c", ["Q-a: b"]), ("Q-a: b_c", [])):
            with self.subTest(body=body):
                got = [c["text"] for c in self.claims(body + "\n") if c["kind"] == "ruling"]
                self.assertEqual(got, expected)
        self.assertEqual([c["word"] for c in self.claims("Q-a: b-c-d x\n") if c["kind"] == "ruling"], ["b-c-d"])

    def test_a_sha_is_joined_only_by_an_ascii_letter_digit_underscore_or_hyphen(self):
        for body in ("\u00e9%s" % H, "%s\u00e9" % H, "\u00e9%s\u00e9" % H):
            with self.subTest(body=body):
                self.assertEqual(self.triples(body + "\n"), [("sha", "other", H)])

    def make_git(self):
        folder = os.path.join(self.root, "gitbin")
        os.mkdir(folder)
        log = os.path.join(self.root, "git.log")
        path = os.path.join(folder, "git")
        with open(path, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nprintf "%s\\n" "$*" >> ' + log + "\nexit 0\n")
        os.chmod(path, 0o755)
        return folder, log

    def test_no_git_command_is_run_in_either_mode(self):
        folder, log = self.make_git()
        env = self.env()
        env["PATH"] = os.pathsep.join([folder, env["PATH"]])
        self.serve("Head: %s\n" % H)
        for args in (["--body-file", self.write("Head: %s\n#5 deadbee\n" % H)], ["--pr", "7"]):
            result = self.run_wrapper(args, env)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(log), "git was run")
        self.assertEqual(len(self.calls()), 1)

    def test_output_is_utf8_bytes_whatever_the_locale_and_stream_encoding(self):
        body = "The owner said “caf\u00e9 %s \U0001F600”. See #5.\n" % EM
        path = self.write(body)
        expected = self.run_script(["--body-file", path]).stdout
        self.assertIn("caf\u00e9".encode("utf-8"), expected)
        for settings in ({"LC_ALL": "C"}, {"LC_ALL": "en_US.ISO8859-1"}, {"LC_ALL": "C", "PYTHONIOENCODING": "ascii"},
                         {"LANG": "C", "LC_ALL": "en_US.ISO8859-1", "PYTHONIOENCODING": "ascii"}):
            with self.subTest(settings=settings):
                result = self.run_script(["--body-file", path], **settings)
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertEqual(result.stdout, expected)

    def test_the_fake_gh_passes_its_stderr_through_and_exits_its_code(self):
        process = subprocess.Popen([os.path.join(FAKE_GH, "gh"), "pr"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self.env(FAKE_GH_RC="4", FAKE_GH_STDERR="one\ntwo\nthree"))
        out, err = self.finish(process)
        self.assertEqual((process.returncode, out, err), (4, b"", b"one\ntwo\nthree\n"))

    def test_gh_stderr_is_never_passed_on_and_the_one_line_names_the_call(self):
        self.serve("x")
        result = self.run_script(["--pr", "7"], FAKE_GH_RC="1", FAKE_GH_STDERR="boom\nmore\nlines")
        self.assertEqual((result.returncode, result.stdout), (3, b""))
        self.assertEqual(result.stderr, b"provenance-claims: gh pr view 7 failed with exit status 1\n")


class PinnedRound5(Base):
    """Round 5: one test per guard that deleting or weakening it left unnoticed, with the input that tells them apart."""

    def quotes(self, body):
        return [(c["text"], c["attributed"]) for c in self.claims(body) if c["kind"] == "quote"]

    def sentences(self, body):
        """The sentences of the references in body, in order, each once."""
        found = []
        for claim in self.claims(body):
            if claim["kind"] == "ref" and claim["sentence"] not in found:
                found.append(claim["sentence"])
        return found

    def test_a_full_stop_before_a_crlf_ends_the_sentence(self):
        self.assertEqual(self.sentences("a #1.\r\nb #2"), ["a #1.", "b #2"])

    def test_a_quote_does_not_span_a_crlf_blank_line(self):
        self.assertEqual(self.quotes('owner said "a\r\n\r\nb" #1'), [])
        self.assertEqual(self.quotes("owner said “a\r\n\r\nb” #1"), [])
        self.assertEqual(self.quotes('owner said "a\r\nb" #1'), [("a\r\nb", None)])
        self.assertEqual(self.quotes("owner said “a\r\nb” #1"), [("a\r\nb", None)])

    def test_a_quote_spans_a_line_that_is_not_blank_by_space_tab_or_cr(self):
        for line in NOT_A_BLANK_LINE:
            with self.subTest(line=repr(line)):
                self.assertEqual(self.quotes('owner said "a\n%s\nb" #1' % line), [("a\n%s\nb" % line, None)])
                self.assertEqual(self.quotes("owner said “a\n%s\nb” #1" % line), [("a\n%s\nb" % line, None)])

    def test_a_quote_ends_at_a_line_of_only_spaces_tabs_and_carriage_returns(self):
        """The positive side of the test above: each allowed character alone, and all three mixed, make the line blank."""
        for line in (" ", "\t", "\r", " \t \r", "\t\r ", "\r \t"):
            with self.subTest(line=repr(line)):
                self.assertEqual(self.quotes('owner said "a\n%s\nb" #1' % line), [])
                self.assertEqual(self.quotes("owner said “a\n%s\nb” #1" % line), [])

    def test_only_spaces_tabs_and_carriage_returns_make_a_blank_line_between_sentences(self):
        for line in NOT_A_BLANK_LINE:
            with self.subTest(line=repr(line)):
                self.assertEqual(self.sentences("a #1\n%s\nb #2" % line), ["a #1\n%s\nb #2" % line])
        for line in ("", " ", "\t", "\r", " \t\r"):
            with self.subTest(line=repr(line)):
                self.assertEqual(self.sentences("a #1\n%s\nb #2" % line), ["a #1", "b #2"])

    def test_a_closing_fence_takes_only_spaces_tabs_and_carriage_returns_after_its_marks(self):
        for mark in ("~~~", "```"):
            for after in NOT_A_BLANK_LINE:
                with self.subTest(mark=mark, after=repr(after)):
                    self.assertEqual(self.quotes('%s\nowner "x"\n%s%s\nowner "y"' % (mark, mark, after)), [])
            for after in (" ", "\t", "\r"):
                with self.subTest(mark=mark, after=repr(after)):
                    self.assertEqual(self.quotes('%s\nowner "x"\n%s%s\nowner "y"' % (mark, mark, after)),
                                     [("y", None)])

    def test_a_baseline_result_on_the_last_line_without_a_line_feed(self):
        self.assertEqual([(c["role"], c["text"]) for c in self.claims("baseline %s #5" % EM) if c["kind"] == "ref"],
                         [("baseline", "#5")])
        self.assertEqual([c["role"] for c in self.claims("x\nBASELINE - #6") if c["kind"] == "ref"], ["baseline"])

    def test_a_percent_sign_is_part_of_a_link(self):
        link = "https://github.com/%s/blob/main/a%%20b.md" % SLUG
        self.assertEqual([c["text"] for c in self.claims("see %s here" % link) if c["kind"] == "url"], [link])

    def test_only_the_word_exemption_gives_the_role_exemption(self):
        for word in ("exemption", "Exemptions", "EXEMPTION"):
            with self.subTest(word=word):
                self.assertEqual([c["role"] for c in self.claims("%s #5" % word) if c["kind"] == "ref"], ["exemption"])
        for word in ("exempt", "exempted", "Exempt"):
            with self.subTest(word=word):
                self.assertEqual([c["role"] for c in self.claims("%s #5" % word) if c["kind"] == "ref"], ["other"])

    def test_the_exemption_role_is_the_text_exemption_wherever_it_sits_in_a_word(self):
        """Criterion 3: "in a sentence holding `exemption`". The test is for the text, not the whole word."""
        for word in ("preexemption", "nonexemption", "exemptions", "reexemptionx"):
            with self.subTest(word=word):
                self.assertEqual([c["role"] for c in self.claims("%s #5" % word) if c["kind"] == "ref"], ["exemption"])


class PinnedRound6(Base):
    """Round 6: guards that deleting or weakening left unnoticed."""

    def sentences(self, body):
        found = []
        for claim in self.claims(body):
            if claim["kind"] == "ref" and claim["sentence"] not in found:
                found.append(claim["sentence"])
        return found

    def test_only_a_space_a_tab_a_carriage_return_or_a_line_feed_after_a_stop_ends_a_sentence(self):
        for mark in (".", "?", "!"):
            for after in STOP_FOLLOWERS:
                with self.subTest(mark=mark, after=repr(after)):
                    self.assertEqual(self.sentences("a #1%s%sb #2" % (mark, after)),
                                     ["a #1" + mark, "b #2"])
            for after in NOT_A_STOP_FOLLOWER:
                with self.subTest(mark=mark, after=repr(after)):
                    body = "a #1%s%sb #2" % (mark, after)
                    self.assertEqual(self.sentences(body), [body])


#: Every whitespace character but a space, a tab and the line feed (which ends the line, never a gap inside one): the
#: patterns written `[ \t]` take a space and a tab only, so each of these is tried at every such place.
NOT_A_SPACE_OR_TAB = tuple(c for c in WHITESPACE if c not in " \t" and c != LINE_FEED)
#: What the allowed gap may be: one character at a time and mixed.
SPACE_OR_TAB_GAPS = (" ", "\t", " \t", "\t ", "  ", "\t\t")


class PinnedRound9(Base):
    """Round 9: every allowed character of every set is pinned on both sides, by one test per kind of set. A set is
    pinned when each allowed character alone and the characters mixed behave as allowed, and every other whitespace
    character does not."""

    def quotes(self, body):
        return [(c["text"], c["attributed"]) for c in self.claims(body) if c["kind"] == "quote"]

    def roles(self, body):
        return [(c["kind"], c["role"]) for c in self.claims(body)]

    def sentences(self, body):
        found = []
        for claim in self.claims(body):
            if claim["kind"] == "ref" and claim["sentence"] not in found:
                found.append(claim["sentence"])
        return found

    def test_the_blank_line_and_stop_sets_take_their_characters_mixed(self):
        for line in ("\t\r ", "\r \t", " \t\r \t\r"):
            with self.subTest(line=repr(line)):
                self.assertEqual(self.sentences("a #1\n%s\nb #2" % line), ["a #1", "b #2"])
                self.assertEqual(self.sentences("a #1\n\n%s\n%s\nb #2" % (line, line)), ["a #1", "b #2"])
                self.assertEqual(self.quotes('`a\n%s\nowner "x"\nb`' % line), [("x", None)])
        for after in ("\r\n", " \r\n", "\t \n", "\n \t\r\n"):
            with self.subTest(after=repr(after)):
                self.assertEqual(self.sentences("a #1.%sb #2" % after), ["a #1.", "b #2"])
        for mark in ("~~~", "```"):
            for after in (" \t", "\t\r ", " \t\r"):
                with self.subTest(mark=mark, after=repr(after)):
                    self.assertEqual(self.quotes('%s\nowner "x"\n%s%s\nowner "y"' % (mark, mark, after)), [("y", None)])

    def test_a_blank_line_run_of_any_length_is_one_boundary(self):
        for run in ("\n\n", "\n \n", "\n\t\n\r\n", "\n \n\t\n\r\n \t\r\n"):
            with self.subTest(run=repr(run)):
                self.assertEqual(self.sentences("a #1%sb #2" % run), ["a #1", "b #2"])

    def test_the_gaps_of_a_head_base_or_included_line_are_spaces_and_tabs_only(self):
        sha = "abcdef1"
        sites = (("%sHead: " + sha, "head"), ("-%sHead: " + sha, "head"), ("Head:%s" + sha, "head"),
                 ("%sBase: " + sha, "base"), ("- Base:%s" + sha, "base"))
        for template, role in sites:
            for gap in SPACE_OR_TAB_GAPS:
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.roles(template % gap), [("sha", role)])
            for gap in NOT_A_SPACE_OR_TAB:
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.roles(template % gap), [("sha", "other")])
        for template in ("%s- #12 — " + sha, "-%s#12 — " + sha, "- #12%s— " + sha, "- #12 —%s" + sha):
            for gap in SPACE_OR_TAB_GAPS:
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.roles(template % gap), [("ref", "included"), ("sha", "included")])
            for gap in NOT_A_SPACE_OR_TAB:
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.roles(template % gap), [("ref", "other"), ("sha", "other")])

    def test_the_gap_of_a_ruling_is_spaces_and_tabs_only(self):
        for gap in SPACE_OR_TAB_GAPS:
            with self.subTest(gap=repr(gap)):
                self.assertEqual([c["kind"] for c in self.claims("Q-a:%sb" % gap)], ["ruling"])
        for gap in NOT_A_SPACE_OR_TAB:
            with self.subTest(gap=repr(gap)):
                self.assertEqual(self.claims("Q-a:%sb" % gap), [])

    def test_the_gaps_of_a_time_and_a_date_are_spaces_and_tabs_only(self):
        full, time_only, date_only = "2026-11-20 16:45 EST", "16:45 EST", "2026-11-20"
        for template, allowed, other in (
                ('Owner, received%sby 16:45 EST: "go".', time_only, None),
                ('Owner, received by%s16:45 EST: "go".', time_only, None),
                ('Owner, received by 16:45%sEST: "go".', time_only, None),
                ('Owner, received by 16:45 EST%son 2026-11-20: "go".', full, date_only),
                ('Owner, received by 16:45 EST on%s2026-11-20: "go".', full, time_only),
                ('Owner on%s2026-11-20: "go".', date_only, None)):
            for gap in SPACE_OR_TAB_GAPS:
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.quotes(template % gap), [("go", allowed)])
            for gap in NOT_A_SPACE_OR_TAB:
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.quotes(template % gap), [("go", other)])

    def test_the_gaps_of_a_list_item_and_a_heading_are_spaces_and_tabs_only(self):
        for template in ("a #1\n%s- b #2", "a #1\n-%sb #2", "a #1\n+%sb #2", "a #1\n2)%sb #2",
                         "a #1\n#%sb #2", "a #1\n######%sb #2"):
            for gap in SPACE_OR_TAB_GAPS:
                body = template % gap
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.sentences(body), ["a #1", body.split("\n")[1].strip()])
            for gap in NOT_A_SPACE_OR_TAB:
                body = template % gap
                with self.subTest(template=template, gap=repr(gap)):
                    self.assertEqual(self.sentences(body), [body])
        for gap in SPACE_OR_TAB_GAPS:
            with self.subTest(heading_end=repr(gap)):
                self.assertEqual(self.sentences("#%sh #2\nc #3" % gap), ["#%sh #2" % gap, "c #3"])
        for gap in NOT_A_SPACE_OR_TAB:
            with self.subTest(heading_end=repr(gap)):
                self.assertEqual(self.sentences("#%sh #2\nc #3" % gap), ["#%sh #2\nc #3" % gap])


class AsciiCase(Base):
    """G5: "any case" is ASCII case. A letter that only a Unicode case fold ties to an ASCII one (U+017F long s, U+0130
    dotted I, U+0131 dotless i) does not make a word: the docstring says any ASCII case."""

    LONG_S, DOTTED_I, DOTLESS_I = "ſ", "İ", "ı"

    def roles(self, body, kind="ref"):
        return [c["role"] for c in self.claims(body) if c["kind"] == kind]

    def quotes(self, body):
        return [(c["text"], c["attributed"]) for c in self.claims(body) if c["kind"] == "quote"]

    def test_a_closing_keyword_is_found_in_any_ascii_case_only(self):
        for word in ("ClOsEs", "FIX", "rEsOlVeD", "fixed"):
            with self.subTest(word=word):
                self.assertEqual(self.roles("%s #5" % word), ["closing"])
        for word in ("FİX", "fıx", "reſolved", "cloſes", "reſolves", "fİxes"):
            with self.subTest(word=word):
                self.assertEqual(self.roles("%s #5" % word), ["other"])

    def test_the_baseline_words_are_found_in_any_ascii_case_only(self):
        for line in ("BaSeLiNe %s #5" % EM, "Fails ON main %s #5" % EM):
            with self.subTest(line=line):
                self.assertEqual(self.roles(line), ["baseline"])
        for line in ("baſeline %s #5" % EM, "baselİne %s #5" % EM, "faıls on main %s #5" % EM,
                     "fails on maİn %s #5" % EM, "faİls on main %s #5" % EM):
            with self.subTest(line=line):
                self.assertEqual(self.roles(line), ["other"])

    def test_an_attribution_word_is_found_in_any_ascii_case_only(self):
        for word in ("INSTRUCTED", "Product Owner", "RULING", "ApprovED", "Received By"):
            with self.subTest(word=word):
                self.assertEqual(self.quotes('%s "x"' % word), [("x", None)])
        for word in ("inſtructed", "rulİng", "rulıng", "receıved by", "ınstructed"):
            with self.subTest(word=word):
                self.assertEqual(self.quotes('%s "x"' % word), [])

    def test_received_by_and_on_are_found_in_any_ascii_case_only(self):
        self.assertEqual(self.quotes('owner "q" RECEIVED BY 10:00 est on 2026-01-02'), [("q", "2026-01-02 10:00 est")])
        self.assertEqual(self.quotes('owner "q" receıved by 10:00 EST'), [("q", None)])
        self.assertEqual(self.quotes('owner "q" ON 2026-01-02'), [("q", "2026-01-02")])

    def test_an_abbreviation_is_found_in_any_ascii_case_only(self):
        for text in ("a VS. b #1", "a E.G. b #1", "a I.E. b #1"):
            with self.subTest(text=text):
                self.assertEqual(self.only(text, "ref")["sentence"], text)
        for text in ("a vſ. b #1", "a İ.e. b #1", "a ı.e. b #1"):
            with self.subTest(text=text):
                self.assertEqual(self.only(text, "ref")["sentence"], "b #1")

    def test_a_link_is_found_in_any_ascii_case_only(self):
        base = "github.com/%s/pull/5" % SLUG
        for link in ("https://" + base, "HTTPS://" + base.upper(), "HttpS://Www." + base):
            with self.subTest(link=link):
                self.assertEqual([c["text"] for c in self.claims(link) if c["kind"] == "url"], [link])
        for link in ("httpſ://" + base, "https://gİthub.com/%s/pull/5" % SLUG, "https://gıthub.com/%s/pull/5" % SLUG,
                     "https://" + base.replace("github", "gıthub")):
            with self.subTest(link=link):
                self.assertEqual([c["text"] for c in self.claims(link) if c["kind"] == "url"], [])


class ClosedOutput(Base):
    """Criterion 6: a stdout that cannot be written (a reader that stopped early, as in `| head`) is exit 4 with one
    line on stderr, never a traceback and never exit 1, which is for bad arguments or a bad body file."""

    MESSAGE = "provenance-claims: stdout was closed before the listing was written"

    def assert_closed(self, code, stdout, stderr):
        self.assertEqual(code, 4, stderr)
        self.assertEqual(stdout, b"")
        text = stderr.decode("utf-8", "replace")
        self.assertNotIn("Traceback", text)
        self.assertNotIn("Exception ignored", text)
        self.assertEqual(text, self.MESSAGE + "\n")

    def test_a_reader_that_stops_after_a_hundred_bytes(self):
        process = subprocess.Popen([WRAPPER, "--body-file", self.write("#1 " * 2000)], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=self.env())
        self.addCleanup(process.kill)
        self.assertEqual(len(process.stdout.read(100)), 100)
        process.stdout.close()
        _, stderr = self.finish(process)
        self.assert_closed(process.returncode, b"", stderr)

    def test_a_pipe_whose_reader_is_already_gone_fails_the_final_flush_alike(self):
        """The listing is small enough to sit in the buffer, so the write that fails is the final flush."""
        read, write = os.pipe()
        os.close(read)
        process = subprocess.Popen([WRAPPER, "--body-file", self.write("x #1\n")], stdout=write,
                                   stderr=subprocess.PIPE, env=self.env())
        os.close(write)
        self.addCleanup(process.kill)
        _, stderr = self.finish(process)
        self.assert_closed(process.returncode, b"", stderr)

    def test_a_stdout_that_is_not_open_at_all(self):
        body = self.write("x #1\n")
        process = subprocess.Popen(["bash", "-c", 'exec "$0" --body-file "$1" >&-', WRAPPER, body],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
        self.addCleanup(process.kill)
        stdout, stderr = self.finish(process)
        self.assert_closed(process.returncode, stdout, stderr)

    def test_a_stdout_that_is_open_but_not_writable(self):
        """Any OSError of a write, not only a broken pipe: here EBADF, from a descriptor opened for reading."""
        readonly = os.open(self.write("", "readonly.txt"), os.O_RDONLY)
        process = subprocess.Popen([WRAPPER, "--body-file", self.write("x #1\n")], stdout=readonly,
                                   stderr=subprocess.PIPE, env=self.env())
        os.close(readonly)
        self.addCleanup(process.kill)
        _, stderr = self.finish(process)
        self.assert_closed(process.returncode, b"", stderr)

    def test_the_descriptor_opened_on_devnull_is_closed_after_it_is_moved_onto_stdout(self):
        """A stdout that is open but cannot be written (a read-only file) is replaced by /dev/null; the descriptor
        opened for that is closed once it is moved, so the open descriptors are the same before and after."""
        driver = self.write(DESCRIPTOR_DRIVER, "descriptors.py")
        readonly = os.open(self.write("", "readonly.txt"), os.O_RDONLY)
        process = subprocess.Popen([sys.executable, "-I", "-B", driver, MODULE, self.write("x #1\n")],
                                   stdout=readonly, stderr=subprocess.PIPE, env=self.env())
        os.close(readonly)
        self.addCleanup(process.kill)
        _, stderr = self.finish(process)
        lines = stderr.decode("utf-8", "replace").splitlines()
        self.assertEqual(lines[:1], [self.MESSAGE], stderr)
        code, before, after = (int(value) for value in lines[-1].split()[1:])
        self.assertEqual((lines[-1].split()[0], code), ("DESCRIPTORS", 4), stderr)
        self.assertEqual(after, before, "descriptors open before the run and after it")

    def test_a_listing_that_is_written_still_exits_0(self):
        result = self.run_script(["--body-file", self.write("#1 " * 2000)])
        self.assertEqual((result.returncode, result.stderr), (0, b""))

    def test_the_docstring_lists_exit_4(self):
        module = load("provenance_claims_exit_four", MODULE)
        self.assertRegex(module.__doc__, r"(?m)^  4 +stdout could not be written")


class BoundedWork(Base):
    """G26: a body at GitHub's limit of 65,536 characters is listed in bounded time, however its claims are spread.
    Each claim carries its whole sentence, so a body that is one long sentence makes a large output (hundreds of
    megabytes). The script's own work is timed with its output going to an unnamed temporary file, not a pipe (a
    reader that wakes up late on a loaded machine would be timed instead); the file is read, counted and closed
    after the timing."""

    LIMIT = 10
    SIZE = 65536
    HEADER = b'{\n "pr": null,\n "head": null,\n "body_sha256": "'
    CLAIM = b'"id": "C'

    def timed_listing(self, unit):
        """(seconds, claim count, first bytes, return code) of one run on unit repeated to SIZE characters. A run
        that is not done within LIMIT seconds is killed by a timer and fails the test on its own assertion."""
        body = (unit * (self.SIZE // len(unit) + 1))[:self.SIZE]
        with tempfile.TemporaryFile() as output:
            process = subprocess.Popen([WRAPPER, "--body-file", self.write(body)], stdout=output,
                                       stderr=subprocess.DEVNULL, env=self.env())
            self.addCleanup(process.kill)
            expired = []
            timer = threading.Timer(self.LIMIT, lambda: (expired.append(True), process.kill()))
            timer.daemon = True
            timer.start()
            started = time.monotonic()
            process.wait()
            seconds = time.monotonic() - started
            timer.cancel()
            if expired:
                self.fail("not done within %d seconds (%d characters of %r)" % (self.LIMIT, len(body), unit[:20]))
            output.seek(0)
            first, counted, tail = b"", 0, b""
            for chunk in iter(lambda: output.read(1 << 24), b""):
                first = first or chunk[:len(self.HEADER)]
                data = tail + chunk
                counted += data.count(self.CLAIM)
                tail = data[-(len(self.CLAIM) - 1):]
        return seconds, counted, first, process.returncode

    def test_a_body_at_the_size_limit_is_listed_within_the_bound(self):
        for name, unit, claims in (
                ("received-by quotes", 'owner "x" received by 10:00 EST 2026-01-01 ', 1524),
                ("quotes", 'owner "a" ', 6553), ("references", "#1 ", 21845), ("shas", "abcdef1 ", 8192),
                ("references, one to a line", "#1\n", 21845)):
            with self.subTest(name=name):
                seconds, counted, first, code = self.timed_listing(unit)
                self.assertEqual((code, first, counted), (0, self.HEADER, claims), name)
                self.assertLessEqual(seconds, self.LIMIT, name)


    MEMORY_LIMIT = 200 * 1000 * 1000
    MEMORY_FLOOR = 15 * 1000 * 1000

    def test_the_largest_listing_is_written_one_claim_at_a_time_in_small_memory(self):
        """The docstring: claims are written one at a time. 8,192 SHAs make 538 MB of output; a script that joined the
        output first would hold all of it. The peak is read in a fresh helper process, so no earlier child counts."""
        body = ("abcdef1 " * (self.SIZE // 8 + 1))[:self.SIZE]
        helper = self.write(MEMORY_HELPER, "memory.py")
        result = subprocess.run([sys.executable, "-I", "-B", helper, WRAPPER, self.write(body)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env(), timeout=120)
        self.assertEqual(result.stderr, b"")
        code, own, peak = (int(value) for value in result.stdout.split())
        self.assertEqual(code, 0)
        self.assertLessEqual(peak, self.MEMORY_LIMIT, "peak resident size %d bytes" % peak)
        # The reading checks itself: the script's own peak is above the helper's (a helper that read its own peak, or
        # printed a constant, is caught) and above what listing 8,192 SHAs needs (23 to 44 MB where measured).
        self.assertGreater(peak, own, "the helper read its own peak (%d), not the script's (%d)" % (own, peak))
        self.assertGreater(peak, self.MEMORY_FLOOR, "the helper read no script peak: %d" % peak)


class Fixture(Base):
    """Criterion 7: a copy of a real train PR body lists what the reviewer needs."""

    def setUp(self):
        super().setUp()
        with open(FIXTURE, "rb") as f:
            self.raw = f.read()

    def test_the_fixture_is_the_pr_body_as_fetched(self):
        self.assertEqual((len(self.raw), hashlib.sha256(self.raw).hexdigest()), (FIXTURE_BYTES, FIXTURE_SHA256))

    def test_fixture_lists_every_provenance_claim_the_reviewer_needs(self):
        data, _ = self.listing(self.raw)
        got = {(c["kind"], c["role"], c["text"]) for c in data["claims"]}
        url = "https://github.com/%s/pull/2126#issuecomment-7022409272" % SLUG
        for expected in (("sha", "head", "f3b7b2b2629180062f27f6fb8fba9bb1d4015b88"),
                         ("sha", "base", BASELINE_SHA),
                         ("sha", "included", "b8c4ff7ba19648489e5f5472d0f958b99c8eb5ac"),
                         ("sha", "included", "015231d8383b8fbbb276268ae2190d933f6445f6"),
                         ("sha", "included", "63f453082d51474708e23f2e8bf0c0d2b589872d"),
                         ("sha", "main-baseline", BASELINE_SHA),
                         ("url", None, url),
                         ("quote", None, "record my exceptions and merge any way"),
                         ("quote", None, "nothing is failing. make sure you follow the exemptions, don't fail on "
                                         "port numbers"),
                         ("ref", "included", "#2123"), ("ref", "included", "#2124"), ("ref", "included", "#2126"),
                         ("ref", "exemption", "#2126"), ("ref", "baseline", "#2150"),
                         ("ref", "baseline", "#2164"), ("ref", "baseline", "#2175"),
                         ("sha", "other", "ee46d6a")):
            self.assertIn(expected, got)
        by = {(c["kind"], c["text"]): c for c in data["claims"]}
        self.assertEqual([c["pr"] for c in data["claims"] if c["role"] == "included" and c["kind"] == "sha"],
                         [2123, 2124, 2126])
        link = by[("url", url)]
        self.assertEqual((link["target"], link["comment"]), (2126, 7022409272))
        owner = [c["attributed"] for c in data["claims"]
                 if c["kind"] == "quote" and c["text"] == "record my exceptions and merge any way"]
        self.assertEqual(owner, ["2026-11-20", None])
        self.assertIsNone(by[("quote", "nothing is failing. make sure you follow the exemptions, don't fail on "
                                       "port numbers")]["attributed"])
        self.assertEqual(len(data["claims"]),
                         len({(c["kind"], c["start"], c["end"]) for c in data["claims"]}))

    def test_nothing_inside_a_link_is_listed_as_a_sha_or_a_ref(self):
        data, _ = self.listing(self.raw)
        links = [(c["start"], c["end"]) for c in data["claims"] if c["kind"] == "url"]
        self.assertTrue(links)
        for claim in data["claims"]:
            if claim["kind"] in ("sha", "ref"):
                for start, end in links:
                    self.assertFalse(claim["start"] < end and start < claim["end"], claim)

    def test_pr_mode_lists_the_same_claims_as_the_body_file(self):
        body = self.raw.decode("utf-8")
        expected, _ = self.listing(self.raw, "--head", "f3b7b2b2629180062f27f6fb8fba9bb1d4015b88")
        self.serve(body, number=2346, head="f3b7b2b2629180062f27f6fb8fba9bb1d4015b88")
        result = self.run_script(["--pr", "2346"])
        self.assertEqual(result.returncode, 0, result.stderr)
        got = self.check(result.stdout, body)
        self.assertEqual(got["pr"], 2346)
        self.assertEqual(got["claims"], expected["claims"])
        self.assertEqual(got["head"], expected["head"])


class PullRequestMode(Base):
    """Criterion 2, 5 and 6: one gh call with the exact arguments, and exit 3 for any failure of it."""

    def test_one_gh_call_with_the_exact_arguments_and_the_pr_and_head_recorded(self):
        self.serve("Head: `%s`\n" % H, number=7, head=H2)
        result = self.run_script(["--pr", "7"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["pr view 7 --repo %s --json body,headRefOid,number" % SLUG])
        data = self.check(result.stdout, "Head: `%s`\n" % H)
        self.assertEqual((data["pr"], data["head"]), (7, H2))
        self.assertEqual([c["role"] for c in data["claims"]], ["head"])

    def test_the_body_hash_is_of_the_utf8_bytes_of_the_body(self):
        body = "café %s \U0001F600 #5\n" % EM
        self.serve(body)
        data = self.check(self.run_script(["--pr", "7"]).stdout, body)
        self.assertEqual(data["body_sha256"], hashlib.sha256(body.encode("utf-8")).hexdigest())

    def test_an_empty_body_lists_no_claims(self):
        self.serve("")
        result = self.run_script(["--pr", "7"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.check(result.stdout, "")["claims"], [])
        self.assertEqual(len(self.calls()), 1)

    def test_a_body_file_run_makes_no_gh_call(self):
        self.serve("x")
        self.listing("x", "--head", H)
        self.assertEqual(self.calls(), [])

    def exits_3(self, **env):
        result = self.run_script(["--pr", "7"], **env)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stdout, b"")
        lines = result.stderr.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("gh pr view", lines[0])
        self.assertNotIn("Traceback", lines[0])
        self.assertEqual(len(self.calls()), 1)

    def test_a_failing_gh_exits_3(self):
        self.serve("x")
        self.exits_3(FAKE_GH_RC="1", FAKE_GH_STDERR="boom\nmore")

    def test_a_failing_gh_exits_3_even_with_a_good_body_on_stdout(self):
        self.serve("Head: %s\n" % H)
        self.exits_3(FAKE_GH_RC="4")

    def test_gh_output_of_the_wrong_shape_exits_3(self):
        for text in ("", "not json", "[]", "null", "7", '"body"', "{}", '{"body": "x"}',
                     '{"body": "x", "headRefOid": "%s"}' % H, '{"headRefOid": "%s", "number": 7}' % H,
                     '{"body": null, "headRefOid": "%s", "number": 7}' % H,
                     '{"body": "x", "headRefOid": null, "number": 7}',
                     '{"body": "x", "headRefOid": 5, "number": 7}', '{"body": 5, "headRefOid": "%s", "number": 7}' % H,
                     '{"body": "x", "headRefOid": "%s", "number": "7"}' % H,
                     '{"body": "x", "headRefOid": "%s", "number": 7.0}' % H,
                     '{"body": "x", "headRefOid": "%s", "number": true}' % H,
                     '{"body": "x", "headRefOid": "%s", "number": 8}' % H,
                     '{"body": "\\ud800", "headRefOid": "%s", "number": 7}' % H,
                     '{"body": "x", "headRefOid": "%s", "number": 7} trailing' % H):
            with self.subTest(text=text):
                with open(self.out, "w", encoding="utf-8") as f:
                    f.write(text)
                if os.path.exists(self.log):
                    os.remove(self.log)
                self.exits_3()

    def test_gh_output_that_is_not_valid_utf8_exits_3(self):
        with open(self.out, "wb") as f:
            f.write(b'{"body": "x \xff", "headRefOid": "%s", "number": 7}' % H.encode("ascii"))
        self.exits_3()

    def test_a_gh_ended_by_a_signal_after_printing_a_good_reply_exits_3(self):
        self.serve("Head: %s\n" % H)
        self.exits_3(FAKE_GH_SIGNAL="9")

    def test_a_boolean_number_is_not_the_pull_request_number(self):
        with open(self.out, "w", encoding="utf-8") as f:
            f.write('{"body": "x", "headRefOid": "%s", "number": true}' % H)
        result = self.run_script(["--pr", "1"])
        self.assertEqual((result.returncode, result.stdout), (3, b""))

    def test_gh_missing_from_the_path_exits_3(self):
        result = self.run_wrapper(["--pr", "7"], dict(os.environ, PATH=os.pathsep.join([self.bin, "/usr/bin", "/bin"])))
        self.assertEqual((result.returncode, result.stdout), (3, b""))
        self.assertEqual(len(result.stderr.decode().splitlines()), 1)

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def interrupt(self, number):
        if not os.path.exists(WRAPPER):
            self.fail("missing: " + WRAPPER)
        pid_file = os.path.join(self.root, "gh.pid")
        process = subprocess.Popen([WRAPPER, "--pr", "7"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self.env(FAKE_GH_HANG="1", FAKE_GH_PID=pid_file))
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 20
        while not os.path.exists(pid_file) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(pid_file), "the fake gh never started")
        gh_pid = ""
        while not gh_pid.strip().isdigit() and time.monotonic() < deadline:
            with open(pid_file, encoding="utf-8") as f:
                gh_pid = f.read()
            time.sleep(0.01)
        self.assertTrue(gh_pid.strip().isdigit(), "the fake gh wrote no process id: %r" % gh_pid)
        self.assertEqual(len(self.calls()), 1)
        gh = int(gh_pid)
        process.send_signal(number)
        out, err = self.finish(process)
        self.assertEqual(process.returncode, 130, err)
        self.assertEqual(out, b"")
        self.assertNotIn(b"Traceback", err)
        self.assertEqual(len(self.calls()), 1)
        deadline = time.monotonic() + 20
        while self.alive(gh) and time.monotonic() < deadline:
            time.sleep(0.05)
        if self.alive(gh):
            os.kill(gh, signal.SIGKILL)
            self.fail("the interrupted script left its gh call running")

    def test_sigint_exits_130_without_a_traceback(self):
        self.interrupt(signal.SIGINT)

    def test_sigterm_exits_130_without_a_traceback(self):
        self.interrupt(signal.SIGTERM)

    def interrupt_while_loading(self, number):
        """The signal arrives while the script is still loading, before main() runs."""
        marker = os.path.join(self.root, "loading")
        wrapper = self.scratch_kit("open(%r, 'w').close()\ntime.sleep(60)\n" % marker)
        process = subprocess.Popen([wrapper, "--body-file", self.write("x")],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 20
        while not os.path.exists(marker) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(marker), "the scratch commit-check.py never ran")
        process.send_signal(number)
        out, err = self.finish(process)
        self.assertEqual(process.returncode, 130, err)
        self.assertEqual(out, b"")
        self.assertNotIn(b"Traceback", err)
        self.assertLessEqual(len(err.decode("utf-8", "replace").splitlines()), 1, err)

    def test_sigint_while_the_script_loads_exits_130_without_a_traceback(self):
        self.interrupt_while_loading(signal.SIGINT)

    def test_sigterm_while_the_script_loads_exits_130_without_a_traceback(self):
        self.interrupt_while_loading(signal.SIGTERM)

    def interrupt_inside_a_finalizer(self, number):
        """Python ignores an exception raised in a __del__ or a weakref callback, so a handler that raises would lose
        the interrupt: the signal here arrives inside a __del__ and the script must still end 130."""
        wrapper = self.scratch_kit("class Finalizer:\n    def __del__(self):\n        os.kill(os.getpid(), %d)\n"
                                   "        time.sleep(5)\n\n\nFinalizer()\n" % number)
        process = subprocess.Popen([wrapper, "--body-file", self.write("x")],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
        self.addCleanup(process.kill)
        out, err = self.finish(process)
        self.assertEqual(process.returncode, 130, (out, err))
        self.assertEqual((out, err), (b"", b""))

    def test_sigint_inside_a_finalizer_is_not_swallowed(self):
        self.interrupt_inside_a_finalizer(signal.SIGINT)

    def test_sigterm_inside_a_finalizer_is_not_swallowed(self):
        self.interrupt_inside_a_finalizer(signal.SIGTERM)

    def test_both_handlers_are_installed_before_any_other_module_loads(self):
        """Runs the script's code under an audit hook that records each module the script loads (an `import` event;
        a module the interpreter's start-up already loaded fires none) while a handler is still missing."""
        driver = self.write(DRIVER, "driver.py")
        process = subprocess.Popen([sys.executable, "-I", "-B", driver, MODULE, self.write("x")],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
        self.addCleanup(process.kill)
        out, err = self.finish(process)
        lines = err.decode("utf-8", "replace").splitlines()
        self.assertEqual(lines[-1:], ["UNPROTECTED []"], err)


MEMORY_HELPER = """import resource
import subprocess
import sys

process = subprocess.run([sys.argv[1], "--body-file", sys.argv[2]], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
if process.stderr:
    sys.stderr.write(process.stderr.decode("utf-8", "replace"))
unit = 1 if sys.platform == "darwin" else 1024
own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print(process.returncode, own * unit, peak * unit)
"""

DESCRIPTOR_DRIVER = """import importlib.util
import os
import sys

spec = importlib.util.spec_from_file_location("provenance_claims_descriptors", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
before = len(os.listdir("/dev/fd"))
code = module.main(["--body-file", sys.argv[2]])
after = len(os.listdir("/dev/fd"))
os.write(2, ("DESCRIPTORS %d %d %d\\n" % (code, before, after)).encode("ascii"))
"""

DRIVER = """import sys
import _signal

path = sys.argv[1]
with open(path, "rb") as f:
    code = compile(f.read(), path, "exec")
unprotected = []


def installed():
    for number in (_signal.SIGINT, _signal.SIGTERM):
        handler = _signal.getsignal(number)
        if not callable(handler) or handler is _signal.default_int_handler:
            return False
    return True


def hook(event, arguments):
    if event == "import" and arguments[0] != "_signal" and not installed():
        unprotected.append(arguments[0])


sys.addaudithook(hook)
sys.argv = [path, "--body-file", sys.argv[2]]
try:
    exec(code, {"__name__": "__main__", "__file__": path})
except SystemExit:
    pass
sys.stderr.write("UNPROTECTED %r\\n" % unprotected)
"""


if __name__ == "__main__":
    unittest.main()
