"""Another process of this host keeps writing the journal: no reader or single-attempt writer here is left behind.

The serving broker shares one read among its services. Each pass below has an observer take that shared read, then
the other process write, then a service read, change and write once with no retry of its own. Time stands still, so
only the host's witness can end the share.
"""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import journal
from kit.runtime.authority import Authority
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.machine_capacity import MachineJournal
from kit.runtime.receipts import ObservedHead


class ContentionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        key = self.root / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        (self.root / "trust").write_text("process-journal " + key.with_suffix(".pub").read_text())
        subprocess.run(["git", "init", "--bare", "-q", str(self.root / "r.git")], check=True)
        def process(name):
            # Each process of the host has its own cache and reads the same remote and the same witness.
            return SignedJournal(Journal(self.root / name, str(self.root / "r.git")), "fixture",
                                 Authority(self.root / "trust"), key, ObservedHead(self.root / "head"))
        self.rival, self.serving = process("rival-cache"), process("cache")
        self.rival.append(None, dict(project="fixture", version=1, actions={}, owner=None))
        self.serving.share_reads = 2
        clock = patch.object(journal.time, "monotonic", return_value=100.0)
        clock.start()
        self.addCleanup(clock.stop)

    def other_process_writes(self):
        tip, state = self.rival.read()
        state["rival"] = state.get("rival", 0) + 1
        self.rival.append(tip, state)

    def test_every_single_attempt_write_lands_and_every_read_is_current_beside_a_busy_local_writer(self):
        booked = MachineJournal(self.serving, self.root / "admission", "fixture", "host", lambda: (3, set()))
        services = dict(signed=self.serving, booked=booked)
        for turn in range(1, 4):
            for name, store in services.items():
                with self.subTest(turn=turn, service=name):
                    shared = self.serving.read()
                    self.assertEqual(self.serving.read(), shared)
                    self.other_process_writes()
                    current = self.rival.read()
                    # an observer is never served a head this host has already passed
                    self.assertEqual(self.serving.read(), current)
                    tip, state = store.read()
                    state[name] = state.get(name, 0) + 1
                    store.append(tip, state)
                    self.assertEqual(self.rival.read()[1][name], turn)
        final = self.rival.read()[1]
        self.assertEqual((final["rival"], final["signed"], final["booked"]), (6, 3, 3))

    def test_a_quiet_journal_is_still_read_once_for_all_readers(self):
        with patch.object(self.serving, "_read_verified", wraps=self.serving._read_verified) as observed:
            first = self.serving.read()
            for _ in range(20):
                self.assertEqual(self.serving.read(), first)
            self.assertEqual(observed.call_count, 1)
            # a witness the journal does not belong to ends the share: the journal is observed, and the witness refuses it
            # (a torn witness is no longer refused: receipts.ObservedHead pins it again, audit/handoff)
            (self.root / "head").write_text('{"project": "another/project", "head": null}')
            with self.assertRaises(ValueError):
                self.serving.read()
            self.assertEqual(observed.call_count, 2)


if __name__ == "__main__":
    unittest.main()
