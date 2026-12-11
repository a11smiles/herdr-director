import contextlib
import io
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    WIKI = runpy.run_path(str(SCRIPTS / "exemption_wiki_check.py"))
delivery_check, set_status = WIKI["delivery_check"], WIKI["set_status"]

URL = "https://github.com/example/project/pull/9#issuecomment-1"
SOURCE = "https://github.com/example/project/issues/12#issuecomment-42"
QUOTE = '"approved", received by 10:30:00 EST'


def entry(quote=QUOTE, source=SOURCE, spans="PR #9", lines=("commit abcd1234 has no Refs #7 line",), until="done",
          urls=(URL,)):
    return ["**Quote:** " + quote, "**Source:** " + source, "**Spans:** " + spans, "**Exempt lines:**", "```", *lines,
            "```", "**Until:** " + until, "**PR comments:**", *("- " + u for u in urls)]


def page(*sections):
    return "\n".join(["# Delivery exemptions", ""] + [line for number, body in sections
                                                       for line in ["## DE-%d" % number, *body, ""]])


def comment(body, login="owner", url=URL, updated="t1"):
    return {"html_url": url, "body": body, "user": {"login": login}, "updated_at": updated}


def exemption_body(link):
    return "\n".join(["## Product-owner delivery exemption", "", "**Wiki entry:** " + link, "",
                      "**Exempt lines:**", "```", "commit abcd1234 has no Refs #7 line", "```"])


class ExemptionWikiPageTests(unittest.TestCase):
    def test_entries_split_at_level_one_and_two_headings_outside_fences_and_repeats_are_dropped(self):
        text = "\r\n".join(["intro", "## DE-1", "a", "```", "## DE-9", "# not a heading", "```", "b", "## DE-2", "c",
                            "# Next", "dropped", "## DE-1", "again", "### sub", "## DE-3", "last"])
        entries, repeated = WIKI["split_entries"](text)
        self.assertEqual(repeated, {1})
        self.assertEqual(entries[1], ["a", "```", "## DE-9", "# not a heading", "```", "b"])
        self.assertEqual(entries[2], ["c"])
        self.assertEqual(entries[3], ["last"])
        self.assertEqual(WIKI["public_link"](3), WIKI["BASE"] + "3")

    def test_fields_and_blocks_and_problems_name_what_an_entry_lacks(self):
        found = WIKI["fields"](entry(urls=(URL, URL + "x")))
        self.assertEqual(found["Spans"], ["PR #9"])
        self.assertEqual(found["Exempt lines"], ["", "```", "commit abcd1234 has no Refs #7 line", "```"])
        self.assertEqual(WIKI["back_links"](entry(urls=(URL, URL + "x"))), {URL, URL + "x"})
        self.assertEqual(WIKI["back_links"](["**PR comments:** " + URL + ", other"]), {URL + ","})
        self.assertTrue(WIKI["has_block"](["```", " ", "x", "```"]))
        self.assertFalse(WIKI["has_block"](["```", " ", "```", "x"]))
        self.assertFalse(WIKI["has_block"](["text"]))
        table = [(entry(), []), (entry(quote="no quote"), ["quote", "time"]),
                 (entry(quote='"only quote"'), ["time"]), (entry(quote="received by 10:30:00 EST"), ["quote"]),
                 (entry(quote='"x" received by 10:30:00 EST'), []),
                 (entry(source="none", spans=" ", lines=(), until=""), ["source", "spans", "exempt lines", "until"])]
        for lines, missing in table:
            with self.subTest(missing=missing):
                self.assertEqual(WIKI["entry_problems"](lines), missing)
        self.assertEqual(WIKI["entry_problems"]([]), ["quote", "time", "source", "spans", "exempt lines", "until"])

    def test_reason_names_why_a_link_does_not_resolve(self):
        good = page((1, entry()), (3, entry(urls=("https://x/other",))), (4, entry(until="")))
        dup = good + "\n## DE-1\n" + "\n".join(entry()) + "\n"
        reason, link = WIKI["reason"], WIKI["public_link"]
        table = [
            ("https://nope", good, "malformed link"),
            (link(1), None, WIKI["NO_PAGE"]),
            (link(1), good, None),
            (link(2), good, "the page has no entry DE-2"),
            (link(3), good, "entry DE-3 does not link back to " + URL),
            (link(4), good, "entry DE-4 has no until"),
            (link(1), dup, "entry DE-1 appears more than once"),
        ]
        for value, text, expected in table:
            with self.subTest(expected=expected):
                self.assertEqual(reason(value, URL, text), expected)

    def test_read_page_returns_the_text_at_main_or_refuses_unreadable_entries(self):
        read = WIKI["read_page"]
        calls = []

        def git_ok(*args):
            calls.append(args)
            return listing[0] if args[0] == "ls-tree" else "TEXT"

        for listing, expected in ((["  "], None), (["100644 blob abc\tpath"], "TEXT")):
            with self.subTest(expected=expected), patch.object(delivery_check, "git_ok", git_ok):
                self.assertEqual(read("HEAD1"), expected)
        self.assertEqual(calls[-1], ("show", "HEAD1:" + WIKI["PAGE"]))
        with patch.object(delivery_check, "git_ok", lambda *a: "040000 tree abc\tpath"):
            with self.assertRaises(set_status.Failure) as caught:
                read("HEAD1")
        self.assertIn("isn't a file", str(caught.exception))


