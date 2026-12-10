import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import _signal

from kit.runtime import settings

BODY = """Head: `abcdef1234`
- Base: 1234567abc
- #12 — `deadbeef12`
Closes #5 and fixes: #6. See #7, https://github.com/O/R/pull/9#issuecomment-123 and https://github.com/x/y/pull/1.
BASELINE — #2164, #2175 and pre-existing #3
pnpm test fails on main — #1998 abcdef9
The product owner said "ship it" received by 12:30 UTC on 2026-01-02. Exemption for #44.
Q-ruling-one: approved e.g. foo. Also `code #8 "not quote"` and abc1234 ABCDEF1.
```
"fenced owner quote" #99
```
"""
FAKE_GH = """#!{python}
import json, os, sys
mode = os.environ["FAKE_GH_MODE"]
if mode == "fail":
    sys.stderr.write("nope"); sys.exit(1)
if mode == "garbage":
    print("not json"); sys.exit(0)
data = {{"body": "Closes #5 see abcdef1", "headRefOid": "f" * 40, "number": 5}}
if mode == "other-number":
    data["number"] = 6
if mode == "bool-number":
    data["number"] = True
print(json.dumps(data))
"""


class ProvenanceBase(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules), patch.object(_signal, "signal", lambda *a: None):
            self.pc = runpy.run_path(str(scripts / "provenance-claims.py"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "bin").mkdir()
        gh = self.root / "bin" / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable))
        gh.chmod(0o755)
        project = self.root / "project.json"
        project.write_text(json.dumps({"repository": {"slug": "o/r"}}))
        self.pc["repository"].__globals__["PROJECT"] = str(project)
        self.project = project
        p = patch.dict(os.environ, {"PATH": "%s:%s" % (self.root / "bin", os.environ["PATH"]), "FAKE_GH_MODE": "ok"})
        p.start()
        self.addCleanup(p.stop)
        self.pc["running"].clear()

    def claims(self, text, slug="o/r"):
        return self.pc["claims"](text, slug)

    def only(self, text, kind=None):
        return [c for c in self.claims(text) if kind is None or c["kind"] == kind]

    def body_file(self, text):
        path = self.root / "body.md"
        path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return str(path)

    def run_main(self, *argv):
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
        with contextlib.redirect_stderr(err), patch.object(sys, "stdout", out):
            code = self.pc["main"](list(argv))
            out.flush()
            data = out.buffer.getvalue()
        return code, data.decode("utf-8"), err.getvalue()


