"""Tests for ../lib/times.py (#483), the message-times patterns. Each TestCase class covers one function or
pattern, named in its docstring. Library rows test only the library's own contract (F-ALL-5): hook behavior stays in
run_message_times.py.

Usage: python3 -I -B run_times.py
"""
import importlib.util
import os
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("library", os.path.join(here, "..", "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
times = library.load("times")


class PatternTests(unittest.TestCase):
    """times.PATTERN: an "about", "around" or "~" HH:MM time, in any case."""

    def test_matches_an_approximate_time_only(self):
        for text in ("about 9:30", "ABOUT 12:05", "around 1:00", "~7:15", "~ 7:15", "at about\t09:45 EST",
                     "about9:30"):
            with self.subTest(text=text):
                self.assertIsNotNone(times.PATTERN.search(text))
        for text in ("at 9:30", "about 9:300", "about 930", "about :30", "roundabout 9:30", "about 123:45",
                     "received by 9:30"):
            with self.subTest(text=text):
                self.assertIsNone(times.PATTERN.search(text))


class UnfencedTests(unittest.TestCase):
    """times.unfenced: text without the lines between each fence line and the next one."""

    def test_drops_the_lines_between_fence_pairs(self):
        for text, expected in (("a\n```\nb\n```\nc", "a\n```\n```\nc"),
                               ("```sh\nb\nc\n```\nd\n```\ne\n```", "```sh\n```\nd\n```\n```"),
                               ("plain", "plain")):
            with self.subTest(text=text):
                self.assertEqual(times.unfenced(text), expected)

    def test_an_unterminated_or_indented_fence_exempts_nothing(self):
        for text in ("a\n```\nb", " ```\nb\n ```", "a\r```\rb\r```", "``\nb\n``"):
            with self.subTest(text=text):
                self.assertEqual(times.unfenced(text), text)
        self.assertEqual(times.FENCE, "```")


class TriggerTests(unittest.TestCase):
    """times.trigger: whether text holds a "received by HH:MM" time, in any case."""

    def test_a_received_by_time_is_true(self):
        for text in ("received by 9:30", "Received By  12:05:07 EST", "x received by\t1:00"):
            with self.subTest(text=text):
                self.assertIs(times.trigger(text), True)

    def test_anything_else_is_false(self):
        for text in ("", "received by9:30", "received by 9", "unreceived by 9:30", "received 9:30",
                     "received by :30"):
            with self.subTest(text=text):
                self.assertIs(times.trigger(text), False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
