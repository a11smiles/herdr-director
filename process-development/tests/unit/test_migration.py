import unittest
from unittest.mock import Mock,patch
import hashlib
import json
from pathlib import Path
import tempfile
from kit.runtime.migration import recover_remaining, inspect_existing_task, legacy_plan, existing_delivery, Refused


class MigrationTests(unittest.TestCase):
    def test_post_qa_inventory_measures_the_native_plan_gate_for_a_returning_managed_pr(self):
        pull=dict(state="OPEN",pr=8,head="a"*40,base="main",baseRepository="o/r",headRepository="o/r")
        settings=dict(scripts={"planRecord":"@process"},review={"codeReviewer":"codex"})
        binding=dict(slug="o/r",branch="main",project=settings)
        gate=dict(approved=True,scope=True,conforms=True)
        with patch("kit.runtime.migration.linked_pull_inventory",side_effect=lambda *a,**kw:dict(project="o/r",pulls=[dict(pull)])), \
                patch("kit.runtime.migration.existing_delivery",return_value={"missingQa":[]}), \
                patch("kit.runtime.migration.inspect_plan_records",return_value=[{"path":"native"}]) as records, \
                patch("kit.runtime.migration.existing_plan_gate",return_value=gate) as verify:
            current=inspect_existing_task(binding,7)["pulls"][0]
            self.assertEqual(current.get("planGate"),gate)
            records.assert_called_once()
            verify.assert_called_once()
            settings["legacyPlanDirectories"]=[]
            self.assertNotIn("planGate",inspect_existing_task(binding,7)["pulls"][0])
            self.assertEqual(records.call_count,1)

    def test_returning_repair_reads_its_committed_native_plan_without_legacy_migration(self):
        from kit.runtime.migration import inspect_plan_records
        from kit.runtime.train_source import git
        with tempfile.TemporaryDirectory() as folder:
            repo=Path(folder)
            git(repo,"init","-qb","work")
            path=repo/".process-records/plans/issue-7-task.json"
            path.parent.mkdir(parents=True)
            text="Change model.md"
            digest=hashlib.sha256(text.encode()).hexdigest()
            reviewer=dict(at="date",reviewer="codex",reviewerVersion="v1")
            record=dict(schema=1,issue=7,branch="work",approved=dict(reviewer,version=1,sha256=digest),
                        versions=[dict(version=1,text=text,sha256=digest,reviews=[dict(reviewer,result="approved")])])
            path.write_text(json.dumps(record))
            legacy=repo/".process/plans"/path.name
            legacy.parent.mkdir(parents=True)
            legacy.write_text("Unrelated legacy data")
            git(repo,"add",".")
            git(repo,"-c","user.name=Test","-c","user.email=test@localhost","commit","-qm","Approved native plan")
            pull=dict(head=git(repo,"rev-parse","HEAD"),branch="work")
            path.write_text("Uncommitted replacement")
            records=inspect_plan_records(dict(root=folder,project={}),pull,7)
            self.assertEqual([(r["path"],r["storedApproval"]) for r in records],
                             [(path.relative_to(repo).as_posix(),dict(version=1,sha256=digest))])

    def test_existing_draft_reports_each_missing_piece_of_qa_without_assuming_a_development_gap(self):
        head = "a"*40
        criteria = [dict(number=i,ticked=i!=3) for i in range(1,4)]
        task = dict(base="b"*40,criteria=criteria,qaRecords={"1":dict(evidence=head+" passed"),"2":dict(evidence="old proof")},
                    criterionProblems=["criterion 3 not ticked"])
        pull = dict(state="OPEN",base="main",draft=True,reviewedHead=True,mergeable="MERGEABLE",
                    checkRollup="FAILURE",pendingChecks=[],unresolved=[dict(thread="T")])
        with patch("kit.runtime.migration.task_evidence",return_value=task), \
                patch("kit.runtime.migration.inspect_pull",return_value=pull):
            def measure():
                return existing_delivery(dict(branch="main"),7,dict(pr=8,head=head,draft=True))
            result = measure()
            self.assertEqual((result["missingQa"],result["qaWithoutExactHead"]), ([3],[2]))
            self.assertEqual(result["unresolved"],[dict(thread="T")])
            self.assertEqual(result["checkRollup"],"FAILURE")
            pull["state"]="MERGED"
            with self.assertRaisesRegex(Refused,"changed"):
                measure()
    def test_previous_approval_does_not_reset_turns_spent_after_approval(self):
        text="Historical plan"
        digest=hashlib.sha256(text.encode()).hexdigest()
        review=dict(result="approved",reviewer="codex",at="2026-01-01",reviewerVersion="v1")
        versions=[dict(version=n,text=text,sha256=digest,reviews=[dict(review,result="approved" if n==3 else "rejected")])
                  for n in range(1,7)]
        approved=dict(version=3,sha256=digest,reviewer="codex",at="2026-01-01",reviewerVersion="v1")
        record=dict(schema=1,issue=7,branch="work",versions=versions,approved=approved,
                    conformance=[dict(result="deviates") for _ in range(12)])
        actual=legacy_plan(record,7,"work")
        self.assertEqual(actual["minimumSpent"],dict(plan=6,conformance=12))
        self.assertEqual(actual["exhausted"],["plan","conformance"])
        self.assertEqual(actual["storedApproval"]["version"],3)
        self.assertEqual(actual["planHistory"]["changedRevisions"],0)
        self.assertEqual(actual["planHistory"]["turns"],6)
        with self.assertRaises(Refused):
            legacy_plan(record,8,"work")
        versions[2]["text"]="Different content"
        with self.assertRaises(Refused):
            legacy_plan(record,7,"work")

    def test_revision_history_excludes_the_initial_plan_and_replays_but_preserves_every_spent_turn(self):
        versions=[]
        for n,(text,results) in enumerate([("first",["rejected"]),("second",["rejected","rejected"]),
                                            ("first",["rejected"]),("third",["unavailable"]),("fourth",["rejected"])],1):
            digest=hashlib.sha256(text.encode()).hexdigest()
            versions.append(dict(version=n,text=text,sha256=digest,reviews=[
                dict(result=r,at="date",reviewer="codex",text=f"{text} finding") for r in results]))
        result=legacy_plan(dict(schema=1,issue=7,branch="work",versions=versions),7,"work")
        observed=result["planHistory"]
        self.assertEqual((observed["turns"],observed["changedRevisions"]),(6,2))
        self.assertEqual(observed["latest"]["feedback"],"fourth finding")
        self.assertEqual(observed["latest"]["candidate"],versions[-1]["sha256"])
        self.assertIn("plan",result["exhausted"])

    def test_multiple_pages_preserve_existing_draft_even_with_a_previous_closed_pr(self):
        binding=dict(slug="o/r",branch="main")
        def page(n,state,more):
            pr=dict(number=n,state=state,isDraft=state=="OPEN",headRefOid="a"*40,headRefName="work",
                    baseRefName="main",headRepository=dict(nameWithOwner="o/r"),baseRepository=dict(nameWithOwner="o/r"),
                    mergeCommit=None)
            task=dict(id="node",issueType=dict(name="Task"),state="OPEN",number=7,closedByPullRequestsReferences=dict(
                totalCount=2,nodes=[pr],pageInfo=dict(hasNextPage=more,endCursor="after" if more else None)))
            return dict(data=dict(repository=dict(nameWithOwner="o/r",defaultBranchRef=dict(name="main"),issue=task)))
        def check(first,second):
            read=Mock(side_effect=[first,second])
            result=inspect_existing_task(binding,7,read=read)
            self.assertIn("cursor=after",read.call_args.args[0])
            return result
        older=page(9,"CLOSED",True)
        latest=page(13,"OPEN",False)
        actual=check(older,latest)
        self.assertEqual(actual["next"],"resume-existing-pr")
        self.assertTrue(actual["pulls"][1]["draft"])
        self.assertEqual(check(page(9,"OPEN",True),latest)["next"],"reconcile-existing-task-history")
        with self.assertRaises(Refused):
            check(page(13,"OPEN",True),latest)

    def test_deduplicate_receipts_and_do_not_reset_stops(self):
        self.assertEqual(
            recover_remaining("qa", ["a", "a", "b"], known_complete=True), 3
        )
        self.assertEqual(recover_remaining("qa", [], known_complete=False), 0)
        self.assertEqual(
            recover_remaining("qa", [], known_complete=True, prior_stop=True), 0
        )
        self.assertEqual(
            recover_remaining("plan", list("abcdefgh"), known_complete=True), 0
        )

    def test_invalid_history(self):
        with self.assertRaises(Refused):
            recover_remaining("QA2", [], known_complete=True)
        with self.assertRaises(Refused):
            recover_remaining("qa", [None], known_complete=True)
