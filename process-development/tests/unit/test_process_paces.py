"""No pass interval of a path the process owns outlasts a minute: the owner's bound for any hand-off."""
import runtime_loaded  # noqa: F401
import unittest

from kit.runtime import requirement_acceptance, requirement_drive, review_threads, wait_faults


class PaceTests(unittest.TestCase):
    def test_the_passes_that_hand_a_turn_to_its_owner_run_at_least_every_minute(self):
        paces = {"review comments are read": review_threads.EVERY, "a Requirement's correction is advanced": requirement_drive.EVERY,
                 "waits are checked": wait_faults.EVERY,
                 "a Requirement whose boxes are ticked is accepted": requirement_acceptance.EVERY}
        for name, seconds in paces.items():
            with self.subTest(name):
                self.assertLessEqual(seconds, 60)


if __name__ == "__main__":
    unittest.main()
