"""What a process keeps after its own write is exactly what every other process parses from the pushed commit, and nothing is
kept under a trust file that changed while the head was being verified.

A writer remembers its own commit so that its next read costs nothing. That memory is the canonical parse of the bytes that were
pushed: never the caller's own object (key order, tuples and shared sub-objects differ from what a reader parses), never a second
serialisation of a state the caller may have changed since, and never a head labelled with a trust digest it was not verified under."""
from pathlib import Path
import json
import subprocess
import tempfile
import unittest

from kit.runtime.authority import Authority
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead


class SeedIntegrityTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.key = self.root / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        self.trust = self.root / "trust"
        self.trust.write_text("process-journal " + self.key.with_suffix(".pub").read_text())
        self.remote = self.root / "r.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True)
        self.writer = self.process("writer")
        self.writer.share_reads = 2
        self.writer.append(None, dict(project="fixture", version=1, owner=None))

    def process(self, name):
        return SignedJournal(Journal(self.root / (name + "-cache"), str(self.remote)), "fixture",
                             Authority(self.trust), self.key, ObservedHead(self.root / "head"))

    def awkward(self, state):
        shared = {"m": [1]}
        state.update({"zz": 1, "aa": 2, "tt": (1, 2), "p1": shared, "p0": shared})

    def assert_what_every_process_reads(self, served):
        fresh = self.process("fresh").read()[1]
        self.assertEqual(json.dumps(served), json.dumps(fresh))
        self.assertIsNot(served["p1"], served["p0"])
        self.assertIsInstance(served["tt"], list)

    def test_a_seed_that_was_evicted_before_it_was_remembered_leaves_the_caller_object_out_of_what_is_served(self):
        tip, state = self.writer.read()
        self.awkward(state)
        keep = self.writer._keep
        def keep_then_lose(head, trusted, held):
            keep(head, trusted, held)
            self.writer._heads.clear()
        self.writer._keep = keep_then_lose
        self.writer.append(tip, state)
        self.writer._keep = keep
        self.assert_what_every_process_reads(self.writer.read()[1])

    def test_a_trust_file_that_changed_during_the_write_leaves_the_caller_object_out_of_what_is_served(self):
        tip, state = self.writer.read()
        self.awkward(state)
        push = self.writer.journal.append
        def push_then_trust_more(parent, envelope):
            head = push(parent, envelope)
            self.trust.write_text(self.trust.read_text() + "\n# another note\n")
            return head
        self.writer.journal.append = push_then_trust_more
        self.writer.append(tip, state)
        self.assert_what_every_process_reads(self.writer.read()[1])

    def test_what_is_kept_after_a_write_is_the_pushed_bytes_even_when_the_caller_changes_its_object_meanwhile(self):
        tip, state = self.writer.read()
        state["n"] = 1
        observe = self.writer._observe
        def observe_while_caller_edits(head, **kwargs):
            if kwargs:  # the observation that follows the push
                state["n"] = 999
            return observe(head, **kwargs)
        self.writer._observe = observe_while_caller_edits
        head = self.writer.append(tip, state)
        self.writer._observe = observe
        self.assertEqual(self.writer.read(), (head, self.process("fresh").read()[1]))
        self.assertEqual(self.writer.read()[1]["n"], 1)

    def change_trust_and_back_while_verifying(self, owner):
        real = owner.authority.verify
        original = self.trust.read_text()
        def verify(event, signature, principal):
            self.trust.write_text(original + "# a stranger\n")
            self.trust.write_text(original)
            return real(event, signature, principal)
        owner.authority.verify = verify
        self.addCleanup(setattr, owner.authority, "verify", real)

    def test_a_head_verified_while_the_trust_file_changed_and_came_back_is_verified_again_at_the_next_read(self):
        other = self.process("other")
        tip, state = other.read()
        state["n"] = 5
        other.append(tip, state)
        reader = self.process("reader")
        self.change_trust_and_back_while_verifying(reader)
        reader.read()
        self.assertEqual(reader._heads or {}, {})

    def test_a_head_signed_while_the_trust_file_changed_and_came_back_is_verified_again_at_the_next_read(self):
        tip, state = self.writer.read()
        state["n"] = 6
        self.change_trust_and_back_while_verifying(self.writer)
        head = self.writer.append(tip, state)
        self.assertNotIn(head, [kept[0] for kept in self.writer._heads or {}])
