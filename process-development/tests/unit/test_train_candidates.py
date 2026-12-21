import io
import unittest
from unittest.mock import Mock,patch
from kit.runtime.train_candidates import train_inventory,Refused


class TrainCandidateTests(unittest.TestCase):
    binding = dict(slug="o/r",branch="main")

    def pull(self,number,**changes):
        return dict(dict(id=f"P{number}",number=number,headRefOid=f"{number:040x}",
                         createdAt="2026-11-25T11:00:00Z",state="OPEN",isDraft=False,baseRefName="main",
                         repository=dict(nameWithOwner="o/r")),**changes)

    def task(self,issue,pulls,lines,*,older=False,kind="Task"):
        return dict(id=f"I{issue}",number=issue,repository=dict(nameWithOwner="o/r"),issueType=dict(name=kind),
                    comments=dict(nodes=[dict(id=f"C{n}",body=line) for n,line in enumerate(lines)],
                                  pageInfo=dict(hasPreviousPage=older,startCursor="before")),
                    closedByPullRequestsReferences=dict(nodes=pulls,totalCount=len(pulls),
                                                        pageInfo=dict(hasNextPage=False,endCursor=None)))

    def snapshot(self,nodes,more=(),commented=(),trains=None,**fields):
        board = dict(items=[dict(issue=node["number"],node=node["id"],**fields) for node in nodes],project="P",status="Ready")
        with patch("kit.runtime.train_candidates.status_queue",return_value=board):
            return train_inventory(self.binding,"Ready",read=Mock(side_effect=[dict(data=dict(nodes=nodes)),*more]),
                                   comments=lambda binding,pr,read:2 if pr in commented else 0,
                                   on_trains=lambda binding,prs,read:trains or {})

    def test_a_pull_request_whose_comments_cannot_be_read_is_held_out_and_the_inventory_goes_on(self):
        a,b = self.pull(9),self.pull(3)
        nodes = [self.task(1,[a],["Ready at "+a["headRefOid"]]),self.task(2,[b],["Ready at "+b["headRefOid"]])]
        board = dict(items=[dict(issue=node["number"],node=node["id"]) for node in nodes],project="P",status="Ready")
        # the first pull request's threads come back without a repository; the second has none open
        threads = dict(data=dict(repository=dict(pullRequest=dict(headRefOid=b["headRefOid"],state="OPEN",reviewThreads=dict(
            pageInfo=dict(hasNextPage=False,endCursor=None),nodes=[])))))
        out = io.StringIO()
        with patch("kit.runtime.train_candidates.status_queue",return_value=board),patch("sys.stderr",out):
            result = train_inventory(self.binding,"Ready",read=Mock(side_effect=[dict(data=dict(nodes=nodes)),dict(data={}),threads]))
        self.assertEqual([row["pr"] for row in result["candidates"]],[3])
        self.assertEqual(result["excluded"],[dict(issue=1,pr=9,head=a["headRefOid"],reason="review-comments-unreadable")])
        self.assertIn("Task #1: PR #9 is held out of the train: its review comments could not be read (GitHub answered "
                      "without the review threads of pull request #9)",out.getvalue())
        # past the check's own end, no member's comments are read: each is held out of this build and the answer is still given
        from kit.runtime import check_budget
        read = Mock(side_effect=[dict(data=dict(nodes=nodes))])
        check_budget.start(-10)
        self.addCleanup(check_budget.clear)
        with patch("kit.runtime.train_candidates.status_queue",return_value=board):
            late = train_inventory(self.binding,"Ready",read=read,comments=Mock(side_effect=AssertionError("read after the end")))
        self.assertEqual(late["candidates"],[])
        self.assertEqual([(row["pr"],row["detail"]) for row in late["excluded"]],[(9,"not ready this build: inventory pending"),
                                                                              (3,"not ready this build: inventory pending")])

    def test_a_pull_request_with_an_unresolved_review_comment_joins_no_train(self):
        a,b = self.pull(9),self.pull(3)
        nodes = [self.task(1,[a],["Ready at "+a["headRefOid"]]),self.task(2,[b],["Ready at "+b["headRefOid"]])]
        result = self.snapshot(nodes,commented=(9,))
        self.assertEqual([row["pr"] for row in result["candidates"]],[3])
        self.assertEqual(result["excluded"],[dict(issue=1,pr=9,head=a["headRefOid"],reason="unresolved-review-comments",comments=2)])
        # a train built with it no longer matches the Ready inventory, so it is rebuilt without it
        from kit.runtime.promotion import promotion_screen
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, patch("kit.runtime.promotion.review_checkout") as checkout:
            screened = promotion_screen(self.binding | dict(project=dict(train=dict(readyStatus="Ready"))),"train",
                                        [dict(pr=9,head=a["headRefOid"]),dict(pr=3,head=b["headRefOid"])],None,tmp,
                                        queue=lambda binding,ready:result,screen=lambda source,branch,selected,lock:dict(joined=selected))
        self.assertFalse(screened["matched"])

    def test_a_pull_request_that_owes_a_comment_of_a_draft_train_joins_no_train_and_the_train_is_rebuilt_without_it(self):
        a,b = self.pull(9),self.pull(3)
        nodes = [self.task(1,[a],["Ready at "+a["headRefOid"]]),self.task(2,[b],["Ready at "+b["headRefOid"]])]
        owed = {9:[dict(thread="T1",train=dict(pr=77)),dict(thread="T2",train=dict(pr=77))]}
        out = io.StringIO()
        with patch("sys.stderr",out):
            result = self.snapshot(nodes,trains=owed)
            self.snapshot(nodes,trains=owed)
        self.assertEqual([row["pr"] for row in result["candidates"]],[3])
        self.assertEqual(result["excluded"],[dict(issue=1,pr=9,head=a["headRefOid"],reason="unresolved-review-comments",comments=2,train=[77])])
        self.assertEqual(out.getvalue().count("PR #9 is held out of the train"),1)
        from kit.runtime.promotion import promotion_screen
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, patch("kit.runtime.promotion.review_checkout"):
            screened = promotion_screen(self.binding | dict(project=dict(train=dict(readyStatus="Ready"))),"train",
                                        [dict(pr=9,head=a["headRefOid"]),dict(pr=3,head=b["headRefOid"])],None,tmp,
                                        queue=lambda binding,ready:result,screen=lambda source,branch,selected,lock:dict(joined=selected))
        self.assertFalse(screened["matched"])

    def test_an_adopted_pull_request_the_hosted_validator_cannot_verify_stays_ready_and_joins_no_train(self):
        from kit.runtime import hosted_validator
        a,b = self.pull(9),self.pull(3)
        nodes = [self.task(1,[a],["Ready at "+a["headRefOid"]]),self.task(2,[b],["Ready at "+b["headRefOid"]])]
        state = dict(tasks={"2":dict(securityReview=dict(head=b["headRefOid"]))},
                     migrationInventory={"1":dict(securityReview=dict(head=a["headRefOid"]))})
        said = io.StringIO()
        with patch.object(hosted_validator,"JOURNAL",Mock(read=Mock(return_value=(1,state)))), \
                patch.dict(hosted_validator.unverifiable.__kwdefaults__,capable=lambda binding:False,standing=lambda binding:True), \
                patch.dict(hosted_validator._SAID,clear=True), patch("sys.stderr",said):
            result = self.snapshot(nodes)
            self.snapshot(nodes)
        self.assertEqual([row["pr"] for row in result["candidates"]],[3])
        self.assertEqual(result["excluded"],[dict(issue=1,pr=9,head=a["headRefOid"],reason="hosted-validator-cannot-verify",
                                                  detail="the hosted validator on main cannot verify its security review")])
        self.assertEqual(said.getvalue().count("PR #9 is held out of the train"),1,"said once for a head")
        # With the kit's validator on the default branch, or outside the serving broker, nothing is held.
        with patch.object(hosted_validator,"JOURNAL",Mock(read=Mock(return_value=(1,state)))), \
                patch.dict(hosted_validator.unverifiable.__kwdefaults__,capable=lambda binding:True,standing=lambda binding:True):
            self.assertEqual([row["pr"] for row in self.snapshot(nodes)["candidates"]],[3,9])
        self.assertEqual([row["pr"] for row in self.snapshot(nodes)["candidates"]],[3,9])

    def test_a_pass_made_on_an_earlier_default_head_is_held_out_only_while_the_hosted_validator_is_older(self):
        from kit.runtime import hosted_validator
        a,b = self.pull(9),self.pull(3)
        old,live = "1"*40,"2"*40
        nodes = [self.task(1,[a],["Ready at "+a["headRefOid"]]),self.task(2,[b],["Ready at "+b["headRefOid"]])]
        def state(base,verdict="pass",head=a["headRefOid"]):
            return dict(tasks={"1":dict(securityReview=dict(head=head,verdict=verdict,base=base,action="s"))},
                        actions=dict(s=dict(reviewBase=base)),migrationInventory={})
        def held(journal,standing,tip=live):
            said = io.StringIO()
            with patch.object(hosted_validator,"JOURNAL",Mock(read=Mock(return_value=(1,journal)))), \
                    patch.dict(hosted_validator.unverifiable.__kwdefaults__,capable=lambda binding:True,standing=lambda binding:standing,
                               tip=lambda binding:tip), \
                    patch.dict(hosted_validator._SAID,clear=True), patch("sys.stderr",said):
                result = self.snapshot(nodes)
                self.snapshot(nodes)
            return result,said.getvalue()
        # an older hosted copy counts the review only on the default head it was made on: the member is held out
        result,said = held(state(old),False)
        self.assertEqual([row["pr"] for row in result["candidates"]],[3])
        self.assertEqual(result["excluded"],[dict(issue=1,pr=9,head=a["headRefOid"],reason="hosted-validator-cannot-verify",
                         detail="the hosted validator on main counts its security review only on the default branch head it was made on")])
        self.assertEqual(said.count("PR #9 is held out of the train"),1)
        self.assertIn("joins a train once main carries the kit's validator",said)
        # a hosted copy that is the kit's, a pass made on the default head as it is, a failed review, another head: nothing is held
        for case in (held(state(old),True),held(state(live),False),held(state(old,"fail"),False),held(state(old,head="f"*40),False)):
            self.assertEqual([row["pr"] for row in case[0]["candidates"]],[3,9])

    def test_requires_recorded_ready_head_sorts_and_keeps_exclusion_reasons(self):
        a,b = self.pull(9),self.pull(3)
        nodes = [self.task(1,[a],["Ready at "+a["headRefOid"]]),
                 self.task(2,[b],["ordinary comment"],older=True),
                 self.task(3,[a],["Ready at "+"b"*40]),
                 self.task(4,[a],["Ready at "+a["headRefOid"],f"<!-- review-verdict head={a['headRefOid']} verdict=Not Ready at=now -->"]),
                 self.task(5,[dict(a,isDraft=True)],[]),self.task(6,[],[],kind="Feature")]
        older = dict(data=dict(node=dict(id="I2",comments=dict(nodes=[dict(id="older",body=
            f"<!-- review-verdict head={b['headRefOid']} verdict=Ready at=now -->")],
            pageInfo=dict(hasPreviousPage=False,startCursor=None)))))
        result = self.snapshot(nodes,[older])
        self.assertEqual([row["pr"] for row in result["candidates"]],[3,9])
        self.assertEqual([row["reason"] for row in result["excluded"]],
                         ["head-moved","missing-ready-head","no-open-nondraft-pr-against-default","not-task"])

    def test_legacy_ready_uses_strictly_earlier_commit_time_only_without_a_verdict(self):
        def candidate(number,at):
            pr = self.pull(number)
            pr["commits"] = dict(nodes=[dict(commit=dict(oid=pr["headRefOid"],committedDate=at))])
            return pr
        before = candidate(9,"2026-12-01T14:00:00Z")
        same = candidate(10,"2026-12-01T14:00:01Z")
        rejected = f'<!-- review-verdict head={before["headRefOid"]} verdict=Not Ready at=now -->'
        result = self.snapshot([self.task(1,[before],[]),self.task(2,[same],[]),self.task(3,[before],[rejected])],
                               statusUpdatedAt="2026-12-01T09:00:01-05:00")
        self.assertEqual(result["candidates"],[dict(pr=9,head=before["headRefOid"],created=before["createdAt"],
                                                  issues=[1],inferredIssues=[1])])
        self.assertEqual([r["issue"] for r in result["excluded"]],[2,3])

    def test_deduplicates_one_pr_closing_two_tasks_and_requires_every_link_page(self):
        pr = self.pull(9)
        issue = self.task(1,[],["Ready at "+pr["headRefOid"]])
        links = issue["closedByPullRequestsReferences"]
        links.update(totalCount=1,pageInfo=dict(hasNextPage=True,endCursor="next"))
        second = self.task(2,[pr],["Ready at "+pr["headRefOid"]])
        more = dict(data=dict(node=dict(id="I1",closedByPullRequestsReferences=second["closedByPullRequestsReferences"])))
        result = self.snapshot([issue,second],[more])
        self.assertEqual(result["candidates"][0]["issues"],[1,2])
        more["data"]["node"]["id"] = "elsewhere"
        with self.assertRaisesRegex(Refused,"pagination"):
            self.snapshot([issue],[more])
        self.refused_inventories()

    def refused_inventories(self):
        pr = self.pull(9)
        ready = ["Ready at " + pr["headRefOid"]]
        def with_links(**links):
            issue = self.task(1, [pr], ready)
            issue["closedByPullRequestsReferences"].update(links)
            return issue
        comments = self.task(1, [pr], ready)
        comments["comments"]["nodes"] = [dict(id="C", body=ready[0]), dict(id="C", body="again")]
        board = dict(items=[dict(issue=1, node="I1")], project="P", status="Ready")
        def inventory(nodes, read=None, items=None):
            with patch("kit.runtime.train_candidates.status_queue", return_value=dict(board, items=items or board["items"])):
                return train_inventory(self.binding, "Ready", read=read or Mock(return_value=dict(data=dict(nodes=nodes))),
                                       comments=lambda binding, pr, read: 0)
        cases = (
            ("graphql errors", lambda: inventory([], read=Mock(return_value=dict(errors=[dict(message="x")]))), "incomplete train candidate inventory"),
            ("duplicate comment ids", lambda: inventory([comments]), "duplicate or missing"),
            ("count changed", lambda: inventory([with_links(totalCount="2")]), "closing PR inventory changed"),
            ("count short", lambda: inventory([with_links(totalCount=2)]), "incomplete closing PR count"),
            ("pagination cursor", lambda: inventory([with_links(pageInfo=dict(hasNextPage=True, endCursor=""))]), "incomplete candidate pagination"),
            ("batch short", lambda: inventory([]), "incomplete batch of Ready items"),
            ("identity", lambda: inventory([dict(self.task(1, [pr], ready), number=2)]), "Ready item identity changed"),
            ("pr identity", lambda: inventory([self.task(1, [dict(pr, headRefOid="short")], ready)]), "invalid PR identity"),
            ("pr disagreement", lambda: inventory([self.task(1, [pr], ready), self.task(2, [dict(pr, createdAt="2026-11-26T11:00:00Z")], ready)],
                items=[dict(issue=1, node="I1"), dict(issue=2, node="I2")]), "disagree about the PR"))
        for name, call, text in cases:
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                call()
        offset = dict(self.pull(4), createdAt="2026-11-25T10:00:00+00:00")
        later = self.pull(5)
        nodes = [self.task(5, [later], ["Ready at " + later["headRefOid"]]), self.task(4, [offset], ["Ready at " + offset["headRefOid"]])]
        found = self.snapshot(nodes)
        self.assertEqual([row["pr"] for row in found["candidates"]], [4, 5])
