import unittest

from kit.runtime import director_channel


class FailurePlaceTests(unittest.TestCase):
    def test_a_failure_is_logged_with_its_message_and_the_place_that_raised_it(self):
        try:
            raise RuntimeError("journal remote unavailable")
        except RuntimeError as error:
            text = director_channel.where(error)
        self.assertIn("'journal remote unavailable'", text)
        self.assertIn("test_failure_place.py", text)

    def test_a_failure_without_a_traceback_still_logs_its_message(self):
        self.assertEqual(director_channel.where(ValueError("x")), "'x' at no traceback")
