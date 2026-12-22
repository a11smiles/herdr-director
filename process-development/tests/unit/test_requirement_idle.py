"""A correction step that sends nothing says why, once."""
import io
import unittest

from kit.runtime import requirement_correction as rc


class IdleTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(rc.SAID.clear)

    def test_the_same_reason_is_said_once_and_a_new_review_says_it_again(self):
        out = io.StringIO()
        for receipt in ("a", "a", "b"):
            self.assertIsNone(rc.idle(131, "no gap", receipt, out))
        self.assertEqual(out.getvalue().count("Requirement #131 correction: nothing sent"), 2)
