import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.config import project_binding
from kit.runtime.plans import save_bytes, read_plan
from kit.runtime.pull_review import ReviewEvidenceChanged
from kit.runtime.train_provenance import draft_provenance
from kit.runtime.train_source import git
from kit.runtime.train_report import publish_report,report_confirmed
from kit.runtime.director import claim
from kit.runtime.dispatch import new_state
from kit.runtime.authority import Authority
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.reviewer_launch import launch_train_provenance
from kit.runtime.worker_receipts import action_area,receive
from test_matrix_tools import BASELINE, DEVELOPMENT


class TrainProvenanceTests(unittest.TestCase):
    def test_project_fixture_runners_load_their_dependencies_from_the_adopted_checkout(self):
        from release_snapshot import staged_project
        cases = {
            "launch_rules": "DecisionTests.test_numeric_boundaries",
            "review_scope": "OwnPaths.test_merge_from_default_branch_is_never_counted",
            "train_record": "Render.test_full_record_renders_the_exact_description",
            "train_publish": "Description.test_every_call_names_the_configured_repository_whatever_the_working_folder",
            "train_assemble": "TrainName.test_the_next_promotion_after_the_clock_is_named_in_the_zone",
            "trunk_check": "TestLines.test_a_clean_pr_passes_every_line_in_order",
            "hosted_principal": "HostedPrincipalTest",
            "pr_metadata": "Attribution.test_band_and_agents",
            "ready_check": "Condition5.test_open_change_without_branch_fails",
        }
        with staged_project(DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as root:
            for runner, case in cases.items():
                with self.subTest(runner=runner):
                    script = root / ".process/scripts/tests" / ("run_" + runner + ".py")
                    result = subprocess.run([sys.executable, "-IB", script, case], cwd=root, capture_output=True,
                                            text=True, timeout=120)
                    output = result.stdout + result.stderr
                    self.assertEqual(result.returncode, 0, output[-2000:])
                    self.assertRegex(output, r"Ran [1-9]\d* tests? in ")

    def test_train_exports_execute_the_registered_native_contracts_in_a_private_clone(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        contracts = DEVELOPMENT / "tests/contracts"
        native = DEVELOPMENT / "tests/carried/scripts/tests"
        driver = """import sys, unittest
sys.path.insert(0, sys.argv[1])
import attribution_fixtures
attribution_fixtures.SCRIPTS = sys.argv[2]
suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[3:])
raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
"""
        with staged_project(DEVELOPMENT,repository,BASELINE) as project:
            scripts = project / ".process/scripts"
            cases = []
            for verb in ("assemble", "publish", "record", "promote"):
                name = "train-" + verb
                for suffix in ("", ".py"):
                    entry = name + suffix
                    overlay = json.loads((contracts/("overlay__.process__scripts__"+entry+".json")).read_bytes())
                    self.assertEqual(project/overlay["entry"], scripts/entry)
                    spec = json.loads((contracts/overlay["uses"]).read_bytes())
                    self.assertEqual(spec["path"], "K/scripts/"+entry)
                    self.assertEqual((scripts/entry).read_bytes(), (DEVELOPMENT/"kit/scripts"/entry).read_bytes())
                    argv = [sys.executable, "-IB", scripts/entry] if suffix else [scripts/entry]
                    result = subprocess.run([*argv, "--invalid-option"], cwd=project, capture_output=True, text=True)
                    self.assertEqual(result.returncode, spec["invalidExit"], result.stdout+result.stderr)
                    self.assertIn(name, result.stdout+result.stderr)
                    for case in spec["cases"]:
                        if case not in cases:
                            cases.append(case)
            cases.extend((
                "run_train_assemble.OptIn.test_a_train_that_is_not_an_object_or_a_project_without_its_values_is_exit_1",
                "run_train_publish.Description.test_every_call_names_the_configured_repository_whatever_the_working_folder",
                "run_train_promote.Round2.test_a_merged_train_pr_into_another_branch_is_reported_not_verified",
                "run_train_record.Arguments.test_a_project_json_that_is_not_an_object_is_exit_1",
            ))
            result = subprocess.run([sys.executable,"-IB","-c",driver,native,scripts,*cases],
                                    cwd=project,capture_output=True,text=True,timeout=180)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn(f"Ran {len(cases)} tests",result.stderr)

    def test_project_provenance_suite_requires_a_bounded_train_correction(self):
        from release_snapshot import staged_project
        spec = DEVELOPMENT/"tests/contracts/T__carried__scripts__tests__run_provenance_review_step.py.json"
        case = json.loads(spec.read_bytes())
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as project:
            runner = project/".process"/case["entry"]
            self.assertEqual(runner.read_bytes(),(DEVELOPMENT/"tests/carried"/case["entry"]).read_bytes())
            git(project,"init","-qb","main")
            git(project,"-c","user.name=Fixture","-c","user.email=test@localhost","commit","--allow-empty","-qm","Base")
            git(project,"update-ref","refs/remotes/origin/main","HEAD")
            procedure = project/".process/workflows/train-provenance.md"
            git(project,"add","--",procedure.relative_to(project).as_posix())
            git(project,"-c","user.name=Fixture","-c","user.email=test@localhost","commit","-qm","Publish procedure")
            command = [sys.executable,"-IB",runner]
            run = subprocess.run(command,cwd=project,capture_output=True,text=True,timeout=30)
            self.assertEqual(run.returncode,0,run.stderr[-2500:])
            self.assertIn(f"Ran {case['tests']} tests",run.stderr)
            stub = (project/".process/adapters/codex/provenance-check.md").read_text()
            for name in ("provenance-check","provenance-locate"):
                entry = project/".process/scripts"/name
                self.assertIn(entry.relative_to(project).as_posix()+" --pr <n>",stub)
                self.assertTrue(os.access(entry,os.X_OK))
            procedure.write_text(procedure.read_text().replace("most five deliveries","most six deliveries"))
            rejected = subprocess.run(command+["TrainProcedure.test_rerun_and_merge_wait"],cwd=project,
                                      capture_output=True,text=True,timeout=15)
            self.assertEqual(rejected.returncode,1)
            self.assertIn("most five deliveries",rejected.stderr)

    def test_installed_checker_binds_claims_to_the_published_body_and_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/"fixture.tar"
            subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive",
                            "--output="+str(archive),BASELINE,".claude/scripts",".claude/hooks/lib",".process"],check=True)
            subprocess.run(["tar","-xf",archive,"-C",root],check=True)
            git(root,"init","-q","-b","main")
            git(root,"remote","add","origin",root.as_uri())
            git(root,"add",".claude",".process")
            git(root,"-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","Fixture")
            head = git(root,"rev-parse","HEAD")
            git(root,"update-ref","refs/pull/12/head",head)
            binding = project_binding(root)
            storage = root/"archive"
            record,metadata = {"head":head},{"train":"train/fixture"}
            body = ("Head "+head+"\n<!-- train-record v1\n"+json.dumps(record)+"\n-->\n"
                    "<!-- train-metadata:\n"+json.dumps(metadata)+"\n-->")
            publication = dict(pr=12,head=head,branch="train/fixture",record=save_bytes(storage,json.dumps(record).encode()))
            saved = save_bytes(storage,json.dumps(metadata).encode())
            repo = {"full_name":binding["slug"]}
            pr = dict(number=12,state="open",draft=True,base=dict(ref="main",repo=repo),
                      head=dict(ref="train/fixture",sha=head,repo=repo),body=body)
            fixture = root/"state"
            fixture.write_text(json.dumps(dict(slug=binding["slug"],items={"12":dict(kind="pr",body=body,head=head)})))
            env = dict(FAKE_GH_STATE=str(fixture),FAKE_GH_LOG=str(root/"calls"),PROVENANCE_LLM_URL="",
                       PATH=str(root/".process/scripts/tests/fake-gh-provenance-check")+os.pathsep+os.environ["PATH"])
            with patch.dict(os.environ,env):
                result = draft_provenance(binding,publication,saved,storage,read=Mock(return_value=pr))
                self.assertEqual(result["report"]["exit"],0)
                self.assertGreater(result["report"]["counts"]["VERIFIED"],0)
                raw = json.loads(read_plan(storage,result["commands"]["provenance-check"]["stdout"]))
                self.assertEqual(raw["body_sha256"],hashlib.sha256(body.encode()).hexdigest())
                self.assertEqual(result["commands"]["provenance-locate"]["status"],"NOT-RUN")
                with self.assertRaisesRegex(ReviewEvidenceChanged,"description changed"):
                    draft_provenance(binding,publication,saved,storage,
                                     read=Mock(side_effect=[pr,dict(pr,body=body+" edited")]))
            key = root/"test-key"
            subprocess.run(["ssh-keygen","-qt","ed25519","-N","","-f",key],check=True)
            trust = root/"trust"
            trust.write_text("process-journal "+key.with_suffix(".pub").read_text())
            git(root,"init","--bare","-q",root/"journal.git")
            store = SignedJournal(Journal(root/"journal-cache",str(root/"journal.git")),binding["slug"],
                                  Authority(trust),key,ObservedHead(root/"witness"))
            stage = root/"witness.build-evidence"
            storage.rename(stage)
            digest = save_bytes(stage,json.dumps(result).encode())
            cfg = dict(project=binding["slug"],machine="fixture",worktree=str(root),witness=str(root/"witness"),
                       checkoutRoot=str(root/"checkouts"),workerImage="sha256:"+"a"*64,
                       targets={"delivery-review":dict(harness="codex",role="reviewer"),
                                "train-provenance":dict(harness="copilot",role="reviewer",model="fixture-train")})
            state = new_state(binding["slug"])
            claim(state,"fixture","t2")
            job = dict(publication=publication,job="train-build",state="reserved",
                       next="assess-train-provenance",provenance=digest)
            state["jobs"] = {"slot":job}
            store.append(None,state)
            with patch("kit.runtime.reviewer_launch.helper",return_value=["echo",'{"address":"t3"}']) as launch:
                for _ in range(2):
                    action = launch_train_provenance(cfg,store,None,lambda:True,"slot",job,stage,read=Mock(return_value=pr))
            launch.assert_called_once()
            argv=launch.call_args.args[-1]
            self.assertIn("copilot",argv)
            self.assertEqual(argv[argv.index("--model")+1],"fixture-train")
            area = action_area(cfg,action["id"])
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                       HC_TERMINAL_ID="t3")
            worker = area/"grant/process-worker"
            assessment = json.loads((area/"grant/assignment-evidence.json").read_bytes())
            assessment.update(manual=[],candidates=[],findings=[])
            answer = root/"answer"
            answer.write_text(json.dumps(assessment))
            for args in (["ack"],["settle","approved",answer]):
                subprocess.run([worker,*args],env=env,check=True,capture_output=True)
            settled = receive(cfg,store,action["id"])
            self.assertEqual(settled["disposition"],"approved")
            self.assertEqual(json.loads(read_plan(stage,settled["assessment"])),assessment)
            self.assertNotIn("tasks",store.read()[1])
            job.update(provenanceReview=action["id"],assessment=settled["assessment"])
            def edit(binding,number,text,storage,lock):
                self.assertEqual(number,12)
                pr["body"] = text
                data = json.loads(fixture.read_text())
                data["items"]["12"]["body"]=text
                fixture.write_text(json.dumps(data))
            writer = Mock(side_effect=edit)
            for _ in range(2):
                published = publish_report(binding,job,settled,stage,0,read=Mock(return_value=pr),write=writer)
            writer.assert_called_once()
            self.assertIn("### Provenance check",pr["body"])
            with patch.dict(os.environ,dict(FAKE_GH_STATE=str(fixture),FAKE_GH_LOG=str(root/"calls"),PROVENANCE_LLM_URL="",
                    PATH=str(root/".process/scripts/tests/fake-gh-provenance-check")+os.pathsep+os.environ["PATH"])):
                final = draft_provenance(binding,publication,saved,stage,read=Mock(return_value=pr))
            self.assertEqual(final["body"],published["body"])
            self.assertTrue(report_confirmed(result,final))
            pr["body"] += "\nMaintainer edit"
            with self.assertRaisesRegex(ReviewEvidenceChanged,"changed before reporting"):
                publish_report(binding,job,settled,stage,0,read=Mock(return_value=pr),write=writer)
            writer.assert_called_once()
