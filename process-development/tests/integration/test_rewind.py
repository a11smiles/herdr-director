"""A valid signature cannot establish ref freshness on a previously unregistered machine."""
from pathlib import Path
import tempfile
import subprocess
import unittest
from kit.runtime.authority import Authority
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.dispatch import Refused


class RewindTests(unittest.TestCase):
    def test_remembered_checkpoint_detects_replay_and_fresh_machine_needs_trust_anchor(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);key=root/"key"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(key)],check=True)
            allowed=root/"allowed";allowed.write_text("process-journal "+key.with_suffix(".pub").read_text())
            remote=root/"remote.git";subprocess.run(["git","init","-q","--bare",str(remote)],check=True)
            shared=Journal(root/"one",str(remote))
            warm=SignedJournal(shared,"fixture",Authority(allowed),key,ObservedHead(root/"witness"))
            first=warm.append(None,{"project":"fixture","turns":1})
            last=warm.append(first,{"project":"fixture","turns":5})
            self.assertEqual(warm.read()[0],last)
            # Simulate stale storage on our disposable fixture only.
            subprocess.run(["git","-C",str(remote),"update-ref","refs/heads/process-state",first,last],check=True)
            with self.assertRaises(Refused):warm.read()
            cold=SignedJournal(Journal(root/"two",str(remote)),"fixture",Authority(allowed))
            self.assertEqual(cold.read()[1]["turns"],1)
            managed=SignedJournal(cold.journal,"fixture",Authority(allowed),key,ObservedHead(root/"new-host"))
            with self.assertRaises(Refused):managed.read()
