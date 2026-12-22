"""A read of a journal head this process already verified is not verified again; a changed head is always read and verified.

A selection pass and the serving services read the journal about a thousand times a minute and each read re-fetched the
5 MB state, re-ran ssh-keygen over it and re-checked its provenance although the head had not moved (0.19 s a read).
A commit id names its content, so what was verified for one id stands for it; only a different id is read again.
"""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import journal
from kit.runtime.authority import Authority
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead


class VerifiedReuseTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        key = self.root / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        (self.root / "trust").write_text("process-journal " + key.with_suffix(".pub").read_text())
        subprocess.run(["git", "init", "--bare", "-q", str(self.root / "r.git")], check=True)
        def process(name):
            return SignedJournal(Journal(self.root / name, str(self.root / "r.git")), "fixture",
                                 Authority(self.root / "trust"), key, ObservedHead(self.root / "head"))
        self.rival, self.serving = process("rival-cache"), process("cache")
        self.rival.append(None, dict(project="fixture", version=1, actions={}, owner=None))
        self.verified = []
        real = self.serving.authority.verify
        def counting(event, signature, principal):
            self.verified.append(event["state"].get("n"))
            return real(event, signature, principal)
        patcher = patch.object(self.serving.authority, "verify", counting)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_elsewhere(self, n):
        tip, state = self.rival.read()
        state["n"] = n
        return self.rival.append(tip, state)

    def test_a_second_read_of_an_unchanged_head_verifies_nothing(self):
        first = self.serving.read()
        again = self.serving.read()
        self.assertEqual(first, again)
        self.assertEqual(len(self.verified), 1)

    def test_a_copy_handed_out_is_not_the_copy_kept(self):
        _, state = self.serving.read()
        state["scribbled"] = True
        self.assertNotIn("scribbled", self.serving.read()[1])

    def test_a_head_another_writer_moved_is_read_and_verified(self):
        self.serving.read()
        head = self.write_elsewhere(1)
        self.assertEqual(self.serving.read(), (head, self.rival.read()[1]))
        self.assertEqual(self.serving.read()[1]["n"], 1)
        self.assertEqual(self.verified, [None, 1])

    def test_a_reader_never_sees_a_state_older_than_its_own_write(self):
        tip, state = self.serving.read()
        state["n"] = 7
        head = self.serving.append(tip, state)
        self.assertEqual(self.serving.read(), (head, dict(state)))
        self.assertEqual(self.write_elsewhere(8) and self.serving.read()[1]["n"], 8)

    def test_a_head_that_was_never_trusted_is_not_reused_when_it_comes_back_with_other_content(self):
        # a different commit id is a different head: the memory is keyed on the id, never on "latest seen"
        self.serving.read()
        first = self.write_elsewhere(1)
        second = self.write_elsewhere(2)
        self.assertNotEqual(first, second)
        self.assertEqual(self.serving.read()[1]["n"], 2)


if __name__ == "__main__":
    unittest.main()