class ProvenanceInputTests(ProvenanceBase):
    def test_arguments_body_file_and_repository_refusals(self):
        pc = self.pc
        self.assertEqual(pc["arguments"](["--pr", "7"]), (7, None, None))
        self.assertEqual(pc["arguments"](["--body-file", "f", "--head", "abcdef1"]), (None, "f", "abcdef1"))
        for bad in ([], ["--pr"], ["--pr", "0"], ["--pr", "x"], ["--pr", "1", "--pr", "2"], ["--pr", "1", "--body-file", "f"],
                    ["--pr", "1", "--head", "abcdef1"], ["--body-file", "f", "--head", "ABCDEF1"], ["--body-file", "f", "--head", "abc"],
                    ["--body-file", "-"], ["--what", "x"], ["--head", "abcdef1"]):
            with self.subTest(bad=bad), self.assertRaises(pc["Refused"]):
                pc["arguments"](bad)
        self.assertEqual(pc["read_body_file"](self.body_file("a\r\n﻿b")), "a\r\n﻿b")
        for bad in (str(self.root), str(self.root / "missing"), self.body_file(b"\xff\xfe")):
            with self.subTest(bad=bad), self.assertRaises(pc["Refused"]):
                pc["read_body_file"](bad)
        self.assertEqual(pc["repository"](), "o/r")
        for broken in ("{bad", '{"repository": {"slug": "x"}}', '{"repository": 3}', '{}'):
            self.project.write_text(broken)
            with self.subTest(broken=broken), self.assertRaisesRegex(pc["Refused"], "can't read"):
                pc["repository"]()

    def test_read_pull_request_uses_one_gh_call_and_validates_the_reply(self):
        pc = self.pc
        self.assertEqual(pc["read_pull_request"](5, "o/r"), ("Closes #5 see abcdef1", "f" * 40))
        for mode, message in (("fail", "failed with exit status 1"), ("garbage", "wrong shape"),
                              ("other-number", "wrong shape"), ("bool-number", "wrong shape")):
            with self.subTest(mode=mode), patch.dict(os.environ, {"FAKE_GH_MODE": mode}):
                with self.assertRaisesRegex(pc["GhFailed"], message):
                    pc["read_pull_request"](5, "o/r")
        with patch.dict(os.environ, {"PATH": str(self.root / "empty")}), self.assertRaisesRegex(pc["GhFailed"], "gh could not run"):
            pc["read_pull_request"](5, "o/r")

    def test_main_prints_the_deterministic_listing_and_maps_failures_to_exit_codes(self):
        text = "Head: abcdef1 Closes #5 — é\n"
        code, out, err = self.run_main("--body-file", self.body_file(text), "--head", "abcdef1")
        self.assertEqual((code, err), (0, ""))
        doc = json.loads(out)
        self.assertEqual(list(doc), ["pr", "head", "body_sha256", "claims"])
        self.assertEqual((doc["pr"], doc["head"], doc["body_sha256"]), (None, "abcdef1", hashlib.sha256(text.encode()).hexdigest()))
        self.assertEqual([c["id"] for c in doc["claims"]], ["C1", "C2"])
        self.assertEqual(list(doc["claims"][0]), ["id", "kind", "text", "start", "end", "line", "sentence", "role", "pr"])
        expected = json.dumps({"pr": None, "head": "abcdef1", "body_sha256": doc["body_sha256"], "claims": doc["claims"]},
                              ensure_ascii=False, indent=1) + "\n"
        self.assertEqual(out, expected)
        code, out, _ = self.run_main("--body-file", self.body_file("nothing here"))
        self.assertTrue(out.endswith('"claims": []\n}\n'))
        code, out, _ = self.run_main("--pr", "5")
        self.assertEqual((code, json.loads(out)["pr"], json.loads(out)["head"]), (0, 5, "f" * 40))
        with patch.dict(os.environ, {"FAKE_GH_MODE": "fail"}):
            code, out, err = self.run_main("--pr", "5")
        self.assertEqual((code, out, "gh pr view 5 failed" in err), (3, "", True))
        self.assertEqual(self.run_main("--bogus")[0::2], (1, self.pc["USAGE"] + "\n"))
        self.project.write_text("{bad")
        code, _, err = self.run_main("--body-file", self.body_file("x"))
        self.assertEqual((code, "can't read" in err), (1, True))

    def test_write_output_reports_a_closed_stdout_without_traceback(self):
        pc = self.pc
        class Closed:
            def write(self, data):
                raise BrokenPipeError()
            def flush(self):
                pass
        class Stdout:
            buffer = Closed()
        with patch.object(sys, "stdout", Stdout()):
            self.assertFalse(pc["write_output"](iter([b"x"])))
        with patch.object(sys, "stdout", io.StringIO()):  # no .buffer: stdout was never open
            self.assertFalse(pc["write_output"](iter([b"x"])))
        err = io.StringIO()
        with patch.object(sys, "stdout", io.StringIO()), contextlib.redirect_stderr(err), patch.object(os, "dup2") as dup2:
            code = pc["main"](["--body-file", self.body_file("Closes #5")])
        self.assertEqual((code, err.getvalue().strip()), (4, pc["STDOUT_CLOSED"]))
        self.assertEqual(dup2.call_args.args[1], 1)

    def test_interrupt_handler_kills_running_children_and_exits_130(self):
        killed = []
        class Proc:
            def kill(self):
                killed.append(1)
        self.pc["running"].append(Proc())
        with patch.dict(self.pc["interrupt"].__globals__, {"_exit": lambda code: killed.append(code)}):
            self.pc["interrupt"](2, None)
        self.assertEqual(killed, [1, 130])
        self.pc["running"].clear()


