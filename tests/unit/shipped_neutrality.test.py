"""What the repository ships to every project (the Director helpers, the mod, the install scripts) names no one project or user."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = ("director", "mods", "scripts", "layouts", "themes", "README.md")
# Names of the projects this software was written beside, and a person's home folder.
FORBIDDEN = re.compile(r"(?<![A-Za-z])(multipli|discipledchurch|heavy-lane)(?![a-z])|/Users/(?!x/|<|someone/|you/)[A-Za-z0-9_.-]+", re.I)
# An originating project's issue numbers and review-round shorthand; only generic example numbers may follow a "#".
ORIGIN = re.compile(r"#(?!0?(?:123|456|789)\b)\d{3,5}\b|\b(?:TD-\d+|P\d-\d+|ruling Q\d+|Copilot r\d+|QA r\d+)\b")
# Shipped files that still name one, each with its reason; anything else fails the scan.
ALLOWED = {}


class ShippedNeutralityTests(unittest.TestCase):
    def test_no_shipped_file_names_a_project_or_a_users_home(self):
        found = []
        for name in SHIPPED:
            for path in sorted([ROOT / name] if (ROOT / name).is_file() else (ROOT / name).rglob("*")):
                relative = path.relative_to(ROOT).as_posix()
                # director/.process is the signed copy of .process, scanned by the shared-runtime test.
                if (not path.is_file() or "__pycache__" in path.parts or relative.startswith("director/.process/")
                        or relative in ALLOWED):
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                found += ["%s:%d" % (relative, number) for number, line in enumerate(text.splitlines(), 1)
                          if FORBIDDEN.search(line) or ORIGIN.search(line)]
        self.assertEqual(found, [])
        self.assertTrue(ORIGIN.search("tracked in #2838") and not ORIGIN.search("such as #123"))


if __name__ == "__main__":
    unittest.main()
