"""A scheduled write that loses its turn to the broker waits with jittered backoff; it does not fail in milliseconds."""
import unittest

from kit.runtime.journal import WAIT_TRIES, waited


class WaitedTests(unittest.TestCase):
    def test_pauses_grow_from_fifty_milliseconds_to_a_second_and_the_whole_wait_is_bounded(self):
        pauses = []
        turns = list(waited(sleep=pauses.append, rand=lambda: 0.0))
        self.assertEqual((len(turns), len(pauses), turns[0]), (WAIT_TRIES, WAIT_TRIES-1, 0))
        self.assertEqual(pauses[:4], [0.05, 0.1, 0.2, 0.4])
        self.assertEqual((max(pauses), pauses[-1]), (1.0, 1.0))
        self.assertTrue(20 <= sum(pauses) <= 30)

    def test_jitter_stretches_a_pause_by_at_most_half_and_the_first_turn_never_waits(self):
        pauses = []
        list(waited(3, sleep=pauses.append, rand=lambda: 1.0))
        self.assertEqual(len(pauses), 2)
        self.assertAlmostEqual(pauses[0], 0.075)
        self.assertAlmostEqual(pauses[1], 0.15)
