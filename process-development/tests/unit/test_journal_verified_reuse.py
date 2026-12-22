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

    def new_key(self, name):
        key = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        return key

    def trust_only(self, *keys):
        (self.root / "trust").write_text("".join("process-journal " + key.with_suffix(".pub").read_text() for key in keys))

    def test_a_head_signed_by_a_key_the_owner_removed_is_refused_at_the_next_read(self):
        self.serving.read()
        replacement = self.new_key("key2")
        self.trust_only(replacement)
        with self.assertRaises(ValueError):
            self.serving.read()
        fresh = SignedJournal(Journal(self.root / "cache-fresh", str(self.root / "r.git")), "fixture",
                              Authority(self.root / "trust"), None, ObservedHead(self.root / "head2"))
        with self.assertRaises(ValueError):
            fresh.read()

    def test_nothing_is_signed_on_top_of_a_parent_the_owner_stopped_trusting(self):
        tip, state = self.serving.read()
        replacement = self.new_key("key2")
        self.trust_only(replacement)
        self.serving.signing_key = replacement
        state["n"] = 1
        with self.assertRaises(ValueError):
            self.serving.append(tip, state)

    def test_a_trust_file_that_changed_and_came_back_reuses_nothing_wrongly_and_a_added_key_keeps_the_reuse_correct(self):
        self.serving.read()
        extra = self.new_key("key2")
        original = (self.root / "trust").read_text()
        self.trust_only(extra)
        with self.assertRaises(ValueError):
            self.serving.read()
        (self.root / "trust").write_text(original)
        self.assertEqual(self.serving.read()[1]["project"], "fixture")

    def test_a_head_moved_back_to_an_older_one_after_this_host_saw_a_newer_one_is_refused_on_the_reuse_path(self):
        first, _ = self.serving.read()
        second = self.write_elsewhere(2)
        self.assertEqual(self.serving.read()[0], second)
        ref = subprocess.run(["git", "--git-dir", str(self.root / "r.git"), "for-each-ref", "--format=%(refname)"], capture_output=True,
                             text=True, check=True).stdout.split()[0]
        subprocess.run(["git", "--git-dir", str(self.root / "r.git"), "update-ref", ref, first], check=True)
        with self.assertRaises(Exception):
            self.serving.read()

    def test_a_head_that_fails_verification_is_refused_every_time_and_leaves_what_was_remembered_alone(self):
        good, before = self.serving.read()
        evil = Journal(self.root / "evil", str(self.root / "r.git"))
        evil.read()
        evil.append(good, {"event": {"state": {"project": "fixture", "evil": 1}}, "signature": "x"})
        for _ in range(2):
            with self.assertRaises(Exception):
                self.serving.read()
        self.assertEqual([key[0] for key in self.serving._heads], [good])
        self.assertNotIn("evil", next(iter(self.serving._heads.values())).private())

    def test_a_change_to_a_nested_part_of_a_read_state_never_reaches_the_next_read(self):
        self.rival.append(self.rival.read()[0], dict(project="fixture", version=1, actions={}, owner=None, nest={"l": [1]}))
        _, state = self.serving.read()
        state["nest"]["l"].append(2)
        self.assertEqual(self.serving.read()[1]["nest"]["l"], [1])

    def test_with_the_shared_head_record_an_unchanged_head_asks_the_remote_and_verifies_nothing(self):
        asked = []
        self.serving.journal.share_head = 20
        real = self.serving.journal._run
        def watching(*args, **kwargs):
            asked.append(args[0])
            return real(*args, **kwargs)
        with patch.object(self.serving.journal, "_run", watching):
            self.serving.read()
            asked.clear()
            self.serving.read()
            self.serving.read()
        self.assertEqual(([name for name in asked if name == "ls-remote"], len(self.verified)), ([], 1))

    def test_with_the_shared_head_record_a_read_after_this_hosts_own_write_sees_it(self):
        self.serving.journal.share_head = 20
        tip, state = self.serving.read()
        state["n"] = 5
        head = self.serving.append(tip, state)
        self.assertEqual(self.serving.read(), (head, state))

    def test_a_head_a_caller_passes_in_is_used_as_given_and_never_replaced_by_asking_again(self):
        head = self.serving.journal.head()
        self.assertEqual(self.serving.journal.read(head)[0], head)
        for odd in ("", "not-an-oid"):
            with self.subTest(head=odd), self.assertRaises(Exception):
                self.serving.journal.read(odd)


if __name__ == "__main__":
    unittest.main()
