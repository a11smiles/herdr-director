import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from kit.runtime.artifacts import Refused, read_attribution


class AttributionReceiptTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.area = Path(directory.name)
        (self.area / "outbox").mkdir()

    def receipt(self, data):
        digest = hashlib.sha256(data).hexdigest()
        (self.area / "outbox" / (digest + ".notes")).write_bytes(data)
        return digest

    def test_a_signed_object_of_commit_notes_is_returned_and_any_other_digest_is_refused(self):
        notes = {"a" * 40: "{}"}
        self.assertEqual(read_attribution(self.area, self.receipt(json.dumps(notes).encode())), notes)
        for digest in (None, 7, "short", "A" * 64, "g" * 64):
            with self.subTest(digest=digest), self.assertRaisesRegex(Refused, "requires a signed digest"):
                read_attribution(self.area, digest)
        with self.assertRaisesRegex(Refused, "must identify its commits"):
            read_attribution(self.area, self.receipt(b"[1]"))

    def test_attribution_must_be_a_bounded_regular_file_matching_its_signed_digest(self):
        digest = self.receipt(b"{}")
        (self.area / "outbox" / (digest + ".notes")).write_bytes(b'{"changed":"1"}')
        with self.assertRaisesRegex(Refused, "differs from its signed receipt"):
            read_attribution(self.area, digest)
        oversized = b" " * 131073
        with self.assertRaisesRegex(Refused, "differs from its signed receipt"):
            read_attribution(self.area, self.receipt(oversized))
        other = "b" * 64
        os.mkfifo(self.area / "outbox" / (other + ".notes"))
        with self.assertRaisesRegex(Refused, "must be a regular file"):
            read_attribution(self.area, other)
        link = "c" * 64
        (self.area / "outbox" / (link + ".notes")).symlink_to(self.area / "outbox" / (digest + ".notes"))
        with self.assertRaises(OSError):
            read_attribution(self.area, link)


if __name__ == "__main__":
    unittest.main()