class ExemptionWikiCheckTests(unittest.TestCase):
    def run_check(self, comments, selected=None, snapshot=None, links=(), owner="owner", page_text=None, head="h"):
        page_text = page((1, entry())) if page_text is None else page_text
        out = io.StringIO()
        link1 = WIKI["public_link"](1)
        comments = [dict(c, body=c["body"].replace("LINK", link1)) if c["body"] else c for c in comments]
        with patch.object(set_status, "gh", lambda *a, **k: {"commit": {"sha": head}}), \
                patch.object(delivery_check, "is_commit", lambda sha: sha == "h"), \
                patch.object(delivery_check, "main_owner_login", lambda sha: owner), \
                patch.object(delivery_check, "read_comments", lambda n: comments), \
                patch.object(WIKI["read_page"].__globals__["delivery_check"], "git_ok",
                             lambda *a: "100644 blob x\tp" if a[0] == "ls-tree" else page_text), \
                contextlib.redirect_stdout(out):
            code = WIKI["check"](9, selected, snapshot=snapshot, verified_links=links)
        return code, out.getvalue().splitlines()

    def test_check_reports_each_unresolved_link_or_the_ok_line(self):
        good = comment(exemption_body("LINK"))
        self.assertEqual(self.run_check([good, comment("not an exemption"), comment(None),
                                         comment(exemption_body("LINK"), login="someone", url="u2")]),
                         (0, ["PR #9: every exemption wiki link resolves"]))
        code, lines = self.run_check([comment(exemption_body("https://bad"))])
        self.assertEqual((code, lines), (2, ["unresolved exemption wiki link: PR #9 https://bad: malformed link"]))
        body = "## Product-owner delivery exemption\n\nno link\n"
        self.assertEqual(self.run_check([comment(body)])[1],
                         ["unresolved exemption wiki link: PR #9 none: " + WIKI["NO_LINE"]])
        self.assertEqual(self.run_check([good], owner=None), (0, ["PR #9: every exemption wiki link resolves"]))
        with self.assertRaises(set_status.Failure) as caught:
            self.run_check([good], head="elsewhere")
        self.assertIn("isn't in this repository", str(caught.exception))

    def test_check_with_selected_comments_and_snapshot_requires_each_to_match(self):
        good = comment(exemption_body("LINK"))
        link1 = WIKI["public_link"](1)
        digest = delivery_check.comment_digest(dict(good, body=good["body"].replace("LINK", link1)))
        other = comment(exemption_body("LINK"), url="u2")
        self.assertEqual(self.run_check([good, other], selected=[URL]), (0, ["PR #9: every exemption wiki link resolves"]))
        self.assertEqual(self.run_check([other], selected=[URL, "u3"])[1], [
            "unresolved exemption wiki link: PR #9 none: wiki check did not see " + URL,
            "unresolved exemption wiki link: PR #9 none: wiki check did not see u3"])
        self.assertEqual(self.run_check([good], selected=[URL], snapshot=digest, links=(link1,)),
                         (0, ["PR #9: every exemption wiki link resolves"]))
        self.assertEqual(self.run_check([good], selected=[URL], snapshot=("0" * 64, ""), links=(link1,))[1],
                         ["unresolved exemption wiki link: PR #9 %s: %s" % (URL, WIKI["CHANGED"])])
        self.assertEqual(self.run_check([other], selected=[URL], snapshot=digest, links=(link1,))[1],
                         ["unresolved exemption wiki link: PR #9 %s: %s" % (URL, WIKI["MISSING_COMMENT"])])
        self.assertEqual(self.run_check([good], selected=[URL], snapshot=digest, links=("",))[1],
                         ["unresolved exemption wiki link: PR #9 (empty): malformed link"])

    def test_main_parses_arguments_and_reports_failures_as_exit_three(self):
        main = WIKI["main"]
        digest = "a" * 64
        seen = []

        def fake(number, selected=None, *, snapshot=None, verified_links=()):
            seen.append((number, selected, snapshot, verified_links))
            return 0

        with patch.dict(main.__globals__, {"check": fake}):
            self.assertEqual(main(["5"]), 0)
            self.assertEqual(main(["5", "--comments", "u1", "u2"]), 0)
            self.assertEqual(main(["5", "--comments"]), 0)
            self.assertEqual(main(["5", "--comment", "u", "--sha256", digest, "--updated", "t", "--link", "L1",
                                   "--link", "L2"]), 0)
        self.assertEqual(seen, [(5, None, None, ()), (5, ["u1", "u2"], None, ()), (5, [], None, ()),
                                (5, ["u"], (digest, "t"), ["L1", "L2"])])
        for bad in ([], ["x"], ["0"], ["5", "--bogus"], ["5", "--comment", "u", "--sha256", "zz", "--updated", "t",
                                                         "--link", "L"],
                    ["5", "--comment", "u", "--sha256", digest, "--updated", "t", "--bad", "L"],
                    ["5", "--comment", "u", "--sha256", digest, "--updated", "t", "--link"]):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(bad), 1)
                self.assertEqual(err.getvalue(), WIKI["USAGE"] + "\n")

        def broken(*a, **k):
            raise set_status.Failure("no gh")

        with patch.dict(main.__globals__, {"check": broken}), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["5"]), 3)
        self.assertEqual(err.getvalue(), "exemption-wiki-check: no gh\n")