class ProvenanceClaimsTests(ProvenanceBase):
    def listing(self, text, slug="o/r"):
        return [(c["kind"], c["text"], c["role"]) for c in self.claims(text, slug)]

    def test_full_body_lists_every_kind_in_position_order_with_roles(self):
        found = self.claims(BODY)
        self.assertEqual([c["id"] for c in found], ["C%d" % n for n in range(1, len(found) + 1)])
        self.assertEqual([(c["kind"], c["text"], c["role"], c["line"]) for c in found], [
            ("sha", "abcdef1234", "head", 1), ("sha", "1234567abc", "base", 2), ("ref", "#12", "included", 3),
            ("sha", "deadbeef12", "included", 3), ("ref", "#5", "closing", 4), ("ref", "#6", "closing", 4),
            ("ref", "#7", "other", 4), ("url", "https://github.com/O/R/pull/9#issuecomment-123", None, 4),
            ("ref", "#2164", "baseline", 5), ("ref", "#2175", "baseline", 5), ("ref", "#3", "baseline", 5),
            ("ref", "#1998", "baseline", 6), ("sha", "abcdef9", "other", 6), ("quote", "ship it", None, 7),
            ("ref", "#44", "exemption", 7), ("ruling", "Q-ruling-one: approved", None, 8), ("ref", "#8", "other", 8),
            ("sha", "abc1234", "other", 8), ("ref", "#99", "other", 10)])
        by_text = {c["text"]: c for c in found}
        self.assertEqual(by_text["deadbeef12"]["pr"], 12)
        self.assertEqual((by_text["ship it"]["attributed"], by_text["Q-ruling-one: approved"]["name"],
                          by_text["Q-ruling-one: approved"]["word"]), ("2026-01-02 12:30 UTC", "ruling-one", "approved"))
        link = by_text["https://github.com/O/R/pull/9#issuecomment-123"]
        self.assertEqual((link["target"], link["comment"]), (9, 123))
        self.assertEqual(by_text["#5"]["sentence"], "- #12 \u2014 `deadbeef12`\nCloses #5 and fixes: #6.")
        for c in found:
            self.assertEqual(BODY[c["start"]:c["end"]], c["text"])

    def test_sha_rules_word_boundaries_digits_case_and_main_baseline(self):
        self.assertEqual(self.listing("a abcdef1 b"), [("sha", "abcdef1", "other")])
        for text in ("1234567", "ABCDEF1", "abcdef", "xabcdef1", "abcdef1x", "abcdef1_", "-abcdef1", "abcdef12345678901234567890123456789012345678901"):
            with self.subTest(text=text):
                self.assertEqual(self.only(text, "sha"), [])
        self.assertEqual(self.listing("\u00e9abcdef1"), [("sha", "abcdef1", "other")])
        self.assertEqual(self.listing("npm test fails on main `abcdef1`"), [("sha", "abcdef1", "main-baseline")])
        self.assertEqual(self.listing("xfails on main abcdef1"), [("sha", "abcdef1", "other")])
        self.assertEqual(self.listing("\ufeff  * Base: `abcdef1`"), [("sha", "abcdef1", "base")])
        self.assertEqual(self.listing("HEAD: abcdef1"), [("sha", "abcdef1", "other")])
        self.assertEqual(self.listing("- #5 \u2014 `abcdef1`"), [("ref", "#5", "included"), ("sha", "abcdef1", "included")])
        self.assertEqual(self.only("- #5 \u2014 1234567")[1:], [])  # an all-digit "sha" is not one

    def test_ref_rules_roles_and_exclusions(self):
        for text, role in (("Closes #5", "closing"), ("closes: #5", "closing"), ("Closes:#5", "closing"), ("Closes :#5", "closing"),
                           ("RESOLVED #5", "closing"), ("Closes::#5", "other"), ("Closes\n#5", "other"),
                           ("unfixed #5", "other"), ("See #5", "other"), ("baseline #5 \u2014 #6", "other"),
                           ("exemptions for #5", "exemption"), ("exempt #5", "other")):
            with self.subTest(text=text):
                self.assertEqual(self.only(text, "ref")[0]["role"], role)
        for text in ("a#5", "&#5", "x/#5", "##5", "#05", "#5a", "#5_"):
            with self.subTest(text=text):
                self.assertEqual(self.only(text, "ref"), [])
        self.assertEqual([c["role"] for c in self.only("Baseline \u2013 #1, #2\nnext #3 fails on main\nfails on main - #4")],
                         ["baseline", "baseline", "other", "baseline"])
        self.assertEqual([c["role"] for c in self.only("baseline pre-existing #1")], ["other"])

    def test_url_rules_case_userinfo_ports_comments_and_other_hosts(self):
        base = "https://github.com/o/r"
        text = " ".join([base + "/issues/4", "HTTP://User:pw@WWW.GitHub.com:443/O/R/pull/5#discussion_r77.", base + "/pull/6#issuecomment-8,",
                          base + "/actions", "(" + base + "/issues/7)", "*" + base + "/issues/9*", base + "-x/issues/1", base + ".git/x",
                          "https://github.com/o/other/issues/2", "https://evil.com/github.com/o/r/issues/3"])
        found = {c["text"]: (c["target"], c["comment"]) for c in self.claims(text) if c["kind"] == "url"}
        self.assertEqual(found, {
            base + "/issues/4": (4, None),
            "HTTP://User:pw@WWW.GitHub.com:443/O/R/pull/5#discussion_r77": (5, 77),
            base + "/pull/6#issuecomment-8": (6, 8),
            base + "/actions": (None, None),
            base + "/issues/7": (7, None),
            base + "/issues/9": (9, None)})
        refs = self.only("see https://github.com/o/r/issues/4 and #4", "ref")
        text = "see https://github.com/o/r/issues/4 and #4"
        self.assertEqual([(c["text"], c["start"]) for c in refs], [("#4", text.index("and #4") + 4)])
        self.assertEqual(self.only("https://github.com/o/r/commit/abcdef1")[0]["kind"], "url")

    def test_quote_rules_pairs_code_attribution_and_times(self):
        owner = 'The owner approved "keep this" on 2026-03-04. '
        self.assertEqual([(c["text"], c["attributed"]) for c in self.only(owner, "quote")], [("keep this", "2026-03-04")])
        for text in ('He said "x" today.', 'The owner said "" and "  ".', "The owner said 'single'.", 'owner "unbalanced',
                     'The owner said `"in code"` ok.', "```\nowner \"fenced\"\n```", 'The owner said "a\n\nb".'):
            with self.subTest(text=text):
                self.assertEqual(self.only(text, "quote"), [])
        self.assertEqual([c["text"] for c in self.only("The owner said \u201cone \u201ctwo\u201d\u201d")], ["two"])
        self.assertEqual(self.only('The owner said "wrapped\nline" ok.', "quote")[0]["text"], 'wrapped\nline')
        for text, value in (('Instructed "go" received by 09:15 est.', "09:15 est"),
                            ('2026-01-01\n\nInstructed "go" received by 09:15:30 Pst. 2027-02-02', "2026-01-01 09:15:30 Pst"),
                            ('2026-01-01 and 2026-01-05. Then owner "go" received by 09:15 est', "2026-01-05 09:15 est"),
                            ('Approved "go" received by 09:15 on 2026-01-02.', "2026-01-02"),
                            ('Approved "go" received by 09:15 est on 2026-01-02.', "2026-01-02 09:15 est"),
                            ('Approved on 2026-05-06 "go" and on 2026-05-09 elsewhere', "2026-05-06"),
                            ('Approved "go" ON 2026-05-06.', "2026-05-06"),
                            ('Approved "go".', None),
                            ('Ruling "on 2026-01-01 inside" only.', None)):
            with self.subTest(text=text):
                self.assertEqual([c["attributed"] for c in self.only(text, "quote")], [value])

    def test_ruling_and_precedence_between_kinds(self):
        self.assertEqual(self.listing("Q-a1-b2: Go-Ahead now"), [("ruling", "Q-a1-b2: Go-Ahead", None)])
        for text in ("xQ-a: yes", "Q-a:yes", "Q--a: yes", "Q-a: yes1", "Q-a: --"):
            with self.subTest(text=text):
                self.assertEqual(self.only(text, "ruling"), [])
        text = "https://github.com/o/r/pull/12 abcdef1"
        self.assertEqual([c["kind"] for c in self.claims(text)], ["url", "sha"])
        self.assertEqual([(c["kind"], c["text"]) for c in self.claims("Q-x: go #5 abcdef1")],
                         [("ruling", "Q-x: go"), ("ref", "#5"), ("sha", "abcdef1")])
        quote = 'The owner said "see #5 and abcdef1 now".'
        self.assertEqual(sorted(c["kind"] for c in self.claims(quote)), ["quote", "ref", "sha"])


