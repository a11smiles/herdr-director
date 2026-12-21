import contextlib
import io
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

    def test_ready_given_to_an_earlier_head_returns_to_complete_and_ready_on_this_head_stands(self):
        self.pull["readyGivenOn"]="c"*40
        self.current="Ready"
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(self.advance()["status"],"Complete")
        self.writer.assert_called_once()
        self.assertIn("PR #8 returned to Complete: Ready was given on "+"c"*12,said.getvalue())
        self.current="Ready"
        self.pull["readyGivenOn"]=None
        self.writer.reset_mock()
        self.assertEqual(self.advance()["status"],"Ready")
        self.writer.assert_not_called()

    def test_a_draft_with_every_other_gate_met_is_marked_ready_and_a_refused_write_carries_its_reason(self):
        self.packet["pull"] = dict(self.pr, draft=True)
        marked, fence = [], Mock()

        def run(ready):
            with contextlib.redirect_stderr(io.StringIO()) as said:
                result = complete_existing(self.config, 7, self.pull, self.root / "evidence", fence, measure=lambda *_: self.packet,
                                           inspect=lambda *_, **kw: self.pr, evidence=lambda *_: self.task,
                                           status=lambda *_: self.current, write=self.writer, checkout=nullcontext, ready=ready)
            return result, said.getvalue()
        result, said = run(lambda slug, pr: marked.append((slug, pr)))
        self.assertEqual((result["next"], result["failed"], result["markedReady"], marked),
                         ("resolve-existing-pr-gates", ["draft"], True, [("r", 8)]))
        self.assertIn("Task #7: PR #8 was a draft with every other delivery gate met", said)
        fence.assert_called()
        self.writer.assert_not_called()

        def refused(slug, pr):
            raise Refused("the pull request could not be marked ready for review: HTTP 403")
        result, _ = run(refused)
        self.assertEqual((result["failed"], result["problems"], "markedReady" in result),
                         (["draft"], ["the pull request could not be marked ready for review: HTTP 403"], False))
        self.packet["pull"] = dict(self.pr, draft=True, unresolved=[dict(thread="new")])
        result, _ = run(lambda slug, pr: marked.append((slug, pr)))
        self.assertEqual((result["failed"], len(marked)), (["threads", "draft"], 1), "another failed gate comes first")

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

    def test_a_ready_pr_whose_head_moved_is_measured_again_for_its_return_and_one_reviewed_on_its_head_is_left(self):
        witness=self.root/"head"
        digest=save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7,pulls=[self.pull]))))
        def run(approved):
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="director")
            store.state["actions"]={"r":dict(head=approved,disposition="approved")} if approved else {}
            store.state["stages"]={"7/delivery-review":["r"]} if approved else {}
            store.state["migrationInventory"]={"7":dict(pr=8,head=self.head,verifyCompletion=True,evidence=digest,completionSource=digest,
                completionCheck=dict(next="complete",head=self.head,status="Ready",pr=8))}
            seen=[]
            complete=Mock(side_effect=lambda binding,issue,pull,archive,fence:seen.append(pull["readyGivenOn"]) or dict(next="complete",pr=8,head=self.head,status="Complete"))
            advance_migrations(dict(machine="m",witness=str(witness)),store,self.config,store.read()[1],lambda:True,complete=complete)
            return seen
        self.assertEqual(run("c"*40),["c"*40])
        self.assertEqual(run(self.head),[])
        self.assertEqual(run(None),[])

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

    def test_delivery_check_refusal_or_unconfirmed_readback_never_reports_complete(self):
        from kit.runtime.task_completion import DeliveryCheckFailed
        self.writer.side_effect = DeliveryCheckFailed(["lint"])
        result = self.advance()
        self.assertEqual((result["next"], result["failed"], result["problems"]), ("resolve-existing-pr-gates", ["delivery-check"], ["lint"]))
        self.assertEqual(self.current, "In Progress")
        self.writer.side_effect = lambda *_: None
        with self.assertRaisesRegex(Refused, "readback"):
            self.advance()

    def _adopt(self, qa_actions, tracker_conflicts=0):
        store = MemoryStore()
        store.state["owner"] = dict(machine="m", terminal="director")
        witness = self.root / "head"
        digest = save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7, pulls=[self.pull]))))
        store.state["migrationInventory"] = {"7": dict(pr=8, head=self.head, verifyCompletion=True, evidence=digest)}
        store.state["stages"]["7/qa"] = list(qa_actions)
        store.state["actions"] = {k: v for k, v in qa_actions.items()}
        seen = []
        complete = Mock(side_effect=lambda b, i, pull, a, fence: (seen.append(dict(pull)), dict(next="complete"))[1])
        advance_migrations(dict(machine="m", witness=str(witness)), store, self.config, store.read()[1], lambda: True, complete=complete)
        return store, seen[0]

    def test_only_the_latest_settled_approved_qa_for_the_same_head_is_carried_into_completion(self):
        approved = dict(id="q1", existingPr=8, inputHead=self.head, status="settled", disposition="approved",
                        assessment="a", criteria=["one"])
        other = dict(approved, id="q2", inputHead="c"*40, disposition="revision-required")
        _, pull = self._adopt({"q1": approved, "q2": other})
        self.assertEqual(pull["signedQa"], dict(issue=7, pr=8, head=self.head, criteria=["one"], receipt="q1", assessment="a"))
        _, pull = self._adopt({"q1": dict(approved, disposition="revision-required")})
        self.assertNotIn("signedQa", pull)

    def test_a_completion_receipt_is_retried_after_a_journal_conflict_but_abandoned_when_ownership_is_lost(self):
        from kit.runtime.journal import Conflict
        store = MemoryStore()
        store.state["owner"] = dict(machine="m", terminal="director")
        witness = self.root / "head"
        digest = save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7, pulls=[self.pull]))))
        store.state["migrationInventory"] = {"7": dict(pr=8, head=self.head, verifyCompletion=True, evidence=digest)}
        real = store.append
        calls = []
        def flaky(base, state):
            calls.append(base)
            if len(calls) == 1:
                raise Conflict()
            return real(store.tip, state)
        store.append = flaky
        run = lambda enabled: advance_migrations(dict(machine="m", witness=str(witness)), store, self.config,
                                                  store.read()[1], enabled, complete=Mock(return_value=dict(next="complete")))
        run(lambda: True)
        self.assertEqual(len(calls), 2)
        self.assertEqual(store.state["migrationInventory"]["7"]["completionCheck"], dict(next="complete"))
        del store.state["migrationInventory"]["7"]["completionCheck"]
        del store.state["migrationInventory"]["7"]["completionSource"]
        flips = iter([True, False])
        run(lambda: next(flips))
        self.assertNotIn("completionCheck", store.state["migrationInventory"]["7"])
