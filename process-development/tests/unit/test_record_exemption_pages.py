from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import exemptions

TOOL = Path(exemptions.__file__).resolve().parents[1] / "scripts" / "record_exemption.py"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    WRITER = runpy.run_path(str(TOOL))

UNTIL = WRITER["UNTIL"]
LINE_A = "commit abcd1234 has no Refs #7 line"
LINE_B = "commit 1234abcd has no Lane: Standard line"
URL_1 = "https://github.com/example/project/pull/9#issuecomment-1"
URL_2 = "https://github.com/example/project/pull/10#issuecomment-2"
SOURCE = "https://github.com/example/project/issues/12#issuecomment-42"
QUOTE = '"approved", received by 10:30:00 EST'


def entry_lines(quote=QUOTE, source=SOURCE, spans="PR #9, task #7", lines=(LINE_A,), until=UNTIL, urls=(URL_1,)):
    return ["", "**Quote:** " + quote, "", "**Source:** " + source, "", "**Spans:** " + spans, "",
            "**Exempt lines:**", "```", *lines, "```", "", "**Until:** " + until, "", "**PR comments:**",
            *("- " + url for url in urls)]


PAGE = "\n".join(["# Delivery exemptions", "", "- Last changed: 2026-01-01 00:00 EST", "", "## DE-1",
                  *entry_lines(), "", "## Change history", "", "| When | What | Why | Quote | Status |", "| --- | --- | --- | --- | --- |",
                  "| 2026-01-01 00:00 EST | first | why | q | accepted |", "", "## Notes", "text", ""])


class RecordExemptionTextTests(unittest.TestCase):
    def test_values_from_callers_are_shown_on_one_escaped_line(self):
        esc, last_line = WRITER["esc"], WRITER["last_line"]
        self.assertEqual(esc("a\\b\r\n\tc\x01d\x7fe"), "a\\\\b\\r\\n\\tc\\x01d\\x7fe")
        self.assertEqual(esc(None), "None")
        self.assertEqual(last_line("first\n  \n  last one \n\n"), "last one")
        self.assertEqual(last_line("  \n"), "no output")
        self.assertEqual(last_line("x\nbad\x00"), "bad\\x00")

    def test_record_options_parse_once_each_and_collect_every_line(self):
        parse = WRITER["parse_options"]
        self.assertEqual(parse(["--quote", "q", "--received", "r", "--source", "s", "--line", "a", "--line", "b"]),
                         ("q", "r", "s", ["a", "b"]))
        self.assertEqual(parse([]), (None, None, None, []))
        for bad in (["--quote"], ["--other", "x"], ["--quote", "a", "--quote", "b"], ["q"]):
            with self.subTest(bad=bad):
                self.assertIsNone(parse(bad))

    def test_options_are_refused_with_the_first_reason_before_any_call(self):
        refuse, good = WRITER["argument_refusal"], ("ok", "received by 10:30:00 EST", SOURCE, [LINE_A])
        self.assertIsNone(refuse(*good))
        table = [((None,) + good[1:], "no quote"), (("  ",) + good[1:], "no quote"),
                 (('a"b',) + good[1:], WRITER["QUOTE_CHARS"]), (("a\nb",) + good[1:], WRITER["QUOTE_CHARS"]),
                 (("ok", None, SOURCE, [LINE_A]), "no received-by time"),
                 (("ok", "10:30", SOURCE, [LINE_A]), "malformed time: 10:30; it must be received by HH:MM:SS EST"),
                 (("ok", good[1], SOURCE, []), "no line"), (("ok", good[1], None, [LINE_A]), "no source link"),
                 (("ok", good[1], "http://x", [LINE_A]), "no source link")]
        for args, reason in table:
            with self.subTest(reason=reason):
                self.assertEqual(refuse(*args), reason)

    def test_the_posted_comment_has_the_installed_format(self):
        body = WRITER["comment_body"]("ok", "received by 10:30:00 EST", SOURCE, "https://wiki/de-3", [LINE_A, LINE_B])
        self.assertEqual(body.split("\n"), [
            "## Product-owner delivery exemption", "", "**Approval (product owner):**",
            '- "ok", received by 10:30:00 EST', "", "**Source:** " + SOURCE, "", "**Wiki entry:** https://wiki/de-3", "",
            "**Exempt lines:**", "```", LINE_A, LINE_B, "```", ""])


