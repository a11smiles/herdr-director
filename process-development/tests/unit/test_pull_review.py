import copy
import json
import os
import runpy
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.pull_review import inspect_pull,pending_checks,refresh_attribution,review_qa_gate,owner_review_dependencies,Refused


HEAD = "a"*40
BINDING = {"slug":"org/project","project":{"review":{"codeReviewer":"reviewer[bot]"}}}


from launched import past_interpreter  # noqa: E402


def page(ids, *, count=2, next_cursor=None):
    nodes = [dict(id=key,isResolved=key=="closed",path="sample.py",line=None,originalLine=7) for key in ids]
    pr = dict(id="pr1",number=8,state="OPEN",isDraft=False,baseRefName="trunk",headRefOid=HEAD,
              mergeable="UNKNOWN",updatedAt="2026-12-01",reviews=dict(nodes=[
                  dict(id="rev",submittedAt="2026-12-01",commit=dict(oid=HEAD))]),
              commits=dict(nodes=[dict(commit=dict(oid=HEAD,statusCheckRollup=dict(state="PENDING",contexts=dict(
                  totalCount=1,pageInfo=dict(hasNextPage=False),nodes=[{"__typename":"CheckRun","id":"q","name":"QA","status":"QUEUED"}]))))]),
              reviewThreads=dict(nodes=nodes,totalCount=count,
                                 pageInfo=dict(hasNextPage=bool(next_cursor),endCursor=next_cursor)))
    return {"data":{"repository":{"nameWithOwner":"org/project","pullRequest":pr}}}


