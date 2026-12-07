"""Tests for the `cases*.json#N` references in README.md (#2432). `run.py` numbers each row of a `cases*.json` file from
1 (`enumerate(cases, 1)`), so `cases.json#N` is `rows[N - 1]`. Every reference in the README must name an existing row
and the command it shows must be that row's command. The command is every code span of the reference's region (the
text after it up to the next reference, else the next cell of its table row, else, for the last cell, the previous
cell), each split on `…` into pieces; the pieces must fit exactly one distinct command of the file, in order, and
that command must be the row's. TestCase classes: `TheReadme` reads the real README.md and case files in this folder;
`Regions` and `Resolving` pin the two functions on synthetic lines and rows, so a mutant of either fails here, not
only in the README. Nothing is executed, written or sent over the network.

Usage: python3 -I -B run_readme_cases.py
"""
import json
import os
import re
import sys
import unittest

sys.dont_write_bytecode = True
here = os.path.dirname(os.path.abspath(__file__))

REF = re.compile(r"(?<![\w-])(cases[\w-]*\.json)#(\d+)")
NAME = re.compile(r"cases[\w-]*\.json(#\d+)?")
SPAN = re.compile(r"(?<!`)(`+)(.+?)(?<!`)\1(?!`)")
LOADED = {}


def rows_of(name):
    """The rows of a cases file in this folder, as `run.py`'s `load()` reads them; None when it isn't a file."""
    if name not in LOADED:
        path = os.path.join(here, name)
        if os.path.isfile(path):
            with open(path) as f:
                LOADED[name] = json.load(f)
        else:
            LOADED[name] = None
    return LOADED[name]


def cells_of(line):
    """The stripped cells of a table row, or the whole line as one cell when it isn't a row. `\\|` doesn't split."""
    if line.lstrip().startswith("|"):
        return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
    return [line]


def spans_from(cell, start, end):
    """Code spans of a cell that begin in [start, end), minus file names and references, `\\|` read as `|`."""
    return [m.group(2).strip().replace("\\|", "|") for m in SPAN.finditer(cell)
            if start <= m.start() < end and not NAME.fullmatch(m.group(2).strip())]


def regions(line):
    """(file, N, spans) for each reference of a line: the spans after it up to the next reference; if none, the next
    cell's spans; if none and it is the row's last cell, the previous cell's spans after its own last reference."""
    cells = cells_of(line)
    found = []
    for i, cell in enumerate(cells):
        refs = list(REF.finditer(cell))
        for k, ref in enumerate(refs):
            end = refs[k + 1].start() if k + 1 < len(refs) else len(cell)
            spans = spans_from(cell, ref.end(), end)
            if not spans and i + 1 < len(cells):
                spans = spans_from(cells[i + 1], 0, len(cells[i + 1]))
            elif not spans and i > 0:
                before = list(REF.finditer(cells[i - 1]))
                spans = spans_from(cells[i - 1], before[-1].end() if before else 0, len(cells[i - 1]))
            found.append((ref.group(1), int(ref.group(2)), spans))
    return found


def pieces_of(spans):
    """Each span split on `…` into stripped, non-empty pieces, all spans in reading order."""
    return [p.strip() for span in spans for p in span.split("…") if p.strip()]


def commands_holding(spans, rows):
    """The distinct commands the spans name: the one command a lone span without `…` equals exactly, else the commands
    of the rows that hold every piece of the spans, in order."""
    if len(spans) == 1 and "…" not in spans[0]:
        return {row[1] for row in rows if row[1] == spans[0]}
    pieces = pieces_of(spans)
    found = set()
    for row in rows:
        command, pos = row[1], 0
        if not isinstance(command, str):
            continue
        for piece in pieces:
            at = command.find(piece, pos)
            if at < 0:
                break
            pos = at + len(piece)
        else:
            found.add(command)
    return found


def problem(name, n, spans):
    """Why `name#n` doesn't name the command its spans show, or None when it does."""
    rows = rows_of(name)
    if rows is None:
        return "%s is not a file here" % name
    if not 1 <= n <= len(rows):
        return "%s#%d: the file has rows 1 to %d" % (name, n, len(rows))
    pieces = pieces_of(spans)
    if not any(ch.isalnum() for piece in pieces for ch in piece):
        return "%s#%d names no command: its spans are %r" % (name, n, spans)
    found = commands_holding(spans, rows)
    if len(found) != 1:
        return "%s#%d: %r fits %d commands, not one" % (name, n, pieces, len(found))
    actual = rows[n - 1][1]
    if actual not in found:
        return "%s#%d is %r; the README names %r" % (name, n, actual, next(iter(found)))
    return None


def readme_references():
    """[(line number, line, file, N, spans)] for every reference in README.md."""
    with open(os.path.join(here, "README.md")) as f:
        lines = f.read().splitlines()
    return [(no, line, name, n, spans) for no, line in enumerate(lines, 1) for name, n, spans in regions(line)]