class ProvenanceStructureTests(ProvenanceBase):
    def test_intervals_and_merged_spans(self):
        iv = self.pc["Intervals"]([(10, 20), (30, 40)])
        self.assertEqual([iv.overlaps(a, b) for a, b in ((0, 10), (0, 11), (19, 25), (20, 30), (35, 36), (40, 50), (5, 45))],
                         [False, True, True, False, True, False, True])
        self.assertEqual([iv.contains(p) for p in (9, 10, 19, 20, 35)], [False, True, True, False, True])
        self.assertEqual([iv.inside(p) for p in (10, 11, 19, 20, 40)], [False, True, True, False, False])
        iv.extend([(50, 60), (0, 5)])
        self.assertEqual(iv.spans, [(0, 5), (10, 20), (30, 40), (50, 60)])
        self.assertEqual(self.pc["merged"]([(5, 8), (1, 3), (2, 6), (10, 11)]), [(1, 8), (10, 11)])

    def test_code_spans_inline_runs_and_masking(self):
        pc = self.pc
        body = "a `x` b ``y ` z`` c\n\n```py\nfenced `no`\n```\n~~~\nopen to end `q`"
        fenced, inline = pc["code_spans"](body)
        self.assertEqual([body[a:b] for a, b in inline], ["`x`", "``y ` z``"])
        self.assertEqual([body[a:b] for a, b in fenced], ["```py\nfenced `no`\n```\n", "~~~\nopen to end `q`"])
        fenced, inline = pc["code_spans"]("``` has `tick\n`a`\nspan `broken\n\nacross` x")
        self.assertEqual(fenced, [])  # a backtick fence may not hold a backtick in its info string
        self.assertEqual(pc["inline_code"]("`a` ``b`` `c", 0, 12), [(0, 3), (4, 9)])
        self.assertEqual(pc["mask"]("ab\ncd ef", [(1, 5), (2, 4)]), "a \n   ef")
        pairs = pc["quote_pairs"]('say "one" and \u201ctwo\u201d "  " `"code"`', pc["code_spans"]('say "one" and \u201ctwo\u201d "  " `"code"`')[1])
        self.assertEqual([(p[2], p[3]) for p in pairs], [(5, 8), (15, 18)])

    def test_sentences_boundaries_and_body_lookups(self):
        pc = self.pc
        text = "One. Two e.g. x, i.e. y! Three?\n- item one. more\n# Title\nafter\n\npara"
        spans = pc["sentences"](text, pc["Intervals"]())
        self.assertEqual([text[a:b].strip() for a, b in spans],
                         ["One.", "Two e.g. x, i.e. y!", "Three?", "- item one.", "more", "# Title", "after", "para"])
        quoted = 'He said "Stop. Go." then left. End'
        inside = self.pc["Intervals"]([(8, 18)])
        self.assertEqual([quoted[a:b] for a, b in pc["sentences"](quoted, inside)], ['He said "Stop. Go." then left.', "End"])
        body = pc["Body"]("first line. Exemption here\nsecond \"owner\" line", pc["Intervals"]())
        self.assertEqual((body.line_of(0), body.line_of(30), body.line_start(30)), (1, 2, 27))
        self.assertEqual(body.sentence(0), "first line.")
        self.assertEqual((body.holds_exemption(0), body.holds_exemption(15), body.holds_attribution_word(15)), (False, True, True))
        self.assertEqual(pc["baseline_dash"]("x baseline \u2014 #1\nnone", 0), 11)
        self.assertIsNone(pc["baseline_dash"]("x baseline no dash\n", 0))
        self.assertIsNone(pc["baseline_dash"]("plain \u2014 #1", 0))
