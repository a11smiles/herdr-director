import unittest
from unittest.mock import Mock, patch
from kit.runtime.workflow import begin_task
from kit.runtime.manual_merge import inspect_manual_merge, import_landed_task, Refused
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


class ManualMergeRefusalTests(unittest.TestCase):
    head,merge,tip = ManualMergeTests.head,ManualMergeTests.merge,ManualMergeTests.tip
    config = ManualMergeTests.config
    page = ManualMergeTests.page

    def edited(self, **change):
        page = self.page(5,"example/repo")
        repository = page["data"]["repository"]
        for key,value in change.items():
            target = repository["pullRequest"]["closingIssuesReferences"] if key in {"totalCount","pageInfo","nodes"} else repository["pullRequest"]
            target[key] = value
        return page

    def test_inspect_rejects_malformed_requests_and_inconsistent_graphql_pages(self):
        for number,head in [(True,self.head),(0,self.head),(7,"short"),(7,None)]:
            with self.subTest(number=number,head=head),self.assertRaisesRegex(Refused,"individual PR"):
                inspect_manual_merge(self.config,number,head,read=Mock())
        cases = {
            "incomplete closing issue inventory": dict(errors=[dict(message="partial")]),
            "merge changed": self.edited(mergeCommit=dict(oid="nothex")),
            "inventory changed": self.edited(totalCount="2"),
            "duplicate or missing": self.edited(nodes=[dict(id="",number=1,issueType=None,repository=dict(nameWithOwner="x/y"))]),
            "pagination": self.edited(pageInfo=dict(hasNextPage="maybe",endCursor="c")),
            "not recorded": self.edited(mergeCommit=None),
        }
        for message,page in cases.items():
            with self.subTest(message=message),self.assertRaisesRegex(Refused,message):
                inspect_manual_merge(self.config,7,self.head,read=Mock(return_value=page))
        repeated = self.edited(pageInfo=dict(hasNextPage=True,endCursor="again"))
        second = self.page(6,"example/repo",next_page="again")
        with self.assertRaisesRegex(Refused,"pagination"):
            inspect_manual_merge(self.config,7,self.head,read=Mock(side_effect=[repeated,second]))
        moved = self.edited(pageInfo=dict(hasNextPage=True,endCursor="next"))
        later = self.page(6,"example/repo")
        later["data"]["repository"]["defaultBranchRef"]["target"]["oid"] = "d"*40
        with self.assertRaisesRegex(Refused,"changed while reading"):
            inspect_manual_merge(self.config,7,self.head,read=Mock(side_effect=[moved,later]))
        ok = self.edited(totalCount=1)
        for answer in [dict(status="ahead",base="f"*40,common=self.head),dict(status="weird",base=self.head,common=self.head)]:
            with self.subTest(answer=answer),self.assertRaisesRegex(Refused,"invalid comparison"):
                inspect_manual_merge(self.config,7,self.head,read=Mock(side_effect=[ok,answer]))

    def landed(self, state):
        config = dict(self.config,project=dict(tracker=dict(doneStatus="Done"),train=dict(mergedStatus="Merged")))
        proof = dict(tasks=[dict(issue=82,node="I82")],merge=self.merge,branch="trunk",tip=self.tip)
        store = Mock()
        store.read.return_value = ("revision",state)
        row = dict(id="item",content=dict(id="I82"),status=dict(name="Merged"))
        patches = (patch("kit.runtime.manual_merge.inspect_manual_merge",return_value=proof),
                   patch("kit.runtime.manual_merge.project_items",return_value=("board",2,[row],None)))
        return config,store,patches

    def test_import_refuses_foreign_owner_unlinked_task_and_changed_evidence(self):
        state = dict(owner=dict(machine="mac"),project="example/repo",epoch=2,actions={})
        config,store,patches = self.landed(state)
        with self.assertRaisesRegex(Refused,"registered project owner"):
            import_landed_task(store,"other",config,82,7,self.head)
        store.read.return_value = ("revision",None)
        with self.assertRaisesRegex(Refused,"registered project owner"):
            import_landed_task(store,"mac",config,82,7,self.head)
        store.read.return_value = ("revision",state)
        with patches[0],patches[1]:
            with self.assertRaisesRegex(Refused,"does not close"):
                import_landed_task(store,"mac",config,99,7,self.head)
            state["landedTasks"] = {"82":dict(record=dict(pr=8),tip=self.tip,status="Merged")}
            with self.assertRaisesRegex(Refused,"evidence differs"):
                import_landed_task(store,"mac",config,82,7,self.head)
        store.append.assert_not_called()

    def test_import_releases_claims_only_for_the_delivered_head(self):
        launch = dict(writeFiles=["a.py","b.py"],hotFiles=["b.py"])
        state = dict(owner=dict(machine="mac"),project="example/repo",epoch=2,actions={"art":dict(issue=82,status="settled",head="e"*40)},
                     tasks={"82":dict(artifact="art",launchAdmission=launch)})
        config,store,patches = self.landed(state)
        with patches[0],patches[1]:
            with self.assertRaisesRegex(Refused,"different delivered head"):
                import_landed_task(store,"mac",config,82,7,self.head)
            state["tasks"]["82"].pop("artifact")
            with self.assertRaisesRegex(Refused,"cannot release claims"):
                import_landed_task(store,"mac",config,82,7,self.head)
            state["actions"][None] = dict(issue=82,status="settled",head=self.head)
            receipt = import_landed_task(store,"mac",config,82,7,self.head)
        self.assertEqual(receipt["status"],"Merged")
        task = state["tasks"]["82"]
        self.assertTrue(task["recheckClaims"])
        self.assertEqual(task["launchAdmission"]["hotFiles"],[])
        self.assertEqual(task["launchAdmission"]["writeFiles"],[])
        # The journal is read again after the hosted reads, and a revision taken in between is tried again: a busy
        # journal moves every few seconds and the reads take longer than that.
        from kit.runtime.journal import Conflict
        state.pop("landedTasks")
        reads = store.read.call_count
        store.append.side_effect = [Conflict("project changed during machine admission"), None]
        with patches[0],patches[1]:
            self.assertEqual(import_landed_task(store,"mac",config,82,7,self.head)["status"],"Merged")
        self.assertEqual((store.append.call_count >= 2, store.read.call_count - reads), (True, 3))
