from pathlib import Path
from contextlib import nullcontext
import json
import os
import subprocess
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.prior_work import compare_task,observe_search,prime_sources,review_task
from kit.runtime.worker_receipts import action_area,issue_grant,receive


def _area_of(cfg, action):
    return action_area(cfg, action)
from kit.runtime.handoff import required_members
from kit.runtime.feature_review import review_feature
from kit.runtime.iteration_conflicts import review_iteration
from test_effects import MemoryStore


class PriorWorkTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.origin=Path(scratch.name)/"origin"
        self.origin.mkdir()
        def git(folder,*args):
            return subprocess.check_output(["git","-C",folder,*args],text=True,stderr=subprocess.PIPE).strip()
        git(self.origin,"init","-qb","main")
        def commit(label):
            git(self.origin,"add",".")
            git(self.origin,"-c","user.name=Fixture","-c","user.email=test@example.invalid","commit","-qm",label)
        (self.origin/"value.py").write_text("def value(): return 3\n")
        (self.origin/"test_value.py").write_text("from value import value\nassert value() == 3\n")
        (self.origin/"legacy.py").write_text("obsolete = True\n")
        commit("base")
        base=git(self.origin,"rev-parse","HEAD")
        self.root=Path(scratch.name)/"checkout"
        git(self.origin,"clone","-q","--no-local",str(self.origin),str(self.root))
        git(self.origin,"switch","-qc","change")
        (self.origin/"legacy.py").unlink()
        (self.origin/"other.py").write_text("other = 7\n")
        commit("in progress")
        head=git(self.origin,"rev-parse","HEAD")
        git(self.origin,"update-ref","refs/pull/7/head",head)
        def ref(path,quote):
            return dict(path=path,quote=quote,blob=git(self.origin,"rev-parse","HEAD:"+path))
        self.code=ref("value.py","return 3")
        self.test=ref("test_value.py","assert value() == 3")
        self.pr=dict(pr=7,head=head,source=ref("other.py","other = 7"))
        self.removal=dict(pr=7,head=head,side="removed",source=dict(path="legacy.py",
                          blob=git(self.origin,"rev-parse",base+":legacy.py"),quote="obsolete = True"))
        self.context=dict(task=1,revision=base,digest="f"*64,criteria=[dict(number=1,text="Return a value.")],
                          openPulls=[dict(number=7,headRefOid=head,baseRefOid=base)],linkedPulls=[dict(pr=5,state="MERGED",merge=base)])
        self.row=dict(criterion=1,text="Return a value.",status="delivered",reason="The value and assertion are on main.",
                      remaining=None,implementation=[self.code],verification=[self.test],searches=[],inFlight=[],
                      merged=[dict(pr=5,merge=base,source=self.code)])
        self.report=dict(task=1,revision=base,digest="f"*64,criteria=[self.row])
        prime_sources(self.root,self.context)

    def evaluate(self):
        return compare_task(self.root,self.context,self.report)["criteria"][0]

    def test_default_branch_evidence_distinguishes_delivery_from_partial_work(self):
        self.assertEqual(self.evaluate()["status"],"delivered")
        self.assertEqual(self.evaluate()["merged"],[5])
        self.row["verification"]=[]
        with self.assertRaisesRegex(Refused,"implementation and verification"):
            self.evaluate()
        self.row.update(status="partial",remaining="Implement verification.")
        self.assertEqual(self.evaluate()["remaining"],"Implement verification.")
        self.row["implementation"]=[]
        with self.assertRaisesRegex(Refused,"partially delivered"):
            self.evaluate()

    def test_open_pr_preserves_ownership_without_counting_as_delivery(self):
        self.row.update(inFlight=[self.pr],implementation=[],verification=[])
        with self.assertRaisesRegex(Refused,"implementation and verification"):
            self.evaluate()
        self.row.update(status="outstanding",remaining="Land the change.",searches=[dict(text="other = 7",path=".",found=False)])
        self.assertEqual(self.evaluate()["inFlight"],[7])
        self.row["inFlight"]=[self.removal]
        self.assertEqual(self.evaluate()["inFlight"],[7])
        self.row["inFlight"]=[dict(self.pr,source=self.code)]
        with self.assertRaisesRegex(Refused,"changed line"):
            self.evaluate()
        self.row["inFlight"]=[self.pr]
        self.row["searches"][0]["found"]=True
        with self.assertRaisesRegex(Refused,"pinned source observation"):
            self.evaluate()

    def test_stale_inventory_and_missing_criteria_or_open_source_are_refused(self):
        self.report["digest"]="b"*64
        with self.assertRaisesRegex(Refused,"measured Task"):
            self.evaluate()
        self.report["digest"]=self.context["digest"]
        self.report["criteria"]=[]
        with self.assertRaisesRegex(Refused,"each Task criterion"):
            self.evaluate()
        self.report["criteria"]=[self.row]
        self.row.update(status="unresolved",remaining="Resolve overlap.",inFlight=[dict(self.pr,head="0"*40)])
        with self.assertRaisesRegex(Refused,"measured open PR head"):
            self.evaluate()
        self.row.update(inFlight=[self.pr],implementation=[],verification=[],
                        reason="PR 7 returns a different value from the recorded implementation.")
        self.assertEqual(self.evaluate()["status"],"unresolved")
        good = dict(self.row)
        merged = dict(pr=5,merge=self.context["revision"],source=self.code)
        context_criteria = self.context["criteria"]
        self.context["criteria"] = [dict(number=2,text="Skipped one.")]
        with self.assertRaisesRegex(Refused,"numbered written criteria"):
            self.evaluate()
        self.context["criteria"] = context_criteria
        for label,change,message in (
                ("unknown status",dict(status="done"),"invalid prior-work assessment"),
                ("scalar evidence",dict(searches="none"),"invalid prior-work assessment"),
                ("unmeasured merge",dict(merged=[dict(merged,pr=6)]),"measured merged PR"),
                ("short merge revision",dict(merged=[dict(merged,merge="abc")]),"measured merged PR"),
                ("no remaining result",dict(status="partial",remaining=None),"outstanding result or decision"),
                ("outstanding with evidence",dict(status="outstanding",remaining="Do it.",searches=[]),"reproducible default-branch search")):
            with self.subTest(label):
                self.row.clear()
                self.row.update(good,**change)
                with self.assertRaisesRegex(Refused,message):
                    self.evaluate()

    def test_search_observations_and_pr_refs_refuse_malformed_or_moved_evidence(self):
        root,revision = self.root,self.context["revision"]
        observe_search(root,revision,dict(path=".",text="return 3",found=True))
        observe_search(root,revision,dict(path="value.py",text="never written",found=False))
        for label,search in (("not a mapping","value.py"),("extra key",dict(path=".",text="x",found=False,more=1)),
                             ("absolute path",dict(path="/etc",text="x",found=False)),
                             ("parent path",dict(path="../x",text="x",found=False)),
                             ("noncanonical path",dict(path="a//b",text="x",found=False)),
                             ("empty path",dict(path="",text="x",found=False)),
                             ("multiline text",dict(path=".",text="a\nb",found=False)),
                             ("non-boolean found",dict(path=".",text="x",found=0)),
                             ("observation differs",dict(path="value.py",text="return 3",found=False)),
                             ("git failure",dict(path="value.py",text="x",found=False))):
            with self.subTest(label):
                target = "nonexistent-revision" if label=="git failure" else revision
                with self.assertRaises(Refused):
                    observe_search(root,target,search)
        with self.assertRaisesRegex(Refused,"default branch moved"):
            prime_sources(root,dict(self.context,revision="1"*40))
        moved = dict(self.context,openPulls=[dict(self.context["openPulls"][0],headRefOid="2"*40)])
        with self.assertRaisesRegex(Refused,"PR evidence moved"):
            prime_sources(root,moved)
        # a base revision that the checkout lacks is fetched from the origin
        base = self.context["openPulls"][0]["baseRefOid"]
        subprocess.run(["git","-C",root,"gc","-q","--prune=now"],check=True)
        refs = prime_sources(root,self.context)
        self.assertIn("refs/process/prior/base/7",refs)

    def test_signed_prior_work_assessment_is_reused_after_restarting_the_planner(self):
        root=self.root.parent
        db=MemoryStore()
        db.state.update(owner=dict(machine="m",terminal="t1"))
        cfg=dict(project="r",machine="m",checkoutRoot=str(root/"workers"),witness=str(root/"head"),workerImage="fixture",
                 targets={"prior-work-review":dict(harness="codex",role="business-analyst",model="fixture-model")})
        binding=dict(root=str(self.root),slug="r")
        calls=[]
        def send(cfg,store,enabled,source,head,spec,argv,files,action,*,writable):
            self.assertFalse(writable)
            self.assertIn("fixture-model",argv)
            expected=(self.context if action["stage"]=="prior-work-review" else
                      feature if action["stage"]=="requirement-review" else cross)
            self.assertEqual(json.loads(files["packet.json"]),expected)
            area=_area_of(cfg,action["id"])
            area.mkdir(parents=True)
            (area/"checkout").symlink_to(self.root,target_is_directory=True)
            issue_grant(cfg,action,["docker","run","fixture"])
            (area/"grant/packet.json").write_bytes(files["packet.json"])
            calls.append(action["id"])
            return "t2"
        def review():
            return review_task(cfg,db,binding,self.context,lambda:True,lambda:(3,["t1"]),
                               checkout=lambda _:nullcontext(binding),send=send)
        file=root/"answer.json"
        for ordinal in range(1,6):
            self.context["digest"]=self.report["digest"]=str(ordinal)*64
            result=review()
            self.assertEqual(review(),result)
            receipt=result["receipt"]
            area=_area_of(cfg,receipt)
            env=dict(os.environ,HC_TERMINAL_ID="t2",PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
            if ordinal==1:
                file.write_text(json.dumps(dict(self.report,digest="0"*64)))
                refused = subprocess.run([area/"grant/process-worker","settle","approved",file],env=env,capture_output=True)
                self.assertNotEqual(refused.returncode,0)
                self.assertIn(b"differs from its assigned task packet",refused.stderr)
                self.assertFalse((area/"outbox/settle.json").exists())
            file.write_text(json.dumps(self.report if ordinal==1 else {"criteria":self.report["criteria"]}))
            for args in (["ack"],["settle","approved",file]):
                subprocess.run([area/"grant/process-worker",*args],check=True,env=env,capture_output=True)
            signed=receive(cfg,db,receipt)
            self.assertIn("prior-work-evidence/"+signed["assessment"],required_members(db.state))
            self.assertEqual(review()["criteria"],self.report["criteria"])
            self.assertEqual(len(calls),ordinal)
        self.context["digest"]="6"*64
        self.assertEqual(review()["next"],"resolve-prior-work-review")
        self.assertEqual(len(calls),5)
        feature=dict(feature=9,revision=self.context["revision"],digest="e"*64,requirements=[],
                     statements=[dict(number=1,text="Return another value.")])
        cfg["targets"]["requirement-review"]=cfg["targets"]["prior-work-review"]
        def inspect_feature():
            return review_feature(cfg,db,binding,feature,lambda:True,lambda:(3,["t1"]),
                                  checkout=lambda _:nullcontext(binding),send=send)
        pending=inspect_feature()
        receipt=pending["receipt"]
        area=_area_of(cfg,receipt)
        mapping=dict(number=1,text="Return another value.",owners=[],missing="No native Requirement handles the additional value.")
        file.write_text(json.dumps(dict(feature=9,digest=feature["digest"],mappings=[mapping])))
        env.update(PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
        for args in (["ack"],["settle","approved",file]):
            subprocess.run([area/"grant/process-worker",*args],check=True,env=env,capture_output=True)
        signed=receive(cfg,db,receipt)
        self.assertIn("requirement-evidence/"+signed["assessment"],required_members(db.state))
        self.assertEqual(inspect_feature()["mappings"],[mapping])
        self.assertEqual(len(calls),6)
        cross=dict(anchor=9,iterationKey="4"*64,iteration="s1",revision=self.context["revision"],digest="5"*64,
                   tasks=[dict(number=2,parent=9,criteria=["Persist the first signal."],prerequisites=[]),
                          dict(number=3,parent=10,criteria=["Verify the first signal."],prerequisites=[])])
        cfg["targets"]["iteration-conflict-review"]=cfg["targets"]["requirement-review"]
        def inspect_iteration():
            return review_iteration(cfg,db,binding,cross,lambda:True,lambda:(3,["t1"]),checkout=lambda _:nullcontext(binding),send=send)
        receipt=inspect_iteration()["receipt"]
        area=_area_of(cfg,receipt)
        file.write_text(json.dumps(dict(digest=cross["digest"],conflicts=[])))
        env.update(PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
        for args in (["ack"],["settle","approved",file]):
            subprocess.run([area/"grant/process-worker",*args],check=True,env=env,capture_output=True)
        signed=receive(cfg,db,receipt)
        self.assertIn("requirement-evidence/"+signed["assessment"],required_members(db.state))
        self.assertTrue(inspect_iteration()["ready"])
        self.assertEqual(len(calls),7)

    def test_unsent_reservation_is_resumed_or_superseded_when_the_packet_changes(self):
        root=self.root.parent
        db=MemoryStore()
        db.state.update(owner=dict(machine="m",terminal="t1"))
        cfg=dict(project="r",machine="m",checkoutRoot=str(root/"workers"),witness=str(root/"head"),workerImage="fixture",
                 targets={"prior-work-review":dict(harness="codex",role="business-analyst",model="fixture-model")})
        binding=dict(root=str(self.root),slug="r")
        sent=[]
        def send(cfg,store,enabled,source,head,spec,argv,files,action,*,writable):
            sent.append(json.loads(files["packet.json"])["digest"])
            return "t2"
        def review():
            return review_task(cfg,db,binding,self.context,lambda:True,lambda:(3,["t1"]),
                               checkout=lambda _:nullcontext(binding),send=send)
        first=review()
        self.assertEqual((first["next"],sent),("await-prior-work-review",["f"*64]))
        action=db.state["actions"][first["receipt"]]
        action.pop("terminal",None)
        action.update(status="reserved",transport="not-sent")
        self.assertEqual(review()["receipt"],first["receipt"])
        self.assertEqual(sent,["f"*64,"f"*64])
        db.state["actions"][first["receipt"]].update(status="reserved",transport="not-sent")
        self.context["digest"]="a"*64
        refreshed=review()
        self.assertEqual(refreshed["next"],"refresh-prior-work")
        self.assertEqual(db.state["actions"][first["receipt"]]["disposition"],"superseded-before-delivery")
        self.assertEqual(len(sent),2)
