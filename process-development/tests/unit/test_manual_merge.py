import unittest
from unittest.mock import Mock, patch
from kit.runtime.manual_merge import inspect_manual_merge, import_landed_task, Refused
from kit.runtime.workflow import begin_task
from kit.runtime.dispatch import reserve


class ManualMergeTests(unittest.TestCase):
    head,merge,tip = ("a"*40,"b"*40,"c"*40)
    config = dict(slug="example/repo",branch="trunk")

    def page(self, issue, slug, next_page=None):
        node = dict(id=f"I{issue}",number=issue,issueType=dict(name="Task"),repository=dict(nameWithOwner=slug))
        items = dict(totalCount=2,nodes=[node],pageInfo=dict(hasNextPage=bool(next_page),endCursor=next_page))
        pr = dict(number=7,merged=True,baseRefName="trunk",headRefOid=self.head,
                  mergeCommit=dict(oid=self.merge),closingIssuesReferences=items)
        return dict(data=dict(repository=dict(nameWithOwner="example/repo",pullRequest=pr,
                    defaultBranchRef=dict(name="trunk",target=dict(oid=self.tip)))))

    def test_requires_both_commits_and_reads_all_linked_tasks(self):
        reads = [self.page(31,"another/repo","a"),self.page(82,"example/repo"),
                 dict(status="ahead",base=self.head,common=self.head),dict(status="ahead",base=self.merge,common=self.merge)]
        result = inspect_manual_merge(self.config,7,self.head,read=Mock(side_effect=reads))
        self.assertEqual(result["tasks"],[dict(issue=82,node="I82")])
        for index in [2,3]:
            altered = reads.copy()
            altered[index] = dict(reads[index],status="diverged",common="0"*40)
            with self.subTest(index=index),self.assertRaisesRegex(Refused,"ancestry"):
                inspect_manual_merge(self.config,7,self.head,read=Mock(side_effect=altered))
        with self.assertRaisesRegex(Refused,"count"):
            inspect_manual_merge(self.config,7,self.head,read=Mock(return_value=reads[1]))

    def test_open_pr_or_wrong_head_never_reaches_ancestry_check(self):
        for change in [dict(merged=False),dict(headRefOid="e"*40)]:
            page = self.page(1,"example/repo")
            page["data"]["repository"]["pullRequest"].update(change)
            read = Mock(return_value=page)
            with self.assertRaises(Refused):
                inspect_manual_merge(self.config,7,self.head,read=read)
            read.assert_called_once()

    def test_import_requires_terminal_board_status_and_blocks_fresh_work_after_restart(self):
        config = dict(self.config,project=dict(tracker=dict(doneStatus="Done"),train=dict(mergedStatus="Merged")))
        proof = dict(tasks=[dict(issue=82,node="I82")],merge=self.merge,branch="trunk",tip=self.tip)
        state = dict(owner=dict(machine="mac"),project=config["slug"],epoch=2,actions={})
        store = Mock()
        store.read.return_value = ("revision",state)
        row = dict(id="item",content=dict(id="I82"),status=dict(name="Planned"))
        with patch("kit.runtime.manual_merge.inspect_manual_merge",return_value=proof), patch(
                "kit.runtime.manual_merge.project_items",return_value=("board",2,[row],None)):
            with self.assertRaisesRegex(Refused,"tracker status"):
                import_landed_task(store,"mac",config,82,7,self.head)
            store.append.assert_not_called()
            row["status"]["name"] = "Done"
            state["actions"]["review"] = dict(issue=82,status="reserved")
            with self.assertRaisesRegex(Refused,"active worker"):
                import_landed_task(store,"mac",config,82,7,self.head)
            state["actions"]["review"]["status"] = "settled"
            receipt = import_landed_task(store,"mac",config,82,7,self.head)
            self.assertEqual(receipt["status"],"Done")
            self.assertEqual(import_landed_task(store,"mac",config,82,7,self.head),receipt)
            store.append.assert_called_once_with("revision",state)
        with self.assertRaisesRegex(Refused,"already landed"):
            begin_task(state,82,["deliver"])
        with self.assertRaisesRegex(Refused,"already landed"):
            reserve(state,82,"development","retry",2)
