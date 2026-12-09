import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.stall_watch import policy


class ProjectStallPolicyTests(unittest.TestCase):
    def test_default_interval_and_threshold_are_fifteen_and_thirty_minutes(self):
        self.assertEqual(policy({"project": {}}), (900, 1800))

    def test_project_monitoring_interval_and_inactivity_threshold_are_independent(self):
        options = {"stallCheckMinutes": 2, "stallMinutes": 12}
        self.assertEqual(policy({"project": {"director": {"settings": options}}}), (120, 720))

    def test_an_invalid_interval_cannot_arm_the_watchdog(self):
        for key in ("stallMinutes", "stallCheckMinutes"):
            for invalid in (0, -1, True, 1.5, "5"):
                with self.subTest(key=key, invalid=invalid), self.assertRaises(Refused):
                    policy({"project": {"director": {"settings": {key: invalid}}}})
