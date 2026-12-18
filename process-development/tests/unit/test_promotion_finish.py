import copy
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes,read_plan
from kit.runtime.promotion_finish import finish,STAGES,_Stage
from kit.runtime.promotion_record import final_description,promote_verified,publish_final_description


class PromotionFinishTests(unittest.TestCase):
    def test_hosted_template_runs_from_a_project_with_only_its_configuration(self):
        kit = Path(__file__).resolve().parents[2]/"kit"
        workflow = (kit/"templates/trusted-train.yml").read_text()
        check = textwrap.dedent(workflow.split("        run: |\n",1)[1].split("\n  receipt:",1)[0])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(dict(
                repository=dict(slug="o/r",defaultBranch="main"),train=dict(branchPrefix="release/"))))
            modules = root/".github/process-validator"
            modules.mkdir(parents=True)
            for name in ("pr-metadata.py","train_project.py","agent_logs.py"):
                shutil.copy2(kit/"scripts"/name,modules/name)
            subprocess.run(["git","add","."],cwd=root,check=True)
            subprocess.run(["git","-c","user.name=Test","-c","user.email=test@localhost","commit","-qm","base"],cwd=root,check=True)
            base = subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True).strip()
            event = root/"event"
            env = dict(os.environ,PROCESS_PROJECT_ROOT=str(root),GITHUB_EVENT_PATH=str(event),GITHUB_REPOSITORY="o/r",
                       GITHUB_SHA=base,GITHUB_REF="refs/heads/main")
            for branch,sha,expected in (("topic",base,0),("topic","a"*40,0),("release/test","a"*40,1)):
                event.write_text(json.dumps(dict(pull_request=dict(base=dict(ref="main",sha=sha),head=dict(ref=branch)))))
                result = subprocess.run([sys.executable,"-IB","-c",check],cwd=root,env=env,capture_output=True,text=True)
                self.assertEqual(result.returncode,expected,result.stderr)
                if expected:
                    self.assertIn("trusted checkout differs",result.stderr)

    def test_train_requires_current_passing_jobs_after_superseded_runs(self):
        from kit.runtime.promotion_record import current_train_checks
        train = dict(pr=7,head="a"*40)
        binding = dict(slug="o/r",project={})
        for code,checks,expected in ((0,[("validate","pass")],True),(8,[("validate","pending")],False),
                                     (1,[("validate","fail")],False),(0,[("CodeQL","skipping")],False),(0,[],False)):
            with self.subTest(checks=checks):
                observed = Mock(returncode=code,stdout=json.dumps([dict(name=n,bucket=b) for n,b in checks]))
                if code==1:
                    from kit.runtime.promotion_record import TrainRejected
                    with self.assertRaisesRegex(TrainRejected,"failed hosted checks: validate"):
                        current_train_checks(binding,train,Mock(return_value=observed))
                else:
                    self.assertEqual(current_train_checks(binding,train,Mock(return_value=observed)),expected)

    def test_script_resumes_old_review_slots_without_dispatching_an_agent(self):
        from kit.runtime.train_provenance import SCRIPTED_PROVENANCE_STEPS
        with tempfile.TemporaryDirectory() as tmp:
            for step in SCRIPTED_PROVENANCE_STEPS:
                for code,manual,expected in [(0,[],"merge-verified-train"),(0,[1],"reject-train"),(2,[],"reject-train")]:
                    with self.subTest(step=step,code=code,manual=manual):
                        packet=dict(body="body",report=dict(exit=code,manual=manual))
                        stage=_Stage(binding={},observation=dict(train=dict(body="body")),slot="slot",
                                     candidate=dict(next=step,publication={},metadata={},provenance="prior"),
                                     storage=Path(tmp),measure=Mock(return_value=packet))
                        _,result,_=STAGES[step](stage)
                        if step in {"reconcile-promotion-provenance-limit","correct-train-description"}:
                            self.assertEqual((result["next"],result["rejection"]),("reject-train","prior"))
                        else:
                            self.assertEqual(result["next"],expected)

    def test_pending_or_failed_checks_and_unresolved_threads_keep_the_merge_writer_idle(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = "independently verified report"
            digest = hashlib.sha256(body.encode()).hexdigest()
            train = dict(pr=4,head="a"*40,base="b"*40,body=digest)
            packet = dict(train,report={"exit":0})
            evidence = dict(verifiedProvenance=save_bytes(root,canonical(packet)),provenanceReport={"body":digest})
            binding = dict(slug="o/r",branch="main",root=tmp)
            observation = dict(branch="train/test",train=train)
            good = dict(state="OPEN",base="main",headBranch="train/test",body=body,unresolved=[],draft=False,
                        pendingChecks=[],checkRollup="SUCCESS",mergeState="CLEAN")
            command = Mock()
            with patch("kit.runtime.promotion_record.current_train_checks",return_value=False), \
                    patch("kit.runtime.promotion_record.review_checkout",return_value=nullcontext(binding)), \
                    patch("kit.runtime.promotion_record.git",return_value=train["base"]), \
                    patch("kit.runtime.promotion_record.inspect_pull") as inspect:
                for fields in (dict(checkRollup="FAILURE"),dict(pendingChecks=["CodeQL"]),dict(mergeState="BLOCKED")):
                    inspect.return_value = dict(good,**fields)
                    self.assertIsNone(promote_verified(binding,observation,evidence,root,3,run=command))
                # A thread the backlog does not hold yet waits one pass; it is never a rejection.
                inspect.return_value = dict(good,unresolved=[{"thread":"unresolved"}])
                self.assertIsNone(promote_verified(binding,observation,evidence,root,3,run=command))
                command.assert_not_called()
                # A thread the backlog holds no longer keeps the merge from its remaining checks.
                inspect.return_value = dict(good,unresolved=[{"thread":"unresolved"}],mergeState="BLOCKED")
                with patch("kit.runtime.promotion_record.current_train_checks",return_value=True) as checks:
                    self.assertIsNone(promote_verified(binding,observation,dict(evidence,carriedThreads=["unresolved"]),
                                                       root,3,run=command))
                    checks.assert_called_once()
                command.assert_not_called()
                inspect.return_value = dict(good,draft=True)
                self.assertIsNone(promote_verified(binding,observation,evidence,root,3,run=command))
                self.assertEqual(command.call_args.args[0],["gh","pr","ready","4","--repo","o/r"])

    def test_clean_train_without_a_metadata_workflow_still_requires_the_hosted_receipt(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            body="verified build"
            digest=hashlib.sha256(body.encode()).hexdigest()
            train=dict(pr=4,base="b"*40,head="a"*40,body=digest)
            evidence=dict(verifiedProvenance=save_bytes(root,canonical(dict(train,report={"exit":0}))),
                          provenanceReport={"body":digest})
            binding=dict(slug="o/r",branch="main",root=tmp)
            branch="train/test"
            ready="2026-12-04T17:07:05Z"
            pull=dict(state="OPEN",base="main",headBranch=branch,body=body,unresolved=[],draft=False,
                      mergeState="CLEAN",readyAt=ready,lastEditedAt=None)
            merge=Mock(return_value=Mock(returncode=0,stdout=json.dumps(
                dict(pr=train["pr"],train=branch,exit=0,verified_merge="c"*40))))
            with patch("kit.runtime.promotion_record.review_checkout",return_value=nullcontext(binding)), \
                    patch("kit.runtime.promotion_record.git",return_value=train["base"]), \
                    patch("kit.runtime.promotion_record.inspect_pull",return_value=pull), \
                    patch("kit.runtime.promotion_record.current_train_checks",return_value=True), \
                    patch("kit.runtime.promotion_record.recover_train_validation",return_value="untriggered") as recover, \
                    patch("kit.runtime.promotion_record.waiting",return_value=None) as waiting, \
                    patch("kit.runtime.promotion_record.train_metadata_check_passed",return_value=False) as hosted:
                self.assertIsNone(promote_verified(binding,dict(branch=branch,train=train),evidence,root,3,run=merge))
                hosted.assert_called_once_with("o/r",branch,train,ready)
                recover.assert_called_once_with("o/r",train,ready)
                # No validation ran for the ready train, so it returns to draft for the next pass to mark ready again.
                self.assertEqual(merge.call_args.args[0],["gh","pr","ready","4","--repo","o/r","--undo"])
                self.assertIn("returned to draft",waiting.call_args.args[0])

    def test_metadata_workflow_requires_a_successful_run_after_ready_on_the_same_head(self):
        from kit.runtime.promotion_record import train_metadata_check_passed
        changed = "2026-12-04T17:07:05Z"
        train = dict(pr=16,head="a"*40,base="b"*40,body="d"*64)
        branch = "fixture/train-2026-12-04-1330"
        row = dict(id=52,run_number=9,run_attempt=1,event="pull_request_target",path=".github/workflows/trusted-train.yml",display_title="trusted-train-16",created_at="2026-12-04T17:07:08Z",
                   status="completed",conclusion="success",head_repository={"full_name":"o/r"},pull_requests=[])
        receipt = "train-16-{base}-{head}-{body}".format(**train)
        def passed(*runs,job=receipt):
            read = Mock(side_effect=[{"workflow_runs":list(runs)},{"jobs":[dict(name=job,status="completed",conclusion="success")]}])
            return train_metadata_check_passed("o/r",branch,train,changed,read)
        self.assertTrue(passed(row))
        unrelated = dict(row, display_title="trusted-train-99")
        pages = Mock(side_effect=[{"workflow_runs":[unrelated] * 100}, {"workflow_runs":[row]},
                                  {"jobs":[dict(name=receipt, status="completed", conclusion="success")]}])
        self.assertTrue(train_metadata_check_passed("o/r",branch,train,changed,pages))
        self.assertIn("page=2", pages.call_args_list[1].args[0][-1])
        for difference in (dict(created_at="2026-12-04T17:07:04Z"),dict(conclusion="failure"),dict(status="in_progress"),
                           dict(event="pull_request"),dict(path=".github/workflows/other.yml"),
                           dict(head_repository={"full_name":"other/r"}),dict(display_title="trusted-train-12")):
            with self.subTest(difference=difference):
                self.assertFalse(passed(dict(row,**difference)))
        self.assertFalse(passed(row,dict(row,id=50,run_number=10,conclusion="failure")))
        self.assertFalse(passed(row,dict(row,run_attempt=2,status="in_progress")))
        self.assertTrue(passed(dict(row,id=63,run_number=8,conclusion="failure"),row))
        self.assertFalse(passed())
        for component in ("base","head","body"):
            self.assertFalse(passed(row,job=receipt.replace(train[component],"0"*len(train[component]))))

    def test_hosted_metadata_selects_the_registered_train_and_checks_the_recorded_heads(self):
        tool = runpy.run_path(str(Path(__file__).resolve().parents[2]/"kit/scripts/pr-metadata.py"))
        validate = tool["validate"]
        head, base, member = "a"*40, "b"*40, "c"*40
        branch = "train/2026-12-04-1330"
        record = dict(train=branch, head=head, base=base, included=[dict(pr=7,head=member,issue=8)])
        meta = dict(schemaVersion=1,train=branch,prs=[dict(pr=7,head=member,issue=8)],agents=[],retained={},totals={})
        def body():
            return tool["render"]("train-record v1",record)+"\n"+tool["render"]("train-metadata:",meta)
        pr = dict(number=9,headRefName=branch,baseRefName="main",headRefOid=head,headRepository={"nameWithOwner":"o/r"},body=body())
        native = Mock(return_value=(copy.deepcopy(meta),pr["body"],[]))
        with patch.dict(validate.__globals__,train_description=native, changed_paths=Mock(return_value=set()),
                        verify_hosted_principal=Mock()):
            def result(**changes):
                return validate("o/r",dict(pr,**changes),"main",{},
                                {"trainPrefix":"train/","riskRules":[],"security":{"principalMinLevel":"R2"}})[0]
            self.assertEqual(result(),0)
            self.assertEqual(result(headRefName="task/7"),1)
            self.assertEqual(result(headRepository={"nameWithOwner":"fork/r"}),1)
            self.assertEqual(result(headRefOid=member),1)
            meta["prs"][0]["head"]=base
            self.assertEqual(result(body=body()),1)

    def test_verified_description_is_written_once_and_each_later_step_uses_its_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            head,base = "a"*40,"b"*40
            branch = "train/fixture"
            hosted = dict(branch=branch,train=dict(pr=17,head=head,base=base,body="0"*64,merge=None))
            binding = dict(slug="o/r")
            state = {"actions":{}}
            intent = dict(publication=dict(pr=17,branch=branch,head=head,promotion=True),body="1"*64,metadata="m",title="title")
            packet = dict(pr=17,head=head,branch=branch,body=intent["body"],
                          report=dict(exit=0,claims=[],manual=[],counts=dict(VERIFIED=0,FAILED=0,UNVERIFIABLE=0)))
            seen = Mock(side_effect=lambda *_:copy.deepcopy(hosted))
            def writer(*_):
                hosted["train"]["body"]=intent["body"]
                return intent["body"]
            def merge(binding,obs,prep,storage,lock):
                self.assertEqual(json.loads(read_plan(storage,prep["verifiedProvenance"])),packet)
                hosted["train"]["merge"]="d"*40
                return dict(verified_merge="d"*40,left=[],verified_tasks=[])
            send = Mock(side_effect=writer)
            fence = Mock()
            assess = Mock()
            prep = dict(next="verify-promotion-provenance")
            for _ in range(4):
                obs,prep,receipt = finish(binding,copy.deepcopy(hosted),"slot",prep,state,storage,3,Mock(return_value=dict(included=[])),seen,
                     fence,assess,describe=Mock(return_value=intent),write=send,merge=merge,
                     measure=Mock(return_value=packet))
            self.assertIsNone(prep)
            self.assertEqual(receipt["verified_merge"],obs["train"]["merge"])
            send.assert_called_once()
            assess.assert_not_called()
            self.assertEqual(fence.call_count,2)

    def test_each_unfinished_merge_or_unverified_readback_keeps_the_train_from_being_reported_merged(self):
        from kit.runtime.promotion_record import TrainRejected
        from kit.runtime.pull_review import ReviewEvidenceChanged
        head,base = "a"*40,"b"*40
        train = dict(pr=17,head=head,base=base,body="1"*64,merge=None)
        hosted = dict(branch="train/x",train=train)
        landed = dict(branch="train/x",train=dict(train,merge="d"*40))
        done = dict(verified_merge="d"*40,left=[],verified_tasks=[])
        record = Mock(return_value=dict(included=[dict(pr=3)]))
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            def step(next_step,*,observe=None,**injected):
                return finish({},copy.deepcopy(hosted),"slot",dict(next=next_step,publication={},metadata="m",provenance="p"*64,descriptionIntent=dict(publication={},metadata="m")),
                              {},storage,3,record,observe or Mock(return_value=copy.deepcopy(landed)),Mock(),Mock(),**injected)
            merge = lambda binding,obs,prep,storage,lock:done
            with patch("kit.runtime.promotion_finish.waiting") as said:
                _,pending,result = step("merge-verified-train",member_checks=Mock(return_value=None),merge=Mock())
            self.assertIn("member pull request",said.call_args.args[0])
            self.assertEqual((pending["next"],result),("merge-verified-train",None))
            failed = {"3":dict(pr=3)}
            _,dropped,_ = step("merge-verified-train",member_checks=Mock(return_value=failed),merge=Mock())
            self.assertEqual((dropped["next"],dropped["failedMembers"]),("drop-failed-member-checks",failed))
            _,rejected,_ = step("merge-verified-train",member_checks=Mock(return_value={}),
                                merge=Mock(side_effect=TrainRejected("train conflicts")))
            self.assertEqual(rejected["next"],"reject-train")
            self.assertEqual(json.loads(read_plan(storage,rejected["rejection"]))["reason"],"train conflicts")
            _,waiting,result = step("merge-verified-train",member_checks=Mock(return_value={}),merge=Mock(return_value=None))
            self.assertEqual((waiting["next"],result),("merge-verified-train",None))
            observation,candidate,result = step("merge-verified-train",member_checks=Mock(return_value={}),merge=merge)
            self.assertEqual((candidate,result,observation["train"]["merge"]),(None,done,"d"*40))
            for name,change in (("branch",dict(branch="other")),("head",dict(train=dict(landed["train"],head="c"*40))),
                                ("merge",dict(train=dict(landed["train"],merge="e"*40))),("left",None),("tasks",None),
                                ("no train",dict(train=None))):
                outcome = dict(done,left=[1]) if name=="left" else dict(done,verified_tasks=None) if name=="tasks" else done
                with self.subTest(name),self.assertRaisesRegex(Refused,"readback is incomplete"):
                    step("merge-verified-train",member_checks=Mock(return_value={}),merge=Mock(return_value=outcome),
                         observe=Mock(return_value=dict(landed,**(change or {}))))
            for name in ("reconcile-promotion-provenance-limit","correct-train-description"):
                with self.subTest(name):
                    _,rejection,_ = step(name)
                    self.assertEqual((rejection["next"],rejection["rejection"]),("reject-train","p"*64))
            with self.assertRaisesRegex(Refused,"unknown final promotion stage"):
                step("mystery")
            for name,stage in STAGES.items():
                with self.subTest(name),patch.dict(STAGES,{name:Mock(return_value="done")}):
                    self.assertEqual(step(name),"done")
            packet = dict(body="2"*64,report=dict(exit=0,manual=[]))
            with self.assertRaisesRegex(ReviewEvidenceChanged,"body changed during its provenance check"):
                step("review-train-provenance",measure=Mock(return_value=packet))
            _,verified,_ = step("review-train-provenance",measure=Mock(return_value=dict(packet,body=train["body"])))
            self.assertEqual((verified["next"],verified["provenanceReport"]),("merge-verified-train",dict(body=train["body"])))
            _,bad,_ = step("review-train-provenance",measure=Mock(return_value=dict(packet,body=train["body"],report=dict(exit=2,manual=[]))))
            self.assertEqual(bad["next"],"reject-train")
            with self.assertRaisesRegex(ReviewEvidenceChanged,"differs from its writer's readback"):
                step("publish-final-description",write=Mock(return_value="x"*64),
                     observe=Mock(return_value=dict(landed,train=dict(train,body="y"*64))))

    def test_final_record_uses_measured_timing_and_named_baseline_bugs(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            head,base="a"*40,"b"*40
            entry = dict(pr=3,issue=8,head=head,added_at="now",added_by_run="build",exemption=None,resolutions=[])
            record = dict(train="train/test",head=head,base=base,runs=[],matrix=None,dropped=[],included=[entry])
            block = json.dumps(dict(prs=[dict(pr=3,head=head)]))
            body = "Owner preamble\n## Included PRs\n\nold\n<!-- train-metadata:\n"+block+"\n-->\n"
            repo = {"full_name":"o/r"}
            pr = dict(number=17,state="open",draft=True,title="draft",body=body,base=dict(repo=repo,ref="main"),
                      head=dict(repo=repo,ref="train/test",sha=head))
            binding = dict(slug="o/r",branch="main",root=tmp,project=dict(train=dict(branchPrefix="train/")))
            train = dict(pr=17,head=head,base=base,body=hashlib.sha256(body.encode()).hexdigest())
            lines = ["# QA matrix evidence","",f"PR 17 at head {head}.",f"Matrix from base {base}.","## unit",
                     "- Command: test unit","- Exit: 19","- Result: FAIL","- Output: unit.log","## Row timing",
                     "| unit | 2026-12-01T12:00:00+00:00 | 2026-12-01T12:00:03+00:00 | 0 | 0.05 | FAIL |"]
            def save(value):
                return save_bytes(storage,canonical(value))
            files = {"evidence.md":save_bytes(storage,"\n".join(lines).encode()),"unit.log":save_bytes(storage,b"failed test")}
            rows = {"unit":"FAIL"}
            matrix = save(dict(pr=17,head=head,base=base,rows=rows,files=files))
            compared = save(dict(trainFailures=False,rows=[dict(id="unit",verdict="BASELINE",tests=["test_label"])]))
            prep = dict(rows=["unit"],matrix=dict(evidence=matrix,rows=rows),baseline=dict(evidence=compared),
                        bugs=save(dict(verified=True,bugs={"test_label":86})))
            obs = dict(train=train,branch="train/test")
            get = Mock(return_value=pr)
            intent = final_description(binding,obs,prep,storage,record,read=get)
            saved = json.loads(read_plan(storage,intent["publication"]["record"]))
            self.assertEqual((saved["matrix"][0]["result"],saved["matrix"][0]["note"],saved["matrix"][0]["seconds"]),
                             ("BASELINE","#86",3))
            def update(argv,**kwargs):
                pr.update(json.loads(kwargs["input"]))
                return Mock(returncode=0)
            edit = Mock(side_effect=update)
            for _ in range(2):
                publish_final_description(binding,intent,storage,3,read=get,run=edit)
            edit.assert_called_once()
            self.assertTrue(pr["body"].startswith("Owner preamble"))
            self.assertIn("<!-- train-metadata:",pr["body"])
            self.assertEqual(pr["title"],"[train] test: 1 PRs")
