from pathlib import Path
import hashlib
import json
import os
import subprocess
import tempfile
import unittest

from kit.runtime.directions import direction_page,effective,record_direction
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore
from kit.runtime.authority import Authority
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.context import recovery_brief
from kit.runtime.handoff import required_members


class DirectionTests(unittest.TestCase):
    def test_conflicting_scoped_sources_require_owner_supersession_before_dispatch(self):
        from kit.runtime.directions import require_released
        with tempfile.TemporaryDirectory() as tmp:
            store=MemoryStore()
            store.state["owner"]=dict(machine="owner",terminal="t1")
            cfg=dict(machine="owner",project=store.state["project"],witness=tmp+"/head")
            first=dict(topic="fixture-choice",scope=dict(issue=7,action="qa"),instruction="Use fixture A.",
                       source="ruling A",supersedes=None)
            prior=record_direction(cfg,store,first)
            change=dict(first,instruction="Use fixture B.",source="ruling B")
            dispute=record_direction(cfg,store,change)
            self.assertEqual(record_direction(cfg,store,change),dispute)
            self.assertEqual(dispute["current"],prior["id"])
            self.assertEqual(recovery_brief(store.state)["instruction_conflicts"],[dispute])
            with self.assertRaisesRegex(Refused,"Owner disposition"):
                require_released(store.state,7,"qa")
            require_released(store.state,8,"qa")
            require_released(store.state,7,"plan")
            corrected=record_direction(cfg,store,dict(change,supersedes=prior["id"],source="owner resolution"))
            require_released(store.state,7,"qa")
            self.assertEqual(recovery_brief(store.state)["instruction_conflicts"],[])
            self.assertEqual(effective(cfg,store.state,7,"qa/"+("b"*64)),[corrected])
            self.assertIn("directions/"+dispute["proposed"],required_members(store.state))

    def test_owner_can_supersede_only_the_named_scope_and_retry_the_same_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=MemoryStore()
            store.state["owner"]=dict(machine="owner",terminal="t1")
            cfg=dict(project="r",machine="owner",witness=str(Path(tmp)/"head"))
            issue=dict(issue=42,action="implementation/abc")
            first=dict(instruction="Use format A.",source="owner session, message 1",scope=issue,supersedes=None)
            previous=record_direction(cfg,store,first)
            self.assertEqual(record_direction(cfg,store,first),previous)
            second=dict(first,instruction="Use format B.",source="owner session, message 2",supersedes=previous["id"])
            with self.assertRaises(Refused):
                record_direction(cfg,store,dict(second,scope="project"))
            replacement=record_direction(cfg,store,second)
            self.assertEqual(record_direction(cfg,store,first),previous)
            self.assertEqual(effective(cfg,store.read()[1],42,"implementation/abc"),[replacement])
            self.assertEqual(effective(cfg,store.read()[1],42,"implementation/def"),[])
            self.assertEqual(effective(cfg,store.read()[1],43,"implementation/abc"),[])
            self.assertEqual([previous["order"],replacement["order"]],[1,2])
            self.assertNotIn("Use format",str(store.state))
            for i in range(6):
                record_direction(cfg,store,dict(first,scope="project",instruction=f"Independent direction {i}"))
            page=direction_page(store.state,0)
            self.assertEqual([row["order"] for row in page["instructions"]],[2,3,4,5,6])
            last=direction_page(store.state,page["nextAfter"])
            self.assertEqual([row["order"] for row in last["instructions"]],[7,8])
            self.assertIsNone(last["nextAfter"])

    def test_host_entry_reads_back_signed_project_instruction_after_a_fresh_invocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            checkout=root/"checkout"
            subprocess.run(["git","init","-q",checkout],check=True)
            slug="example/process"
            project=checkout/".process"
            project.mkdir()
            (project/"project.json").write_text(json.dumps(dict(repository=dict(slug=slug,defaultBranch="main"))))
            remote=root/"remote.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            key=root/"journal"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            signers=root/"signers"
            signers.write_text("process-journal "+key.with_suffix(".pub").read_text())
            config=dict(project=slug,machine="host",worktree=str(checkout),witness=str(root/"head"),
                        remote=str(remote),cache=str(root/"cache"),signingKey=str(key),allowedSigners=str(signers))
            broker=root/".process/brokers"/(hashlib.sha256(slug.encode()).hexdigest()+".json")
            broker.parent.mkdir(parents=True)
            broker.write_text(json.dumps(config))
            broker.chmod(0o600)
            store=SignedJournal(Journal(root/"cache",str(remote)),slug,Authority(signers),key,ObservedHead(root/"head"))
            state=MemoryStore().state
            state.update(project=slug,owner=dict(machine="host",terminal="t1"))
            store.append(None,state)
            payload=dict(instruction="Keep the train paused until the release checks pass.",
                         source="owner decision at checkpoint 1",scope="project",supersedes=None)
            program=Path(__file__).resolve().parents[2]/"kit/bin/process"
            def run():
                return json.loads(subprocess.check_output([program,"record-direction","--project",checkout],
                    input=json.dumps(payload),text=True,env=dict(os.environ,HOME=tmp)))
            first=run()
            self.assertEqual(run(),first)
            state=store.read()[1]
            self.assertEqual(recovery_brief(state)["latest_project_directions"],[first["id"]])
            self.assertIn("directions/"+first["id"],required_members(state))
