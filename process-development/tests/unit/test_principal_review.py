import json
from kit.runtime.promotion_rebuild import drop_messages
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.authority import canonical
from kit.runtime.config import project_binding
from kit.runtime.dispatch import Refused,new_state
from kit.runtime.plans import read_plan,save_bytes
from kit.runtime.principal_review import PrincipalUnavailable,admit_principal,principal_cause,principal_packet,verify_principal
from kit.runtime.promotion import assembly_principal, publish_principal
from kit.runtime.train_source import git


class PrincipalTests(unittest.TestCase):
    def test_independent_model_reviews_only_selected_patches_and_blocking_finding_drops_that_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root,"init","-qb","main")
            git(root,"remote","add","origin",root.as_uri())
            git(root,"config","user.name","Fixture")
            git(root,"config","user.email","fixture@localhost")
            (root/".process").mkdir()
            config = dict(repository=dict(slug="o/r",defaultBranch="main"),
                          prMetadata=dict(riskRules=[dict(paths=["unselected"],minLevel="R2",domains=["ci-cd"])]))
            (root/".process/project.json").write_text(json.dumps(config))
            git(root,"add",".")
            git(root,"commit","-qm","base")
            base = git(root,"rev-parse","HEAD")
            git(root,"checkout","-qb","train/test")
            (root/"selected").write_text("selected change")
            git(root,"add","selected")
            git(root,"commit","-qm","selected")
            head = git(root,"rev-parse","HEAD")
            git(root,"update-ref","refs/pull/3/head",head)
            (root/"unselected").write_text("out of scope")
            git(root,"add","unselected")
            git(root,"commit","-qm","other change")
            train = dict(pr=17,head=git(root,"rev-parse","HEAD"),base=base)
            git(root,"update-ref","refs/pull/17/head",train["head"])
            git(root,"checkout","-q","main")
            binding = project_binding(root)
            storage = root/"matrix"
            selected = [dict(pr=3,head=head,risk="R2")]
            spec = dict(harness="claude",role="principal-security-architect",model="fixture-author")
            pr = dict(number=3,headRefOid=head,body='<!-- pr-metadata:\n{"agents":[{"model":"fixture-author"}]}\n-->')
            read = Mock(return_value=dict(data=dict(repository=dict(nameWithOwner="o/r",p3=pr))))
            with self.assertRaises(PrincipalUnavailable):
                principal_packet(binding,train,selected,spec,storage,read=read)
            copilot=principal_packet(binding,train,selected,dict(spec,harness="copilot",model="fixture-copilot"),storage,read=read)
            self.assertEqual(copilot["assessor"],"principal-security-architect-github-copilot-cli-fixture-copilot")
            packet = principal_packet(binding,train,selected,dict(spec,alternateModels=["fixture-principal"]),storage,read=read)
            self.assertEqual(packet["assessor"],"principal-security-architect-claude-code-fixture-principal")
            patch = read_plan(storage,packet["changes"][0]["patch"])
            self.assertIn(b"selected change",patch)
            self.assertNotIn(b"out of scope",patch)
            members = [dict(pr=3,head=head)]
            aggregate = assembly_principal(binding,train,members)
            self.assertEqual(aggregate,dict(pr=17,head=train["head"],risk="R2",members=members,blockAtLevel="R3"))
            self.assertIsNone(assembly_principal(binding,dict(pr=3,base=base,head=head),members))
            whole = principal_packet(binding,train,[aggregate],dict(spec,model="fixture-principal"),storage,read=read)
            self.assertEqual(whole["changes"],[])
            self.assertIn(b"out of scope",read_plan(storage,whole["aggregate"]["patch"]))
            with self.assertRaises(PrincipalUnavailable):
                principal_packet(binding,train,[aggregate],spec,storage,read=read)
            identity = dict(pr=17,head=train["head"],evidence=save_bytes(storage,canonical(whole)))
            with self.assertRaises(Refused):
                verify_principal(whole,identity,dict(identity,results={}),"approved")
            verify_principal(whole,identity,dict(identity,results={"17":dict(assessor=whole["assessor"],verdict="pass",findings=[])}),"approved")
            for verdict,level,passed in [("pass","R0",True),("fail","R1",False),("pass","R3",False)]:
                answer = dict(identity,results={"17":dict(assessor=whole["assessor"],verdict=verdict,
                                                           findings=[dict(level=level,summary="assembly change")])})
                receipt = dict(identity,status="settled",stage="principal-review",disposition="approved",id="action",
                               assessment=save_bytes(storage,canonical(answer)))
                block = dict(prs=[dict(members[0],security={"verdict":"not required"})])
                publish = Mock(return_value=save_bytes(storage,canonical(block)))
                result = publish_principal(binding,dict(branch="train/test",train=train),dict(principalAction="action"),
                                           receipt,storage,0,record=Mock(return_value=dict(included=members)),metadata=publish)
                self.assertEqual(result["aggregate"],dict(base=base,head=train["head"],passed=passed))
                self.assertEqual(result["drops"],[])
                self.assertEqual(publish.call_args.kwargs["findings"],{})
            digest = save_bytes(storage,canonical(packet))
            observation = dict(branch="train/test",train=train)
            prepared = dict(next="review-principal-evidence",principalEvidence=digest)
            state = new_state("o/r")
            state.update(epoch=1,jobs={"slot":dict(state="reserved",job="train-promotion",promotion=observation,preparation=prepared)})
            action = admit_principal(state,17,"principal-review",principal_cause(packet),1,slot="slot",evidence=digest,packet=packet)
            answer = dict(pr=17,head=train["head"],evidence=digest,results={"3":dict(assessor=packet["assessor"],
                          verdict="fail",findings=[dict(level="R3",summary="Fixture blocking finding")])})
            verify_principal(packet,action,answer,"approved")
            with self.assertRaises(Refused):
                verify_principal(packet,action,dict(answer,results={}),"approved")
            prepared["principalAction"] = action["id"]
            action.update(status="settled",disposition="approved",assessment=save_bytes(storage,canonical(answer)))
            block = dict(prs=[dict(pr=3,head=head,security=dict(answer["results"]["3"],dropped=True))])
            metadata = Mock(return_value=save_bytes(storage,canonical(block)))
            result = publish_principal(binding,observation,prepared,action,storage,0,record=Mock(return_value={"included":selected}),
                                       metadata=metadata)
            self.assertEqual(result["drops"],[3])
            self.assertEqual(metadata.call_args.kwargs["findings"],answer["results"])
            record = dict(included=[dict(pr=3,head=head,issue=9)])
            message = drop_messages(record,train,dict(next="drop-principal-findings",principalReport=result),storage)
            self.assertEqual(set(message),{"3"})
            self.assertEqual(message["3"]["issue"],9)
            self.assertIn("R3 Fixture blocking finding",message["3"]["message"])