class RecordExemptionEntryTests(unittest.TestCase):
    def test_an_entry_exposes_its_fields_block_spans_and_links(self):
        entry = entry_lines(lines=(LINE_A, LINE_B), spans="PR #9, task #7, PR #10, task #8", urls=(URL_1, URL_2))
        self.assertEqual(WRITER["spans_of"](entry), ["PR #9, task #7", "PR #10, task #8"])
        self.assertEqual(WRITER["exempt_of"](entry), [LINE_A, LINE_B])
        self.assertEqual(WRITER["urls_of"](entry), [URL_1, URL_2])
        self.assertEqual(WRITER["field_text"](entry, "Source"), SOURCE)
        self.assertEqual(WRITER["field_text"](entry, "Missing"), "")
        self.assertTrue(WRITER["has_approval"](entry, QUOTE))
        self.assertFalse(WRITER["has_approval"](entry, '"other", received by 10:30:00 EST'))
        opening, close = WRITER["block_of"](entry)
        self.assertEqual((entry[opening], entry[close]), ("```", "```"))
        self.assertEqual(WRITER["label_index"](entry, "Until"), entry.index("**Until:** " + UNTIL))
        self.assertIsNone(WRITER["label_index"](entry, "Nothing"))
        self.assertEqual(WRITER["field_end"](entry, 1), 3)
        self.assertEqual(WRITER["field_end"](entry, WRITER["label_index"](entry, "PR comments")), len(entry))
        self.assertEqual(list(WRITER["page_entries"](PAGE)), [1])

    def test_copies_that_differ_in_quote_source_or_until_are_named_as_a_disagreement(self):
        disagreement = WRITER["disagreement"]
        base = ("main", entry_lines())
        self.assertIsNone(disagreement([base, ("other", entry_lines(urls=(URL_2,)))]))
        self.assertIsNone(disagreement([base]))
        for field, changed in (("quote", dict(quote='"x", received by 10:30:00 EST')),
                               ("source", dict(source="https://elsewhere/1")), ("until", dict(until="forever"))):
            with self.subTest(field=field):
                self.assertEqual(disagreement([base, ("branch-x", entry_lines(**changed))]), (field, "branch-x"))

    def test_extending_adds_spans_lines_and_urls_once_in_the_order_given(self):
        extended = WRITER["extended"]
        base = entry_lines()
        result = extended(base, ["PR #10, task #8", "PR #9, task #7"], [LINE_B, LINE_A, LINE_B], [URL_2, URL_1])
        self.assertEqual(WRITER["spans_of"](result), ["PR #9, task #7", "PR #10, task #8"])
        self.assertEqual(WRITER["exempt_of"](result), [LINE_A, LINE_B])
        self.assertEqual(WRITER["urls_of"](result), [URL_1, URL_2])
        self.assertEqual(extended(result, ["PR #10, task #8"], [LINE_A], [URL_2]), result)
        trailing = extended(entry_lines() + ["", ""], [], [], [URL_2])
        self.assertEqual(trailing[-4:], ["- " + URL_1, "- " + URL_2, "", ""])

    def test_merging_copies_unions_their_exempt_lines_spans_and_comments(self):
        first = entry_lines()
        second = entry_lines(spans="PR #10, task #8", lines=(LINE_B,), urls=(URL_2,))
        merged = WRITER["merged"]([first, second])
        self.assertEqual(WRITER["exempt_of"](merged), [LINE_A, LINE_B])
        self.assertEqual(WRITER["spans_of"](merged), ["PR #9, task #7", "PR #10, task #8"])
        self.assertEqual(WRITER["urls_of"](merged), [URL_1, URL_2])
        self.assertEqual(WRITER["merged"]([first]), first)

    def test_a_new_entry_has_every_field_in_the_pages_order(self):
        fresh = WRITER["fresh_entry"](QUOTE, SOURCE, 9, 7, [LINE_A, LINE_B], URL_1)
        self.assertEqual(fresh[0], "")
        self.assertEqual(WRITER["exemption_wiki_check"].entry_problems(fresh), [])
        self.assertEqual(WRITER["exempt_of"](fresh), [LINE_A, LINE_B])
        self.assertEqual(WRITER["field_text"](fresh, "Until"), UNTIL)
        self.assertEqual(WRITER["spans_of"](fresh), ["PR #9, task #7"])


class RecordExemptionPageTests(unittest.TestCase):
    def test_a_change_stamps_the_page_and_adds_one_history_row(self):
        stamped = WRITER["stamped"](PAGE, 2, 9, 7, 'say "a|b"', "2026-12-09 10:00 EST").split("\n")
        self.assertIn("- Last changed: 2026-12-09 10:00 EST", stamped)
        row = stamped[stamped.index("| 2026-01-01 00:00 EST | first | why | q | accepted |") + 1]
        self.assertEqual(row, "| 2026-12-09 10:00 EST | Recorded DE-2 for PR #9 (task #7). | "
                              "Product-owner exemption of delivery-check lines (#2334). | say \"a\\|b\" | accepted |")
        bare = WRITER["stamped"]("no stamp\n## Change history\n\n## Next", 2, 9, 7, "q", "now")
        self.assertEqual(bare, "no stamp\n## Change history\n\n## Next")
        self.assertEqual(WRITER["stamped"]("plain", 2, 9, 7, "q", "now"), "plain")

    def test_an_entry_is_appended_when_new_and_replaced_in_place_when_known(self):
        written = WRITER["written"]
        appended = written(PAGE, 2, None, ["", "**Quote:** x", ""])
        self.assertTrue(appended.endswith("\n\n## DE-2\n\n**Quote:** x\n"))
        old = WRITER["page_entries"](PAGE)[1]
        replaced = written(PAGE, 1, old, entry_lines(lines=(LINE_A, LINE_B)))
        self.assertEqual(WRITER["exempt_of"](WRITER["page_entries"](replaced)[1]), [LINE_A, LINE_B])
        self.assertIn("## Change history", replaced)

    def test_the_clock_is_written_as_date_and_minute_in_est(self):
        self.assertRegex(WRITER["now_text"](), r"^\d{4}-\d\d-\d\d \d\d:\d\d EST$")
        self.assertEqual(WRITER["github_time"]("2026-12-09T15:30:00Z").isoformat(), "2026-12-09T15:30:00+00:00")


if __name__ == "__main__":
    unittest.main()
