"""lib/library.py, the hook library's one loader: only the named modules load, each as a fresh unregistered module."""
from pathlib import Path
import runpy
import sys
import unittest

LIBRARY = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/lib/library.py"


class LibraryLoadTests(unittest.TestCase):
    def test_only_named_modules_load_and_each_load_is_a_new_unregistered_module(self):
        library = runpy.run_path(str(LIBRARY))
        load = library["load"]
        for name in ("../hookio", "library", "hookio.py", ""):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "isn't in MODULES"):
                load(name)
        first, second = load("times"), load("times")
        self.assertEqual(first.__name__, "times")
        self.assertIsNot(first, second)
        self.assertNotIn("times", sys.modules)
        self.assertEqual(Path(first.__file__).parent, LIBRARY.parent)
