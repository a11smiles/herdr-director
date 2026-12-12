import copy
from pathlib import Path
import hashlib
import json
import os
import subprocess
import tempfile
import unittest

from kit.runtime.directions import RETRY,add_direction,direction_page,direction_text,effective,record_direction,topic_conflict,validate_direction
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore
from kit.runtime.authority import Authority
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.context import recovery_brief
from kit.runtime.handoff import required_members


class DirectionTests(unittest.TestCase):
    def test_conflicting_sources_need_owner_supersession_and_supersession_is_limited_to_the_named_scope(self):
        for scenario in (self.conflicting_scoped_sources_require_owner_supersession, self.supersede_only_the_named_scope):
            with self.subTest(scenario.__name__):
                scenario()

    def conflicting_scoped_sources_require_owner_supersession(self):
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

    def supersede_only_the_named_scope(self):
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


class DirectionRecordingEdgeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=MemoryStore()
        self.store.state["owner"]=dict(machine="owner",terminal="t1")
        self.cfg=dict(machine="owner",project=self.store.state["project"],witness=str(Path(tmp.name)/"head"))
        self.base=dict(instruction="Use fixture A.",source="owner",scope="project",supersedes=None)

    def seed(self,payload):
        return record_direction(self.cfg,self.store,payload)

    def test_invalid_directions_are_refused_before_anything_is_journaled(self):
        base=self.base
        refusals=[("requires instruction",[None,dict(base,extra=1),{k:v for k,v in base.items() if k!="source"}]),
                  ("stable rule name",[dict(base,topic="Bad Topic"),dict(base,topic=7)]),
                  ("invalid owner direction",[dict(base,instruction=" "),dict(base,source="x"*1001),dict(base,instruction=3)]),
                  ("project scope or one issue",[dict(base,scope="issue"),dict(base,scope=dict(issue=0,action="qa")),
                                                 dict(base,scope=dict(issue=1,action="../x")),dict(base,scope=dict(issue=1))]),
                  ("dispatch hold applies",[dict(base,effect="pause"),dict(base,effect="hold-dispatch",scope=dict(issue=1,action="not-a-stage"))]),
                  ("invalid superseded",[dict(base,supersedes="short"),dict(base,supersedes=5)])]
        for message,payloads in refusals:
            for payload in payloads:
                with self.subTest(message=message,payload=str(payload)[:60]),self.assertRaisesRegex(Refused,message):
                    validate_direction(payload)
        self.assertEqual(validate_direction(dict(base,topic="rule.one",effect="hold-dispatch",scope=dict(issue=1,action="qa"),
                                                 supersedes="a"*64)),("rule.one",dict(issue=1,action="qa"),"a"*64))
        self.assertEqual(validate_direction(base),(None,"project",None))

    def test_add_direction_records_holds_resolves_conflicts_and_refuses_unrelated_supersession(self):
        from kit.runtime.admission import LaunchHeld
        from kit.runtime.directions import require_released
        state=dict(directions={})
        add_direction(state,"k1",dict(effect="hold-dispatch"),None,dict(issue=7,action="qa"),None)
        self.assertEqual(state["directions"]["k1"],dict(id="k1",scope=dict(issue=7,action="qa"),order=1,supersedes=None,effect="hold-dispatch"))
        with self.assertRaisesRegex(LaunchHeld,"k1"):
            require_released(state,7,"qa")
        for label,old,scope in (("unknown",("f"*64),"project"),("other scope","k1","project")):
            with self.subTest(label),self.assertRaisesRegex(Refused,"must be current and have the same scope"):
                add_direction(state,"k2",{},None,scope,old)
        state["directions"]["k2"]=dict(id="k2",scope="project",order=2,supersedes="k1")
        with self.assertRaisesRegex(Refused,"must be current"):
            add_direction(state,"k3",{},None,dict(issue=7,action="qa"),"k1")
        state["instructionConflicts"]={"c":dict(topic="rule",current="k2")}
        state["directions"]["k2"]["supersedes"]=None
        unresolved=copy.deepcopy(state)
        with self.assertRaisesRegex(Refused,"sourced disposition on the same topic"):
            add_direction(unresolved,"k3",{},"other","project","k2")
        add_direction(state,"k3",{},"rule","project","k2")
        self.assertEqual((state["instructionConflicts"]["c"]["resolution"],state["directions"]["k3"]["topic"]),("k3","rule"))

    def test_add_direction_releases_spent_review_permits_in_the_direction_scope(self):
        stop=dict(stage="conformance",receipt="r"*64)
        def tasks():
            return {"7":dict(reviewStop=stop,adjudicatedCandidate="c1",reviewRoute="x",currentMeasurement=1),
                    "8":dict(reviewStop=stop,reviewPermit=dict(candidate="c2"),reviewRoute="y"),"9":dict()}
        state=dict(directions={},tasks=tasks())
        add_direction(state,"k1",{},None,dict(issue=7,action="review/conformance/"+"r"*64+"/c1"),None)
        self.assertEqual((sorted(state["tasks"]["7"]),sorted(state["tasks"]["8"])),(["reviewStop"],["reviewPermit","reviewRoute","reviewStop"]))
        state=dict(directions={},tasks=tasks())
        add_direction(state,"k1",{},None,"project",None)
        self.assertEqual([sorted(task) for task in state["tasks"].values()],[["reviewStop"],["reviewStop"],[]])

    def test_topic_conflict_repeats_a_ruling_records_a_dispute_and_reports_a_busy_journal(self):
        from kit.runtime.journal import Conflict
        topic=dict(self.base,topic="fixture-choice")
        first=self.seed(topic)
        scope="project"
        tip,state=self.store.read()
        self.assertIsNone(topic_conflict(self.cfg,self.store,tip,state,"k0",dict(topic,instruction="Other."),"other-topic",scope))
        self.assertEqual(topic_conflict(self.cfg,self.store,tip,state,"k1",dict(topic,source="same ruling, another message"),"fixture-choice",scope)["id"],first["id"])
        self.assertEqual(self.store.tip,tip)
        real=self.store.append
        self.store.append=lambda base,state:(_ for _ in ()).throw(Conflict())
        self.assertIs(topic_conflict(self.cfg,self.store,tip,state,"k2",dict(topic,instruction="Use fixture B."),"fixture-choice",scope),RETRY)
        self.store.append=real
        dispute=topic_conflict(self.cfg,self.store,tip,state,"k2",dict(topic,instruction="Use fixture B."),"fixture-choice",scope)
        self.assertEqual((dispute["current"],dispute["proposed"],dispute["next"]),(first["id"],"k2","record-sourced-supersession"))
        self.assertEqual(self.store.state["instructionConflicts"]["k2"],dispute)
        row=dict(self.store.state["directions"][first["id"]],scope=dict(issue=1,action="qa"))
        with self.assertRaisesRegex(Refused,"does not match its journal entry"):
            direction_text(self.cfg,row)

    def test_journal_races_are_retried_and_an_unreadable_write_is_never_accepted(self):
        from kit.runtime.journal import Conflict
        with self.assertRaisesRegex(Refused,"owning broker"):
            record_direction(dict(self.cfg,machine="other"),self.store,self.base)
        self.assertEqual((self.store.tip,self.store.state.get("directions")),(0,None))
        real=self.store.append
        calls=[]
        def racing(base,state):
            calls.append(base)
            if len(calls)==1:
                raise Conflict()
            return real(base,state)
        self.store.append=racing
        self.assertEqual(record_direction(self.cfg,self.store,self.base)["order"],1)
        self.assertEqual(len(calls),2)
        topic=dict(self.base,topic="choice",instruction="First.")
        record_direction(self.cfg,self.store,topic)
        calls.clear()
        dispute=record_direction(self.cfg,self.store,dict(topic,instruction="Second."))
        self.assertEqual((dispute["next"],len(calls)),("record-sourced-supersession",2))
        self.store.append=lambda base,state:(_ for _ in ()).throw(Conflict())
        with self.assertRaisesRegex(Conflict,"changed during recording"):
            record_direction(self.cfg,self.store,dict(self.base,instruction="Never lands."))
        self.store.append=lambda base,state:base+1
        with self.assertRaisesRegex(Refused,"journal readback"):
            record_direction(self.cfg,self.store,dict(self.base,instruction="Not journaled."))
