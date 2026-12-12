import unittest
import hashlib
import json
import subprocess
from pathlib import Path
import tempfile
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.scope_split import map_split,route_split
from test_effects import MemoryStore


class ScopeSplitTests(unittest.TestCase):
    def test_split_allows_a_verified_producer_input_and_detects_a_changed_source_or_missing_owner(self):
        from kit.runtime.scope_split import assessed_prerequisite,split_prerequisites
        from kit.runtime.requirement_review import SourceChanged
        from kit.runtime.plans import save_bytes
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            repo=root/"repo"
            subprocess.run(["git","init","-q","-b","main",repo],check=True)
            def git(*args):
                return subprocess.check_output(["git","-C",repo,*args],text=True).strip()
            git("remote","add","origin",repo.as_uri())
            (repo/".process").mkdir()
            (repo/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"))))
            consumer=repo/"consumer.py"
            consumer.write_text('inventory = read_file("paths.json")\n')
            def commit():
                git("add",".")
                git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
            commit()
            binding=dict(root=str(repo),branch="main",slug="o/r")
            cfg=dict(witness=str(root/"head"))
            scopes={41:["Produce the inventory."],42:["Check compatibility using the inventory."]}
            evidence=dict(consumer=42,producer=41,needs=scopes[42][0],delivers=scopes[41][0],input="paths.json",
                          source=dict(path="consumer.py",blob=git("rev-parse","HEAD:consumer.py"),quote=consumer.read_text().strip()))
            report=save_bytes(root/"head.requirement-evidence",json.dumps(dict(prerequisites=[evidence])).encode())
            state=dict(stages={"7/requirement-review":["r"]},actions={"r":dict(status="settled",disposition="approved",assessment=report)})
            def prove(scopes,n,p):
                return assessed_prerequisite(cfg,state,binding,7,scopes,n,p)
            edges={90:[],41:[],42:[41]}
            def native(b,n):
                return dict(issue=n,repository=b["slug"],relationships=[dict(repository="o/r",number=upstream,
                            state="open",rule="same-parent-peer") for upstream in edges[n]])
            result=split_prerequisites(binding,90,scopes,native,prove)
            self.assertEqual(result["42"][0]["evidence"],dict(evidence,assessment=report))
            edges[90]=[50]
            with self.assertRaisesRegex(Refused,"no delivery Task"):
                split_prerequisites(binding,90,scopes,native,prove)
            edges[41]=[50]
            self.assertTrue(split_prerequisites(binding,90,scopes,native,prove)["41"][0]["inherited"])
            consumer.write_text('inventory = []\n')
            commit()
            with self.assertRaises(SourceChanged):
                split_prerequisites(binding,90,scopes,native,prove)
    def test_split_retains_every_original_owner_and_only_reopens_unresolved_lineages(self):
        a=dict(kind="criterion-gap",criterion="Fix runner",expected="exit clean",observed="still running")
        b=dict(kind="criterion-gap",criterion="Measure fetch",expected="sample",observed="no sample")
        history=[dict(receipt="first",finding=a),
                 dict(receipt="second",finding=dict(kind="plan-findings",findings=[a,b],origins=["first/1","missed"])),
                 dict(receipt="third",finding=dict(kind="plan-findings",findings=[b],origins=["second/2"],
                     resolutions=[dict(reference="second/1",evidence="The runner exited through its public command.")]))]
        route=map_split(["Fix runner","Measure fetch"],history,{81:["Fix runner"],82:["Measure fetch"]})
        self.assertEqual(route["findings"],{"first/1":81,"second/1":81,"second/2":82,"third/1":82})
        self.assertEqual(route["resolvedFindings"],["first/1","second/1"])

    def test_conformance_compares_verified_objects_from_both_independent_checkouts(self):
        from kit.runtime.reviews import measured_diff
        with tempfile.TemporaryDirectory() as tmp:
            def repository(name,value):
                root=Path(tmp)/name
                subprocess.run(["git","init","-q",root],check=True)
                (root/"value").write_text(value+"\n")
                subprocess.run(["git","-C",root,"add","value"],check=True)
                subprocess.run(["git","-C",root,"-c","user.name=Fixture","-c","user.email=f@example.test",
                                "commit","-qm",name],check=True)
                return root,subprocess.check_output(["git","-C",root,"rev-parse","HEAD"],text=True).strip()
            prior,base=repository("aggregate","failed")
            leaf,head=repository("leaf","fixed")
            diff,size,paths=measured_diff(leaf,base,head,100000,alternate=prior)
            self.assertEqual(paths,b"value\0")
            self.assertGreater(size,0)
            self.assertIn("-failed\n+fixed",diff)
            self.assertEqual(measured_diff(leaf,"f"*40,head,100000,alternate=prior),(None,0,b""))


    def test_shared_operation_change_counts_only_when_the_criterion_cites_it(self):
        from kit.runtime.reviews import criterion_work
        plan="## Criterion 1\nAC1\nRun [checkpoint](#checkpoint-probe).\n## Checkpoint probe\nRead lock.\n## Other\nRename log."
        work=criterion_work(plan,["AC1"],"AC1")
        self.assertIn("Read lock.",work)
        self.assertNotIn("Rename log.",work)
        self.assertNotEqual(work,criterion_work(plan.replace("Read lock.","Observe lock and return status."),["AC1"],"AC1"))
    def test_fix_and_observation_have_independent_owners_and_retain_every_finding(self):
        criteria=["Stop the runner cooperatively.","Observe the fetch checkpoint."]
        finding=dict(kind="criterion-gap",criterion=criteria[1],expected="observed",observed="unknown")
        prior=[dict(receipt="r",finding=finding)]
        tasks={11:[criteria[0]],12:[criteria[1]]}
        routed=map_split(criteria,prior,tasks)
        self.assertEqual(routed["coverage"],{criteria[0]:11,criteria[1]:12})
        self.assertEqual(routed["findings"],{"r/1":12})
        for invalid in ({11:criteria},{11:criteria,12:[criteria[1]]},{11:[criteria[1]],12:["Other"]},
                        {11:[criteria[0]],12:[criteria[0]]}):
            with self.subTest(tasks=invalid),self.assertRaises(Refused):
                map_split(criteria,prior,invalid)

    def test_replayed_split_checks_existing_siblings_and_selects_the_ready_path(self):
        store=MemoryStore()
        owner=dict(machine="host",terminal="t1")
        store.state.update(owner=owner,tasks={})
        criteria=["Produce the inventory.","Verify migrated compatibility."]
        receipt="a"*64
        store.state["actions"][receipt]=dict(issue=2794,finding="f"*64)
        store.state["stages"]["2794/plan"]=[receipt]
        source=dict(stage="adjudicate-review-scope",criteria=criteria,scope_evidence="proof",active=None,
                    scopeReview=dict(receipt=receipt,stage="plan",acceptedBy=owner))
        store.state["tasks"]={"2794":source,"81":dict(stage="plan",scope_evidence="one",criteria=[criteria[0]]),
                              "82":dict(stage="plan",scope_evidence="two",criteria=[criteria[1]])}
        binding=dict(slug="r",root="fixture")
        size=Mock(return_value=dict(iteration="MVP1",requirement=17,tasks=[81,82,2794],otherIteration=[82]))
        verify=Mock()
        ready=Mock(side_effect=lambda _,issue:issue==81)
        def route():
            return route_split(dict(machine="host"),store,binding,owner,1,receipt,[82,81],size=size,
                               dependencies=lambda b,n:dict(repository=b["slug"],issue=n,relationships=[]),
                               ready=ready,verify=verify,read_finding=lambda *_:dict(kind="criterion-gap",criterion=criteria[1]))
        with self.assertRaisesRegex(Refused,"iteration"):
            route()
        self.assertNotIn("splitDelivery",source)
        size.return_value["otherIteration"]=[]
        self.assertEqual(route(),dict(next="dispatch",issue=81,targets=[81,82],sourceReview=receipt))
        tip=store.tip
        self.assertEqual(route()["issue"],81)
        self.assertEqual(store.tip,tip)
        self.assertEqual(verify.call_count,6)
        task=store.state["tasks"]["2794"]
        self.assertEqual((task["stage"],task["splitDelivery"]["findings"]),("await-split-delivery",{receipt+"/1":82}))
        store.state["tasks"]["81"]["active"]="working"
        self.assertEqual(route()["next"],"follow-split-delivery")

