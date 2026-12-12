"""A Governor case is recovered on any machine from the project's signed journal and public keys alone.

Two machines are two checkouts of one bare repository with separate caches and evidence folders. The reading machine
holds only the published allowed-signers file: no private key, service or host-specific path. Whatever it cannot
authenticate is refused and no route is returned."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.authority import Authority,InvalidSignature
from kit.runtime.dispatch import Refused,new_state
from kit.runtime.governor import decide_case,read_case
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.workflow import begin_task


class GovernorProjectStateTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        def key(name):
            path=self.root/name
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(path)],check=True)
            return path
        self.keys={name:key(name) for name in ("journal","executor","forger")}
        signers=self.root/"allowed-signers"
        signers.write_text("".join(f"{principal} {self.keys[name].with_suffix('.pub').read_text()}"
                                   for name,principal in (("journal","process-journal"),("executor","verified-executor"))))
        self.authority=Authority(signers)
        self.remote=self.root/"project.git"
        subprocess.run(["git","init","--bare","-q",str(self.remote)],check=True)
        self.packet=dict(project="r",issue=1,action="dispute",category="implementation",risk="medium",criteria=["AC1"],
                         options=["left","right"],nextActors=["developer"],evidence="verified facts",
                         measurement=hashlib.sha256(b"verified facts").hexdigest())
        self.evaluate=Mock(side_effect=self.ruling)
        self.signing=self.keys["executor"]
        self.first=self.machine("first",signing=True)
        state=new_state("r")
        state.update(epoch=1,owner=dict(machine="first",terminal="t"))
        begin_task(state,1,["AC1"])
        self.first.append(None,state)
        self.evidence=self.root/"first-evidence"
        self.result=decide_case(self.first,"first",1,self.packet,self.authority,self.evidence,self.evaluate)

    def ruling(self,packet):
        ruling=dict(packet,actor="codex-governor",model="gpt-6.2-astra",indeterminate=False,choice="left",
                    criterion="AC1",nextActor="developer",closure="test passes")
        return dict(ruling=ruling,signature=self.authority.sign(ruling,self.signing))

    def machine(self,name,signing=False):
        return SignedJournal(Journal(self.root/(name+"-cache"),str(self.remote)),"r",self.authority,
                             self.keys["journal"] if signing else None)

    def second_machine(self):
        """Another host: its own cache, the recorded evidence copied over, public keys only."""
        evidence=self.root/"second-evidence"
        shutil.copytree(self.evidence,evidence,dirs_exist_ok=True)
        return self.machine("second"),evidence

    def test_a_second_machine_recovers_the_ruling_from_the_journal_and_public_keys_and_a_forged_edited_or_caller_supplied_case_is_refused_without_a_new_inference(self):
        store,evidence=self.second_machine()
        _,state=store.read()
        digest,=state["governorCases"]
        self.assertEqual(read_case(state,digest,evidence,self.authority),dict(issue=1,**self.result))
        self.assertEqual(self.result["route"],"implement")
        self.evaluate.assert_called_once()
        with self.assertRaisesRegex(ValueError,"signing authority required"):
            store.append(store.read()[0],state)
        with self.subTest("forged, edited or caller-supplied cases are refused"):
            store,evidence=self.second_machine()
            tip,state=store.read()
            digest,=state["governorCases"]
            record=json.loads((evidence/digest).read_text())
            def edited_evidence():
                (evidence/digest).write_text(json.dumps(dict(record,ruling=dict(record["ruling"],choice="right"))))
            def forged_signature():
                forged=dict(record["ruling"],choice="right")
                raw=json.dumps(dict(ruling=forged,signature=self.authority.sign(forged,self.keys["forger"]))).encode()
                (evidence/digest).write_bytes(raw)
                state["actions"][state["governorCases"][digest]]["evidence"]=hashlib.sha256(raw).hexdigest()
            def caller_supplied_case():
                state["governorCases"]={"f"*64:state["governorCases"][digest]}
                shutil.copy2(evidence/digest,evidence/("f"*64))
            cases=[("edited evidence",edited_evidence,digest,Refused,"differs from the project journal"),
                   ("forged signature behind a rewritten digest",forged_signature,digest,InvalidSignature,""),
                   ("caller-supplied case identity",caller_supplied_case,"f"*64,Refused,"belongs to another case")]
            for name,tamper,case,error,message in cases:
                with self.subTest(name):
                    tamper()
                    with self.assertRaisesRegex(error,message):
                        read_case(state,case,evidence,self.authority)
                    state=store.read()[1]
                    shutil.copy2(self.evidence/digest,evidence/digest)
            with self.assertRaisesRegex(Refused,"unknown project Governor case"):
                read_case(state,"e"*64,evidence,self.authority)
            self.evaluate.assert_called_once()


    def test_a_ruling_signed_by_another_key_is_never_dispatched_and_a_foreign_journal_entry_is_unreadable_anywhere(self):
        self.signing=self.keys["forger"]
        other=dict(self.packet,evidence="other facts",measurement=hashlib.sha256(b"other facts").hexdigest())
        outcome=decide_case(self.first,"first",1,other,self.authority,self.evidence,self.evaluate)
        self.assertEqual(self.evaluate.call_count,2)
        self.assertEqual(outcome["route"],"owner")
        self.assertNotIn("choice",outcome)
        store,_=self.second_machine()
        tip,state=store.read()
        event=dict(version=1,purpose="project-state",project="r",state=dict(state,epoch=9),parent=tip)
        store.journal.append(tip,dict(event=event,signature=self.authority.sign(event,self.keys["forger"])))
        for reader in (store,self.machine("third")):
            with self.assertRaises(ValueError):
                reader.read()