class PullReviewTests(unittest.TestCase):
    def test_passing_task_qa_cannot_clear_failed_hosted_checks_on_its_published_pr(self):
        from kit.runtime.task_completion import completion_evidence
        state = {"tasks": {"7": {"qaReceipt": "approved", "publication": {"pr": 8, "head": HEAD}}}}
        inspect = Mock(return_value={"checkRollup": "FAILURE", "pendingChecks": [], "unresolved": []})
        result = completion_evidence({}, state, 7, status=lambda *_: "Complete", inspect=inspect)
        inspect.assert_called_once_with({}, 8, HEAD)
        self.assertEqual(result["validation"], "failed")
        self.assertFalse(result["checksVerified"])

    def test_unavailable_tracker_status_does_not_infer_completion_from_a_live_pr(self):
        from kit.runtime.task_completion import completion_evidence
        state = {"migrationInventory": {"7": {"pr": 8, "head": HEAD}}}
        inspect = Mock()
        result = completion_evidence({}, state, 7, status=Mock(side_effect=OSError), inspect=inspect)
        inspect.assert_not_called()
        self.assertEqual(result["reason"], "tracker status unavailable")
        self.assertFalse(result["checksVerified"])

    def test_complete_tracker_with_pending_rerun_passed_rerun_and_changed_head(self):
        from kit.runtime.pull_review import inspect_pull
        from kit.runtime.task_completion import completion_evidence
        state=dict(tasks={"7":dict(publication=dict(pr=8,head=HEAD),completionCheck=dict(next="complete",head=HEAD))})
        binding=dict(slug="org/project",branch="trunk",project=dict(review=dict(codeReviewer="copilot")))
        data=page([],count=0)
        pr=data["data"]["repository"]["pullRequest"]
        rollup=pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
        def attempt(num,status,conclusion):
            return dict(__typename="CheckRun",id="job-"+str(num),databaseId=num,checkSuite=dict(id="suite",workflowRun=dict(id="run")),
                        name="QA",status=status,conclusion=conclusion)
        current=attempt(3,"IN_PROGRESS",None)
        rollup["contexts"].update(totalCount=3,nodes=[current,attempt(1,"COMPLETED","FAILURE"),attempt(2,"QUEUED",None)])
        def report():
            return completion_evidence(binding,state,7,status=lambda *_:"Complete",
                                       inspect=lambda *args:inspect_pull(*args,read=lambda _:data))
        pending=report()
        self.assertEqual((pending["trackerStatus"],pending["validation"],pending["checksVerified"]),("Complete","pending",False))
        current.update(status="COMPLETED",conclusion="SUCCESS")
        rollup["state"]="SUCCESS"
        passed=report()
        self.assertEqual((passed["validation"],passed["pendingChecks"],passed["completionRecorded"]),("passed",[],True))
        pr["headRefOid"]="f"*40
        unknown=report()
        self.assertEqual((unknown["validation"],unknown["checksVerified"],unknown["reason"]),("unknown",False,"published head changed"))

    def test_billing_exception_requires_a_host_refusal_and_an_unstarted_job_on_the_reviewed_head(self):
        script = runpy.run_path(str(Path(__file__).resolve().parents[2]/"kit/scripts/qa-gate-check.py"))
        name = "Analyze (python)"
        check = dict(id=1,head_sha=HEAD,name=name,status="completed",conclusion="failure",
                     app=dict(slug="github-actions"),output=dict(annotations_count=1))
        batch = dict(total_count=1,check_runs=[check])
        annotation = dict(annotation_level="failure",message=script["BILLING_REFUSAL"])
        job = dict(id=1,head_sha=HEAD,steps=[],runner_id=0)
        def check_exemption():
            return script["billing_disabled"]("org/project",HEAD,{name},Mock(side_effect=[batch,[annotation],job]))
        self.assertEqual(check_exemption(),{name})
        job["steps"] = [dict(name="Analyze")]
        self.assertEqual(check_exemption(),set())
        job["steps"] = []
        annotation["message"] = "A scanning alert was found."
        self.assertEqual(check_exemption(),set())
        annotation["message"] = script["BILLING_REFUSAL"]
        check["app"]["slug"] = "unrelated"
        self.assertEqual(check_exemption(),set())
        check["head_sha"] = "f"*40
        with self.assertRaises(script["BadInput"]):
            check_exemption()

    def test_failed_rollup_still_records_a_pending_check_on_the_second_page(self):
        first = dict(state="FAILURE",contexts=dict(totalCount=2,pageInfo=dict(hasNextPage=True,endCursor="second"),
                     nodes=[dict(__typename="CheckRun",id="first",name="lint",status="COMPLETED",conclusion="FAILURE")]))
        last = dict(state="FAILURE",contexts=dict(totalCount=2,pageInfo=dict(hasNextPage=False),
                    nodes=[dict(__typename="StatusContext",id="next",context="database tests",state="PENDING")]))
        read = Mock(return_value=dict(data=dict(repository=dict(object=dict(oid=HEAD,statusCheckRollup=last)))))
        self.assertEqual(pending_checks(BINDING,HEAD,first,read),["database tests"])
        self.assertIn("checksAfter=second",read.call_args.args[0])
        last["contexts"]["nodes"].clear()
        with self.assertRaisesRegex(Refused,"inventory"):
            pending_checks(BINDING,HEAD,first,read)

    def test_only_confirmed_stale_attribution_writes_and_requires_same_head_readback(self):
        for codes,flags in (([0],["--check"]),([1,0,0],["--check","--write","--check"]),
                            ([3],["--check"]),([1,0,1],["--check","--write","--check"])):
            with self.subTest(codes=codes), patch("kit.runtime.pull_review.subprocess.run") as run:
                run.side_effect = [subprocess.CompletedProcess([],code,"","") for code in codes]
                if codes[-1]:
                    with self.assertRaises(Refused):
                        refresh_attribution({"root":"/fixture"},8,HEAD)
                else:
                    refresh_attribution({"root":"/fixture"},8,HEAD)
                self.assertEqual([past_interpreter(call.args[0])[1:] for call in run.call_args_list],
                                 [["8","--notes-only","--expected-head",HEAD,flag] for flag in flags])

    def test_pr_meta_diagnostic_uses_the_workflow_comment_across_pages(self):
        from kit.runtime.pull_review import metadata_comment
        marker="<!-- pr-metadata-validate -->\n"
        def comment(number,login,kind):
            return dict(id=number,body=marker+"details",user=dict(login=login,type=kind),updated_at="2026-12-01")
        genuine=comment(14,"github-actions[bot]","Bot")
        read=Mock(return_value=[[comment(12,"contributor","User")],[genuine]])
        self.assertEqual(metadata_comment({"slug":"a/b"},8,read=read),dict(id=14,body=genuine["body"]))
        self.assertIn("--paginate",read.call_args.args[0])
        read.return_value=[[comment(12,"contributor","User")]]
        self.assertIsNone(metadata_comment({"slug":"a/b"},8,read=read))

    def test_only_validator_confirmed_malformed_block_is_a_metadata_finding(self):
        from kit.runtime.pull_review import _read_metadata
        message="the pr-metadata block isn't JSON"
        for validator,expected in (("- "+message,True),("- unrelated",False)):
            with self.subTest(validator=validator),patch("kit.runtime.pull_review.subprocess.run") as run:
                run.side_effect=[subprocess.CompletedProcess([],0,json.dumps({"head":HEAD}),""),
                                 subprocess.CompletedProcess([],2,"","pr-metadata: "+message),
                                 subprocess.CompletedProcess([],1,validator,"")]
                if expected:
                    result=_read_metadata(dict(root="/fixture"),8,HEAD)
                    self.assertEqual((result["malformed"],result["valid"],result["current"]),(True,False,False))
                else:
                    with self.assertRaises(Refused):
                        _read_metadata(dict(root="/fixture"),8,HEAD)

    def test_delivery_considers_only_real_eligible_owner_review_edges(self):
        binding = dict(BINDING,project=dict(review={"queue":{"needsReviewStatus":"Needs Review"}}))
        def edge(number,kind,parent):
            return dict(id=str(number),number=number,state="OPEN",issueType=dict(name=kind),parent=dict(id=parent),
                        repository=dict(nameWithOwner=binding["slug"]),comments=dict(nodes=[]))
        edges = [edge(3,"Bug","P"),edge(4,"Task","elsewhere"),edge(5,"Task","P"),edge(6,"Question","P")]
        task = dict(id="T",number=8,issueType=dict(name="Task"),parent=dict(id="P"),blockedBy=dict(
            nodes=edges,totalCount=4,pageInfo=dict(hasNextPage=False)))
        read = Mock(return_value=dict(data=dict(repository=dict(nameWithOwner=binding["slug"],issue=task))))
        board = dict(items=[dict(node=str(i)) for i in (3,4,5)])
        with patch("kit.runtime.pull_review.status_queue",return_value=board):
            self.assertEqual(owner_review_dependencies(binding,8,read=read),[5])
    def test_reviewer_checks_exact_qa_head_and_preserves_findings(self):
        binding = dict(project=dict(gate=["G1"]),root="/private/sample")
        for code,passed in ((0,True),(1,False)):
            with self.subTest(exit_code=code):
                report="QA gate report"
                run=Mock(return_value=subprocess.CompletedProcess([],code,report,""))
                found=review_qa_gate(binding,8,HEAD,run=run)
                self.assertEqual(found,dict(required=True,passed=passed,report=report))
                launched = past_interpreter(run.call_args.args[0])
                self.assertEqual(launched[0].name,"qa-gate-check")
                self.assertEqual(launched[1:],["--expected-head",HEAD,"8","--no-delivery-check"])
                self.assertEqual(run.call_args.kwargs["cwd"],binding["root"])

    def test_complete_thread_inventory_keeps_pending_and_outdated_facts(self):
        read = Mock(side_effect=[page(["closed"],next_cursor="two"),page(["unresolved"])])
        result = inspect_pull(BINDING,8,HEAD,read=read)
        self.assertEqual(result["unresolved"],[dict(thread="unresolved",path="sample.py",line=7)])
        self.assertEqual((result["reviewedHead"],result["checkRollup"],result["mergeable"]),(True,"PENDING","UNKNOWN"))
        self.assertIn("after=two",read.call_args.args[0])
        self.assertIn("reviewer=reviewer[bot]",read.call_args.args[0])

    def test_partial_duplicate_and_moving_reads_cannot_finish(self):
        start = page(["closed"],next_cursor="next")
        changed = page(["open"])
        changed["data"]["repository"]["pullRequest"]["updatedAt"] = "later"
        moved = copy.deepcopy(changed)
        moved["data"]["repository"]["pullRequest"]["headRefOid"] = "b"*40
        for final in [changed, moved, page([]), page(["closed"]), page(["open"],next_cursor="next"),
                      dict(errors=[{"message":"partial"}])]:
            with self.subTest(final=final), self.assertRaises(Refused):
                inspect_pull(BINDING,8,HEAD,read=Mock(side_effect=[start,final]))

    def test_job_entry_reads_configured_reviewer_and_requires_same_head(self):
        bin_path = Path(__file__).resolve().parents[2]/"kit/bin/process-job"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            config = dict(BINDING["project"],repository=dict(slug=BINDING["slug"],defaultBranch="trunk"))
            (root/".process/project.json").write_text(json.dumps(config))
            data = page([],count=0)
            data["data"]["repository"]["pullRequest"]["reviews"]["nodes"][0]["commit"]["oid"] = "c"*40
            (root/"reply").write_text(json.dumps(data))
            gh = root/"gh"
            gh.write_text('#!/bin/sh\n[ "$1 $2" = "api graphql" ] || exit 3\ncat "$FIXTURE/reply"\n')
            gh.chmod(0o755)
            env = dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"],FIXTURE=tmp)
            cmd = [bin_path,"review","--project",tmp,"--pr","8","--head"]
            facts = json.loads(subprocess.check_output([*cmd,HEAD],env=env))
            self.assertFalse(facts["reviewedHead"])
            self.assertEqual(facts["threadCount"],0)
            self.assertNotEqual(subprocess.run([*cmd,"b"*40],env=env,capture_output=True).returncode,0)
