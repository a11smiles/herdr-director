import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from kit.runtime.pull_review import ReviewTargetChanged
from kit.runtime.reviewer_launch import publish_existing_qa


from launched import past_interpreter  # noqa: E402


class AdoptedQAPublicationTests(unittest.TestCase):
    @patch("kit.runtime.task_completion.write_qa")
    def test_rejected_current_head_can_refresh_migration_without_writing_passing_qa(self,publish):
        self.task_evidence.return_value={"criteria":[{"text":"Show team IDs"}]}
        self.action["disposition"]="revision-required"
        self.assertEqual(publish_existing_qa(self.cfg,self.action),self.binding)
        publish.assert_not_called()

    def setUp(self):
        self.cfg = {"worktree": "/checkout"}
        self.action = dict(issue=413, existingPr=440, inputHead="a"*40, criteria=["Show team IDs"])
        self.binding = {"slug": "owner/project"}
        for name in ("project_binding", "task_evidence"):
            target = patch("kit.runtime.reviewer_launch." + name)
            setattr(self, name, target.start())
            self.addCleanup(target.stop)
        self.project_binding.return_value = self.binding

    @patch("kit.runtime.task_completion.write_qa")
    def test_repaired_pr_cannot_receive_qa_signed_for_its_previous_commit(self, publish):
        self.task_evidence.side_effect = ReviewTargetChanged("PR head changed")
        publish_existing_qa(self.cfg, self.action)
        self.task_evidence.assert_called_once_with(self.binding, 413, 440, "a"*40)
        publish.assert_not_called()

    @patch("kit.runtime.task_completion.write_qa")
    def test_changed_acceptance_criterion_cannot_inherit_a_previous_approval(self, publish):
        self.task_evidence.return_value = {"criteria": [{"text": "Show verified team IDs"}]}
        publish_existing_qa(self.cfg, self.action)
        publish.assert_not_called()


class QALedgerWriterTests(unittest.TestCase):
    def test_approved_remeasured_qa_refreshes_the_selected_pr_without_spending_another_turn(self):
        from kit.runtime.reviewer_launch import refresh_adopted_qa
        from unittest.mock import Mock
        head="b"*40
        action=dict(issue=7,epoch=2,existingPr=9,inputHead=head)
        row=dict(issue=7,status="Not Ready",item="item")
        store=Mock()
        store.read.return_value=(None,dict(epoch=2,migrationInventory={"7":dict(pr=9,head=head,row=row)}))
        with patch("kit.runtime.scope_intake.register_selected") as refresh,patch("kit.runtime.task_completion.task_status",return_value="In Progress"):
            refresh_adopted_qa({},store,{},action,lambda:True)
            self.assertEqual(refresh.call_args.args[3]["issues"],[dict(row,status="In Progress")])
            self.assertEqual(refresh.call_args.kwargs["refresh_pr"],(7,9,head))
            action["inputHead"]="c"*40
            refresh_adopted_qa({},store,{},action,lambda:True)
            self.assertEqual(refresh.call_args.kwargs["refresh_pr"],(7,9,"c"*40))
            action["existingPr"]=10
            refresh_adopted_qa({},store,{},action,lambda:True)
            self.assertEqual(refresh.call_count,2)

    def test_ledger_receives_the_exact_signed_report_in_the_registered_project(self):
        from kit.runtime.task_completion import write_qa
        raw=b'{"head":"original bytes","criteria":[]}\n'
        def apply(argv,**options):
            argv=past_interpreter(argv)
            self.assertEqual(argv[1:3],["apply-qa","413"])
            self.assertEqual(argv[4:],["--by","qa-analyst"])
            self.assertEqual(Path(argv[3]).read_bytes(),raw)
            self.assertEqual(options["cwd"],"/project")
            self.assertEqual(options["env"]["PROCESS_PROJECT_ROOT"],"/project")
            return CompletedProcess(argv,0)
        with patch("kit.runtime.task_completion.subprocess.run",side_effect=apply):
            write_qa({"root":"/project"},413,raw)

    def test_failed_ledger_write_requires_readback_before_qa_is_published(self):
        from kit.runtime.task_completion import write_qa
        from kit.runtime.dispatch import Refused
        with patch("kit.runtime.task_completion.subprocess.run",return_value=CompletedProcess([],1)), \
             self.assertRaisesRegex(Refused,"QA ledger update needs readback"):
            write_qa({"root":"/project"},413,b"{}")

