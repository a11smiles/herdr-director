"""Every "rule N" the shipped docs cite resolves to a numbered rule in the file it names (or in the citing file, inside a Sources section)."""
from pathlib import Path
import re
import unittest

KIT = Path(__file__).resolve().parents[2] / "kit"
if not KIT.is_dir():
    KIT = Path(__file__).resolve().parents[3] / ".process"

SKIP = "templates/test-support/"
NUMBERS = r"\d+(?:\s*(?:,|and|to|or)\s*\d+)*"
# "[file.md](path) rule 2", "file.md (`.process/x.md`), rules 3 and 4", "status rule 1" and "rule 2 of [file.md](path)".
AFTER_FILE = re.compile(r"(?P<file>[\w-]+\.md)(?:\]\([^)]*\))?(?:\s*\(`[^`]*`\))?,?\s+(?:status\s+)?[Rr]ules?\s+(?P<n>%s)" % NUMBERS)
BEFORE_FILE = re.compile(r"[Rr]ules?\s+(?P<n>%s)\s+of\s+(?:the\s+)?\[(?P<file>[\w-]+\.md)\]" % NUMBERS)
OWN = re.compile(r"\b[Rr]ules?\s+(?P<n>%s)" % NUMBERS)


def shipped_docs():
    return {p.relative_to(KIT).as_posix(): p for p in sorted(KIT.rglob("*.md"))
            if SKIP not in p.relative_to(KIT).as_posix() + "/" and "__pycache__" not in p.parts}


def rule_numbers(text):
    """The numbers of the file's numbered rules: the numbered list under its Rules heading, else every numbered item."""
    section = re.search(r"^## Rules[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    body = section.group(1) if section else text
    return {int(n) for n in re.findall(r"^ {0,3}(\d+)\. ", body, re.M)}


def numbers(text):
    return [int(n) for n in re.findall(r"\d+", text)]


def own_references_in_sources(text):
    sources = re.search(r"^## Sources\n(.*)\Z", text, re.M | re.S)
    if not sources:
        return []
    # A bare citation here is the citing file's own rule; a named file, or "that file's"/"that workflow's", is another's.
    found = []
    for line in sources.group(1).splitlines():
        stripped = AFTER_FILE.sub("", BEFORE_FILE.sub("", line))
        if re.search(r"\b(?:that|this)\s+(?:file|workflow|definition)['’]s\s+rule|\.md", stripped):
            continue
        found += [n for m in OWN.finditer(stripped) for n in numbers(m.group("n"))]
    return found


class RuleReferenceTests(unittest.TestCase):
    def test_named_file_references_resolve(self):
        docs = shipped_docs()
        by_name = {}
        for relative in docs:
            by_name.setdefault(Path(relative).name, []).append(relative)
        numbered = {relative: rule_numbers(path.read_text(encoding="utf-8")) for relative, path in docs.items()}
        unresolved, checked = [], 0
        for relative, path in docs.items():
            text = path.read_text(encoding="utf-8")
            for pattern in (AFTER_FILE, BEFORE_FILE):
                for match in pattern.finditer(text):
                    targets = by_name.get(match.group("file"))
                    if not targets:
                        continue
                    checked += 1
                    for number in numbers(match.group("n")):
                        if not any(number in numbered[t] for t in targets):
                            unresolved.append("%s cites %s rule %d" % (relative, match.group("file"), number))
        self.assertGreater(checked, 20)
        self.assertEqual(unresolved, [])

    def test_sources_references_resolve_in_the_citing_file(self):
        unresolved, checked = [], 0
        for relative, path in shipped_docs().items():
            text = path.read_text(encoding="utf-8")
            have = rule_numbers(text)
            for number in own_references_in_sources(text):
                checked += 1
                if number not in have:
                    unresolved.append("%s Sources cites its own rule %d" % (relative, number))
        self.assertGreater(checked, 20)
        self.assertEqual(unresolved, [])


if __name__ == "__main__":
    unittest.main()
