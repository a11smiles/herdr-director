import hashlib
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.migration_completion import advance_migrations, complete_existing
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class MigrationCompletionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.head = "a"*40
        self.config = dict(branch="main", slug="r", project=dict(tracker=dict(openStatuses=["In Progress"],
                           completion=dict(status="Complete", finished=["Complete","Ready","Merged","Done"]))))
        self.task = dict(issue=7, base="b"*40, criteria=[dict(number=1,ticked=True,text="one")],criterionProblems=[],
                         qaRecords={"1":dict(evidence=self.head+" verified")})
        self.pr = dict(head=self.head, pr=8, state="OPEN", base="main", pendingChecks=[], unresolved=[],
                       reviewedHead=True, mergeable="MERGEABLE")
        self.pull = dict(self.pr, planGate=dict(approved=True,scope=True,conforms=True),
                         delivery=dict(self.pr,base=self.task["base"],criteria=1,criterionProblems=[],missingQa=[],
                                       qaWithoutExactHead=[],qaSnapshot=hashlib.sha256(canonical(self.task)).hexdigest()))
        self.packet = dict(task=self.task,pull=self.pr,metadata=dict(current=True,valid=True,
                           evidence=dict(risk=dict(intermediate=dict(verdict="passed")))),qaGate=dict(required=True,passed=True),
                           exemptions=dict(required=False),trunk=dict(required=False),provenance=dict(exit=0))
        self.current = "In Progress"
        def write(_,issue,status,pr,head,fence):
            fence()
            self.assertEqual((issue,pr,head),(7,8,self.head))
            self.current=status
        self.writer=Mock(side_effect=write)

    def advance(self):
        return complete_existing(self.config,7,self.pull,self.root/"evidence",Mock(), measure=lambda *_:self.packet,
                inspect=lambda *_,**kw:self.pr, evidence=lambda *_:self.task, status=lambda *_:self.current,
                write=self.writer,checkout=nullcontext)

    def test_original_handoff_uses_normal_gates_and_recovers_completed_write_on_restart(self):
        self.assertEqual(self.advance()["next"],"complete")
        self.assertEqual(self.advance()["status"],"Complete")
        self.writer.assert_called_once()
        self.packet["pull"]=dict(self.pr,unresolved=[dict(thread="new")])
        self.assertEqual(self.advance()["failed"],["threads"])
        self.writer.assert_called_once()

    def test_failed_ci_after_qa_keeps_the_existing_task_out_of_complete(self):
        self.pr["checkRollup"] = "FAILURE"
        result = self.advance()
        self.assertEqual(result["next"], "resolve-existing-pr-gates")
        self.assertIn("checks", result["failed"])
        self.writer.assert_not_called()

    def test_changed_written_criteria_or_unverified_existing_qa_cannot_be_imported(self):
        self.task["criteria"][0]["text"]="changed"
        with self.assertRaisesRegex(Refused,"another revision"):
            self.advance()
        self.task["criteria"][0]["text"]="one"
        self.packet["qaGate"]=dict(required=False)
        self.assertIn("original-qa",self.advance()["failed"])
        self.writer.assert_not_called()
        self.pull["signedQa"]=dict(issue=7,pr=8,head=self.head,criteria=["one"],receipt="r",assessment="a")
        self.packet["metadata"]["current"]=False
        from unittest.mock import patch
        with patch("kit.runtime.pull_review.refresh_attribution",side_effect=lambda *_:self.packet["metadata"].update(current=True)) as repair:
            self.assertEqual(self.advance()["next"],"complete")
        repair.assert_called_once_with(self.config,8,self.head)

    def test_broker_keeps_completion_receipt_without_new_actors_or_repeat_verification(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m",terminal="director")
        witness=self.root/"head"
        digest=save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7,pulls=[self.pull]))))
        store.state["migrationInventory"]={"7":dict(pr=8,head=self.head,verifyCompletion=True,evidence=digest)}
        complete=Mock(side_effect=lambda binding,issue,pull,archive,fence:(fence(),self.advance())[1])
        for _ in range(2):
            advance_migrations(dict(machine="m",witness=str(witness)),store,self.config,store.read()[1],lambda:True,complete=complete)
        self.assertEqual(store.state["migrationInventory"]["7"]["completionCheck"]["status"],"Complete")
        self.assertFalse(store.state["actions"])
        complete.assert_called_once()

    def test_unavailable_open_pr_does_not_prevent_another_adopted_task_from_completing(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m",terminal="director")
        witness=self.root/"head"
        entries={}
        for issue,status in ((7,"CLOSED"),(8,"OPEN")):
            pull=dict(self.pull,pr=issue+1,state=status)
            snapshot=dict(inventory=dict(issue=issue,pulls=[pull]))
            digest=save_bytes(witness.with_suffix(".scope-evidence"),canonical(snapshot))
            entries[str(issue)]=dict(pr=issue+1,head=self.head,verifyCompletion=True,evidence=digest)
        store.state["migrationInventory"]=entries
        complete=Mock(return_value=dict(next="complete"))
        advance_migrations(dict(machine="m",witness=str(witness)),store,self.config,store.read()[1],lambda:True,complete=complete)
        results=store.state["migrationInventory"]
        self.assertNotIn("completionCheck",results["7"])
        self.assertEqual(results["8"]["completionCheck"],dict(next="complete"))
        self.assertEqual([c.args[1] for c in complete.call_args_list],[8])
