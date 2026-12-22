"""A serving broker's readers share one verified journal read; writers and journal holders always read afresh."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime import journal
from kit.runtime.journal import Conflict, Held, SignedJournal


def store(share):
    signed = SignedJournal(Mock(), "r", Mock())
    signed.share_reads = share
    signed.heads = [("h1", dict(project="r", n=1)), ("h2", dict(project="r", n=2)), ("h3", dict(project="r", n=3))]
    signed._read_verified = Mock(side_effect=lambda: signed.heads.pop(0))
    return signed


class SharedReadTests(unittest.TestCase):
    def test_reads_inside_the_window_share_one_observation_and_each_get_their_own_copy(self):
        now = [100.0]
        with patch.object(journal.time, "monotonic", lambda: now[0]):
            signed = store(2)
            head, first = signed.read()
            first["n"] = "changed by the caller"
            self.assertEqual(signed.read(), ("h1", dict(project="r", n=1)))
            self.assertEqual(signed._read_verified.call_count, 1)
            now[0] += 2
            self.assertEqual(signed.read()[0], "h2")
            # a caller holding the journal to measure and write reads afresh
            journal._HOLD.held = True
            try:
                self.assertEqual(signed.read()[0], "h3")
            finally:
                journal._HOLD.held = False
            # a reader missing a record another process just wrote observes the journal now
            self.assertEqual(store(2).read_fresh()[0], "h1")
            again = store(2)
            again.read()
            self.assertEqual((again.read_fresh()[0], again.read()[0]), ("h2", "h2"))
            # without sharing every read observes the journal
            plain = store(0)
            self.assertEqual([plain.read()[0], plain.read()[0]], ["h1", "h2"])
            self.assertIsNone(plain._shared)
            empty = store(2)
            empty.heads = [(None, None)]
            self.assertEqual([empty.read(), empty.read()], [(None, None), (None, None)])

    def test_a_write_replaces_the_shared_read_and_a_refused_write_drops_it(self):
        signed = store(2)
        signed.read()
        signed._append_verified = Mock(return_value=("h9", Held(dict(project="r", n=9))))
        self.assertEqual(signed.append("h1", dict(project="r", n=9)), "h9")
        self.assertEqual(signed.read(), ("h9", dict(project="r", n=9)))
        self.assertEqual(signed._read_verified.call_count, 1)
        signed._append_verified = Mock(side_effect=Conflict("journal parent changed"))
        with self.assertRaises(Conflict):
            signed.append("h9", dict(project="r", n=10))
        self.assertEqual(signed.read()[0], "h2")


if __name__ == "__main__":
    unittest.main()
