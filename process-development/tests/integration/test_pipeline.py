"""Exercise the delivery handoff from recorded provenance to a fresh promotion checkout."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.config import project_binding
from kit.runtime.authority import Authority, canonical
from kit.runtime.director import claim
from kit.runtime.dispatch import new_state, record_launch
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.plans import save_bytes
from kit.runtime.promotion_record import promote_verified
from kit.runtime.pull_review import ReviewEvidenceChanged
from kit.runtime.train_provenance import admit_provenance, provenance_cause
from kit.runtime.worker_receipts import action_area, issue_grant, receive


def settle_measured_provenance(project,storage,slot,publication,packet):
    """Sign the fixture review only when the independent checker located every claim."""
    counts=packet["report"]["counts"]
    if (not counts["VERIFIED"] or counts["FAILED"] or counts["UNVERIFIABLE"] or packet["report"]["exit"]
            or packet["report"]["manual"] or packet["candidates"]):
        raise ValueError("fixture train provenance requires independent investigation")
    root=storage.parent
    key=root/"journal-key"
    subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
    signers=root/"signers"
    signers.write_text("process-journal "+key.with_suffix(".pub").read_text())
    remote=root/"journal.git"
    subprocess.run(["git","init","--bare","-q",remote],check=True)
    cfg=dict(project=project,machine="fixture",checkoutRoot=str(root/"workers"),witness=str(root/"head"),
             workerImage="fixture")
    store=SignedJournal(Journal(root/"journal-cache",str(remote)),project,Authority(signers),key)
    state=new_state(project)
    epoch=claim(state,"fixture","t1")
    evidence=save_bytes(storage,canonical(packet))
    prepared=dict(publication=publication,provenance=evidence,next="assess-train-provenance")
    state["jobs"]={slot:dict(state="reserved",job="train-promotion",preparation=prepared)}
    action=admit_provenance(state,packet["pr"],"promotion-provenance",provenance_cause(packet),epoch,
                            slot=slot,evidence=evidence,packet=packet)
    record_launch(state,action["id"],epoch,"t2")
    store.append(None,state)
    area=action_area(cfg,action["id"])
    area.mkdir(parents=True)
    issue_grant(cfg,action,["docker","run","fixture"])
    identity={key:action[key] for key in ("pr","head","body","evidence")}
    report=root/"review.json"
    report.write_bytes(canonical(dict(identity,manual=[],findings=[],candidates=[])))
    grant=area/"grant"
    env=dict(os.environ,PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
    for command in (["ack"],["settle","approved",report]):
        subprocess.run([grant/"process-worker",*command],env=env,capture_output=True,check=True)
    settled=receive(cfg,store,action["id"])
    if settled["status"]!="settled" or settled["disposition"]!="approved":
        raise ValueError("fixture's signed train assessment did not settle")
    return dict(prepared,provenanceReview=settled["id"],assessment=settled["assessment"]),settled


class DeliveryPipelineTests(unittest.TestCase):
    def test_late_base_or_body_change_prevents_the_verified_train_from_merging(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root/"remote.git"
            checkout = root/"checkout"
            def git(*args):
                return subprocess.check_output(["git","-c","core.hooksPath=/dev/null",
                                                "-c","user.name=Fixture","-c","user.email=fixture@localhost",
                                                *args],text=True,stderr=subprocess.PIPE).strip()
            git("init","--bare","--initial-branch=main",remote)
            git("clone",remote,checkout)
            project = checkout/".process/project.json"
            project.parent.mkdir()
            project.write_text(json.dumps(dict(repository=dict(slug="fixture/project",defaultBranch="main"))))
            git("-C",checkout,"add",".process")
            git("-C",checkout,"commit","-m","Fixture project")
            git("-C",checkout,"push","origin","main")
            base = git("-C",checkout,"rev-parse","HEAD")
            git("-C",checkout,"switch","-c","train/test")
            git("-C",checkout,"commit","--allow-empty","-m","Assembled head")
            head = git("-C",checkout,"rev-parse","HEAD")
            git("-C",checkout,"push","origin","train/test")
            git("-C",checkout,"switch","main")
            git("-C",checkout,"commit","--allow-empty","-m","Independent main change")
            git("-C",checkout,"push","origin","main")
            before = git("-C",remote,"show-ref")
            body = hashlib.sha256(b"independently verified description").hexdigest()
            evidence = root/"evidence"
            packet = dict(pr=17,head=head,body=body,report=dict(exit=0))
            prepared = dict(verifiedProvenance=save_bytes(evidence,json.dumps(packet).encode()),
                            provenanceReport=dict(body=body))
            train = dict(pr=17,base=base,head=head,body=body)
            observation = dict(branch="train/test",train=train)
            binding = project_binding(checkout)
            def unexpected_merge(*args,**kwargs):
                self.fail("promotion attempted the tracker or merge writer after evidence changed")
            with (root/"lock").open("w") as lock:
                with self.assertRaisesRegex(ReviewEvidenceChanged,"default branch advanced"):
                    promote_verified(binding,observation,prepared,evidence,lock.fileno(),run=unexpected_merge)
                train["body"] = hashlib.sha256(b"edited description").hexdigest()
                with self.assertRaisesRegex(Refused,"final provenance evidence differs"):
                    promote_verified(binding,observation,prepared,evidence,lock.fileno(),run=unexpected_merge)
            self.assertEqual(git("-C",remote,"show-ref"),before)
