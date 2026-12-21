import json
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch

from tests.unit.launched import past_interpreter
from kit.runtime.assembly_source import assembly_inputs
from kit.runtime.assembly_worker import assemble_snapshot
from kit.runtime.assembly_service import build_bundle,file_digest
from kit.runtime.assembly_publish import publish_build,train_metadata
from kit.runtime.plans import save_bytes
from kit.runtime.config import project_binding
from kit.runtime.promotion_rebuild import rebuild
from kit.runtime.train_source import git


class TrainAssemblyTests(unittest.TestCase):
    def test_disconnected_worker_builds_only_the_pr_owned_by_the_hourly_slot(self):
        fx = runpy.run_path(str(Path(__file__).resolve().parents[1]/"carried/scripts/tests/run_train_assemble.py"))
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",
                                         "process-vetting-native-director:disposable"],text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root,"init","--quiet","--template=","-b","trunk")
            git(root,"config","user.name","Fixture")
            git(root,"config","user.email","fixture@localhost")
            git(root,"remote","add","origin",root.as_uri())
            config = root/".process/project.json"
            config.parent.mkdir()
            policy = fx["project_with"](buildCommands=[["sh","-c","test -f feature.txt"]])
            policy["train"].update(dropStatus="Rejected",messages=dict(conflict="conflict {files}",build="failed {check}"))
            config.write_text(json.dumps(policy))
            parser = root/fx["PROJECT"]["train"]["exemptionCheck"]
            parser.parent.mkdir(parents=True)
            parser.write_text("import re\nENTRY = re.compile('.*')\ndef parse_exemption(body): return None\n")
            git(root,"add",".")
            git(root,"commit","-qm","Default branch policy")
            base = git(root,"rev-parse","HEAD")
            git(root,"checkout","-qb","task")
            (root/"feature.txt").write_text("completed feature\n")
            git(root,"add","feature.txt")
            git(root,"commit","-qm","Complete the feature")
            head = git(root,"rev-parse","HEAD")
            git(root,"update-ref","refs/pull/7/head",head)
            git(root,"checkout","-q","trunk")
            selected = [dict(pr=7,head=head,issues=[19])]
            def node(num,issue):
                return fx["node"](num,head,fx["created"](num),issues=[fx["issue"](issue,comments=[fx["marker"](head)])])
            page = dict(data=dict(prs=dict(nodes=[node(7,19),node(8,20)],pageInfo=dict(hasNextPage=False)),
                                  train=dict(pullRequests=dict(nodes=[]))))
            at = "2026-11-20T17:17:00+00:00"
            binding = project_binding(root)
            packet = assembly_inputs(binding,binding["slug"]+"/train-build/"+at,selected,read=Mock(return_value=page))
            output = root/"result.bundle"
            receipt = assemble_snapshot(binding,packet,at,image,output)
            record = receipt["record"]
            self.assertEqual((receipt["exit"],record["base"],record["train"]),(0,base,"train/2026-11-20-1330"))
            self.assertEqual([(r["pr"],r["issue"],r["head"]) for r in record["included"]],[(7,19,head)])
            self.assertEqual(git(root,"bundle","list-heads",output),record["head"]+" refs/process/assembled")
            self.assertEqual(git(root,"rev-parse","HEAD"),base)
            storage = root/"evidence"
            saved = dict(assembly=save_bytes(storage,json.dumps(receipt).encode()),bundle=file_digest(output))
            output.rename(storage/saved["bundle"])
            build = build_bundle(binding,storage,saved,image)
            self.assertTrue(build["passed"],build)
            self.assertEqual((build["head"],build["base"]),(record["head"],base))
            saved["build"] = save_bytes(storage,json.dumps(build).encode())
            fake = Path(__file__).resolve().parents[1]/"carried/scripts/tests/fake-gh-train-publish"
            state = root/"gh-state"
            state.write_text(json.dumps(dict(slug=binding["slug"],board=dict(owner="example-org",number=7,
                                         field="Stage",options=["Approved","Rejected"]),prs={},closing={},issues={},fail=[])))
            env = dict(PATH=str(fake)+os.pathsep+os.environ["PATH"],FAKE_GH_STATE=str(state),FAKE_GH_LOG=str(root/"calls"))
            def read(args):
                self.assertEqual(args,["api",f'repos/{binding["slug"]}/pulls/900'])
                pr = json.loads(state.read_bytes())["prs"]["900"]
                repo = {"full_name":binding["slug"]}
                return dict(number=900,state="open",draft=pr["isDraft"],body=pr["body"],base=dict(ref=pr["base"],repo=repo),
                            head=dict(ref=pr["headRefName"],sha=git(root,"rev-parse",pr["headRefName"]),repo=repo))
            with patch.dict(os.environ,env),(storage/"lock").open("w") as lock:
                for _ in range(2):
                    confirmed = publish_build(binding,packet,storage,saved,binding["slug"]+"/train-build/"+at,lock.fileno(),read=read)
                self.assertEqual(confirmed["pr"],900)
                block = {"train":record["train"],"prs":[{"pr":7,"head":head}]}
                def notes(argv,**kwargs):
                    self.assertEqual(past_interpreter(argv)[1:-1],["--train","900","--notes-only","--expected-head",record["head"]])
                    if argv[-1]=="--write":
                        host = json.loads(state.read_bytes())
                        host["prs"]["900"]["body"]+="\n<!-- train-metadata:\n"+json.dumps(block)+"\n-->\n"
                        state.write_text(json.dumps(host))
                    return subprocess.CompletedProcess(argv,0,json.dumps(block),"")
                writer = Mock(side_effect=notes)
                for _ in range(2):
                    train_metadata(binding,confirmed,storage,lock.fileno(),read=read,run=writer)
                self.assertEqual([call.args[0][-1] for call in writer.call_args_list],["--json","--write","--json"])
            self.assertEqual(git(root,"rev-parse","refs/heads/"+record["train"]),record["head"])
            self.assertEqual(list(json.loads(state.read_text())["prs"]),["900"])
            # Promotion owns the same already-ready train when the Ready inventory changes.
            host = json.loads(state.read_bytes())
            host["prs"]["900"]["isDraft"] = False
            state.write_text(json.dumps(host))
            git(root,"update-ref","refs/pull/8/head",head)
            def observe(*_):
                pr = read(["api",f'repos/{binding["slug"]}/pulls/900'])
                return dict(branch=record["train"],train=dict(pr=900,base=base,head=pr["head"]["sha"],
                            merge=None,body=hashlib.sha256(pr["body"].encode()).hexdigest()))
            observed = observe()
            body = host["prs"]["900"]["body"]
            page = dict(data=dict(prs=dict(nodes=[node(8,20)],pageInfo=dict(hasNextPage=False)),
                                  train=dict(pullRequests=dict(nodes=[dict(number=900,isDraft=False,body=body,
                                                                         headRefOid=record["head"])]))))
            def capture(binding,slot,rows,promotion):
                return assembly_inputs(binding,slot,rows,read=Mock(return_value=page),promotion=promotion)
            def publish(*args):
                return publish_build(*args,read=read)
            screen = dict(ready=dict(candidates=[dict(pr=8,head=head,issues=[20])]),
                          screen=dict(joined=[dict(pr=8,head=head)]))
            selection = Mock(return_value=dict(evidence=save_bytes(storage,json.dumps(screen).encode())))
            slot = binding["slug"]+"/train-promotion/2026-11-20T18:30:00+00:00"
            host["closing"]={"7":[19]}
            host["issues"]={"19":dict(comments=[],status="Approved",onBoard=True)}
            state.write_text(json.dumps(host))
            report = f"# QA matrix evidence\n\n## check\n\n- Command: bash check.sh\n- Head: {head}\n- Output: check.log\n"
            measured = dict(pr=900,base=base,head=head,rows=dict(check="FAIL"),
                            files={"evidence.md":save_bytes(storage,report.encode()),"check.log":save_bytes(storage,b"test_x failed")})
            candidate = dict(next="drop-matrix-failure",matrixDrop=dict(pr=7,issue=19,head=head,row="check",
                             test="test_x",failing=save_bytes(storage,json.dumps(measured).encode())))
            with patch.dict(os.environ,env),(storage/"lock").open("w") as lock:
                for _ in range(5):
                    observed,candidate = rebuild(binding,slot,observed,candidate,storage,image,lock.fileno(),
                                                 selection,observe,Mock(),capture=capture,publish=publish,record=lambda *_:record)
            self.assertEqual(candidate["next"],"read-promotion-metadata")
            self.assertEqual(candidate["publication"]["pr"],900)
            rebuilt = json.loads((storage/candidate["publication"]["record"]).read_bytes())
            self.assertEqual([(r["pr"],r["issue"]) for r in rebuilt["included"]],[(8,20)])
            self.assertEqual([(r["pr"],r["reason"]) for r in rebuilt["dropped"]],[(7,"matrix")])
            issue = json.loads(state.read_bytes())["issues"]["19"]
            self.assertEqual(issue["status"],"Rejected")
            self.assertEqual(len(issue["comments"]),1)
            for expected in ("bash check.sh","test_x failed",head):
                self.assertIn(expected,str(issue["comments"][0]))
