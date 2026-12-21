import tempfile
import unittest
from pathlib import Path

from kit.runtime.dispatch import Refused
from kit.runtime.receipts import ObservedHead


class TornCheckpointTests(unittest.TestCase):
    def test_a_torn_checkpoint_is_pinned_again_and_a_rewind_is_still_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "witness"
            watch = ObservedHead(path)
            for torn in ('{"project": "p", "he', "[]", '{"project": 5}', ""):
                path.write_text(torn)
                watch.observe("p", "a" * 40, lambda old, new: True)
                self.assertIn("a" * 40, path.read_text())
            with self.assertRaisesRegex(Refused, "rewound"):
                watch.observe("p", "b" * 40, lambda old, new: False)
            with self.assertRaisesRegex(Refused, "project mismatch"):
                watch.observe("q", "a" * 40, lambda old, new: True)


if __name__ == "__main__":
    unittest.main()