class TheReadme(unittest.TestCase):
    """Every `cases*.json#N` reference in README.md, checked against the row `run.py` numbers N."""

    def test_the_readme_cites_rows(self):
        self.assertTrue(readme_references())

    def test_every_reference_numbers_an_existing_row(self):
        for no, line, name, n, spans in readme_references():
            with self.subTest(line=no, ref="%s#%d" % (name, n)):
                rows = rows_of(name)
                self.assertIsNotNone(rows, "%s is not a file here (line %d)" % (name, no))
                self.assertTrue(1 <= n <= len(rows), "%s#%d: the file has rows 1 to %d (line %d)"
                                % (name, n, len(rows), no))

    def test_every_reference_names_its_rows_command(self):
        for no, line, name, n, spans in readme_references():
            with self.subTest(line=no, ref="%s#%d" % (name, n)):
                why = problem(name, n, spans)
                self.assertIsNone(why, "line %d: %s\n%s" % (no, why, line))


class Regions(unittest.TestCase):
    """`regions` on synthetic README lines: where each reference's command spans are."""

    def test_a_case_row_reads_the_command_cell_and_not_the_reason_cell(self):
        self.assertEqual(regions("| `cases.json#3` | `echo \\| cat` | The `sed -i` is text |"),
                         [("cases.json", 3, ["echo | cat"])])

    def test_a_kept_cell_reads_the_removed_cell_after_its_file_name(self):
        self.assertEqual(regions("| `cases-r.json` row 3 at b86301e `ls -la` | `cases.json#9` |"),
                         [("cases.json", 9, ["ls -la"])])

    def test_prose_with_two_references_gives_each_its_own_parenthesized_command(self):
        line = "repeat `cases.json#1` (`ls a`), `cases-r.json#2` (`ls b`) and `x`."
        self.assertEqual(regions(line), [("cases.json", 1, ["ls a"]), ("cases-r.json", 2, ["ls b", "x"])])


class Resolving(unittest.TestCase):
    """`problem` on synthetic rows, with the case files stood in for by `LOADED`."""

    def setUp(self):
        LOADED["syn.json"] = [
            ["BLOCK", "sed -i 's/a/b/' f.txt", "n"],
            ["BLOCK", "sed -i 's/c/d/' g.txt", "n"],
            ["pass", "echo hi", "n"],
            ["pass", ": ; echo \"never sed -i\"", "n"],
            ["pass", "a:b ; echo \"never sed -i\"", "n"],
            ["BLOCK", "sed \\\n-i 's/a/b/' f.txt", "n"],
            ["BLOCK", "sed -i 's/a/b/' f.txt", "dup"],
            [None, None, "empty input"],
            ["BLOCK", "cd x && sed -i 's/a/b/' f.txt", "holds row 1's command"],
        ]
        self.addCleanup(LOADED.pop, "syn.json")

    def test_the_row_with_the_command_passes(self):
        self.assertIsNone(problem("syn.json", 3, ["echo hi"]))

    def test_a_full_command_that_another_command_holds_names_itself_and_its_exact_duplicate_row(self):
        self.assertIsNone(problem("syn.json", 1, ["sed -i 's/a/b/' f.txt"]))
        self.assertIsNone(problem("syn.json", 7, ["sed -i 's/a/b/' f.txt"]))
        self.assertIn("fits 2 commands", problem("syn.json", 1, ["sed -i 's/a/b/' f.txt …"]))
        self.assertIn("the README names", problem("syn.json", 9, ["sed -i 's/a/b/' f.txt"]))

    def test_a_lone_span_without_an_ellipsis_that_no_row_equals_fails_even_when_a_longer_command_holds_it(self):
        self.assertIn("fits 0 commands", problem("syn.json", 3, ["echo h"]))

    def test_a_reference_moved_to_another_row_fails_even_when_the_pieces_fit_it(self):
        self.assertIn("the README names", problem("syn.json", 2, ["sed \\", "-i 's/a/b/' f.txt"]))
        self.assertIn("fits 0", problem("syn.json", 2, ["sed -i 's/q/"]))

    def test_an_abbreviation_that_fits_two_commands_is_ambiguous(self):
        self.assertIn("fits 3 commands", problem("syn.json", 1, ["sed -i 's/ …"]))

    def test_a_registry_row_whose_lone_colon_fits_two_commands_is_ambiguous(self):
        self.assertIn("fits 2 commands", problem("syn.json", 4, [":", "echo \"never sed -i\""]))
        self.assertIsNone(problem("syn.json", 4, [": ;", "echo \"never sed -i\""]))

    def test_an_empty_or_ellipsis_only_command_names_nothing(self):
        for spans in ([], [""], ["…"], ["…", " … "]):
            self.assertIn("names no command", problem("syn.json", 3, spans))

    def test_a_command_in_two_spans_pins_the_second_span_too(self):
        self.assertIsNone(problem("syn.json", 6, ["sed \\", "-i 's/a/b/' f.txt"]))
        self.assertIn("fits 0", problem("syn.json", 6, ["sed \\", "-i 's/z/b/' f.txt"]))

    def test_a_missing_file_and_a_row_past_the_end_fail(self):
        self.assertIn("is not a file", problem("cases-nonexistent.json", 1, ["ls"]))
        self.assertIn("rows 1 to 9", problem("syn.json", 10, ["echo hi"]))
        self.assertIn("rows 1 to 9", problem("syn.json", 0, ["echo hi"]))


if __name__ == "__main__":
    unittest.main()
