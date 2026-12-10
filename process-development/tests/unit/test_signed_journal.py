from pathlib import Path
import subprocess
import tempfile
import unittest
from kit.runtime.journal import Conflict,Journal,SignedJournal
from kit.runtime.authority import Authority


class SignedJournalTests(unittest.TestCase):
    def test_even_a_valid_signature_cannot_authorize_an_unknown_state_version_or_event_field(self):
        for version in (2,True):
            with self.assertRaisesRegex(ValueError,"unsupported state version"):
                self.store.append(None,dict(project="fixture",version=version))
        self.assertIsNone(self.raw.head())
        event=dict(version=1,purpose="project-state",project="fixture",state=dict(project="fixture"),parent=None,
                   unrecognized=True)
        self.raw.append(None,dict(event=event,signature=self.store.authority.sign(event,self.key)))
        with self.assertRaisesRegex(ValueError,"invalid journal event"):
            self.store.read()
    def setUp(self):
        d=tempfile.TemporaryDirectory();self.addCleanup(d.cleanup);self.root=Path(d.name)
        self.key=self.root/"key"
        subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(self.key)],check=True)
        trusted=self.root/"trust";trusted.write_text("process-journal "+self.key.with_suffix(".pub").read_text())
        remote=self.root/"r.git";subprocess.run(["git","init","--bare","-q",str(remote)],check=True)
        self.raw=Journal(self.root/"cache",str(remote))
        self.store=SignedJournal(self.raw,"fixture",Authority(trusted),self.key)
    def test_valid_history_and_forged_snapshot(self):
        first=self.store.append(None,{"project":"fixture","n":1})
        last=self.store.append(first,{"project":"fixture","n":2})
        self.assertEqual(self.store.read(),(last,{"project":"fixture","n":2}))
        _,envelope=self.raw.read()
        envelope["event"]["state"]["n"]=0
        self.raw.append(last,envelope)
        with self.assertRaises(ValueError):self.store.read()
    def test_replayed_signature_at_new_parent_is_refused(self):
        h=self.store.append(None,{"project":"fixture"})
        _,envelope=self.raw.read()
        self.raw.append(h,envelope)
        with self.assertRaises(ValueError):self.store.read()
    def test_unsigned_parent_never_gets_signed_by_upgrade(self):
        h=self.raw.append(None,{"project":"fixture"})
        with self.assertRaises(ValueError):self.store.append(h,{"project":"fixture"})

    def test_signing_needs_authority_for_this_project_and_the_current_parent(self):
        keyless=SignedJournal(self.raw,"fixture",self.store.authority)
        with self.assertRaisesRegex(ValueError,"signing authority required"):keyless.append(None,{"project":"fixture"})
        with self.assertRaisesRegex(ValueError,"signing authority required"):self.store.append(None,{"project":"other"})
        head=self.store.append(None,{"project":"fixture"})
        with self.assertRaisesRegex(Conflict,"parent changed"):self.store.append(None,{"project":"fixture","n":2})
        self.assertEqual(self.store.read(),(head,{"project":"fixture"}))
