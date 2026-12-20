import unittest
from datetime import date
from unittest.mock import Mock,patch

from kit.runtime.tracker import status_queue, selection_queue, recommend, ready_in_checkout, Refused


class TrackerTests(unittest.TestCase):
    def test_repair_queue_does_not_carry_an_observation_as_a_completed_assignment(self):
        from kit.runtime.review_repair import route_existing
        from test_effects import MemoryStore
        store=MemoryStore()
        head="a"*40
        observation=dict(next="resume-existing-pr",issue=413,pr=440,head=head)
        route=dict(issue=413,next="verify-existing-pr",pulls=[dict(pr=440,head=head)],selection=observation)
        store.state.update(owner=dict(machine="m"),repairQueue=dict(epoch=1,routes=[route],slot="hour",evidence="packet"))
        director=Mock(cfg=dict(machine="m",automaticSources=True),store=store)
        director.broker.capacity.return_value=(3,set())
        director.select.return_value=dict(next="existing-pr-qa",issue=413,pr=440,head=head,receipt="signed-action")
        route_existing(director)
        route_existing(director)
        self.assertEqual(store.read()[1]["repairQueue"]["routes"][0]["selection"].get("receipt"),"signed-action")
        director.select.assert_called_once()

    def test_repair_skips_a_full_slot_and_advances_the_issue_that_owns_it(self):
        from kit.runtime.review_repair import route_existing
        from test_effects import MemoryStore
        store=MemoryStore()
        routes=[dict(issue=n,next="verify-existing-pr",pulls=[dict(pr=n+10)]) for n in (1,2)]
        store.state.update(owner=dict(machine="m"),repairQueue=dict(epoch=1,routes=routes,slot="hour",evidence="packet"))
        store.state["actions"]["active"]=dict(issue=2,status="acknowledged",epoch=1,terminal="t2")
        director=Mock(cfg=dict(machine="m",automaticSources=True),store=store)
        director.broker.capacity.return_value=(1,{"t2"})
        director.select.return_value=dict(next="existing-pr-qa",receipt="active")
        route_existing(director)
        recorded=store.read()[1]["repairQueue"]["routes"]
        self.assertNotIn("selection",recorded[0])
        self.assertEqual(recorded[1]["selection"]["receipt"],"active")
        self.assertEqual(director.select.call_args.kwargs["eligible"],{2})

    def test_file_claim_on_the_first_repair_does_not_hold_an_independent_issue(self):
        from kit.runtime.admission import LaunchHeld
        from kit.runtime.review_repair import route_existing, RepairCriteriaMissing
        from test_effects import MemoryStore
        store = MemoryStore()
        routes = [dict(issue=n,next="verify-existing-pr",pulls=[dict(pr=n+10)]) for n in (1,2,3)]
        store.state.update(owner=dict(machine="m"),repairQueue=dict(epoch=1,routes=routes,slot="hour",evidence="packet"))
        director = Mock(cfg=dict(machine="m",automaticSources=True),store=store)
        director.broker.capacity.return_value = (3,set())
        director.select.side_effect = [LaunchHeld("write scope overlaps"),RepairCriteriaMissing("missing criteria"),dict(issue=3,receipt="third")]
        route_existing(director)
        first, second, third = store.state["repairQueue"]["routes"]
        self.assertNotIn("checkedSlot",first)
        self.assertEqual(second["selection"]["reason"],"missing criteria")
        self.assertEqual(third["selection"]["receipt"],"third")

    def test_repair_inventory_receives_the_real_tracker_item_id(self):
        from kit.runtime.review_repair import inventory
        page=self.page(9,count=1)
        page["data"]["node"]["iterationField"]=None
        row=page["data"]["node"]["items"]["nodes"][0]
        row.update(iteration=None,status={"name":"Not Ready"})
        row["content"].update(state="OPEN",issueType={"name":"Task"},createdAt="2026-12-03")
        with patch("kit.runtime.review_repair.selected_iteration",return_value=None),patch("kit.runtime.review_repair.linked_pull_inventory",return_value={"pulls":[]}),patch("kit.runtime.review_repair.status_queue",return_value={"items":[]}):
            result=inventory(self.config,date(2026,12,3),read=Mock(side_effect=[{"id":"P"},page,[[]]]))
        self.assertEqual(result["items"][0]["item"],row["id"])

    def test_readiness_only_skips_a_measured_failure(self):
        for code,output,expected in [(1,b"Not ready: condition 5 failed.\n",False),
                                     (1,b"Not ready: conditions 1, 5 failed.\n",False),
                                     (0,b"Ready: every checked condition holds.\n",True),
                                     (1,b"",None),(2,b"Not ready: condition 5 failed.\n",None)]:
            with self.subTest(code=code,output=output), patch("kit.runtime.tracker.subprocess.run",
                        return_value=Mock(returncode=code,stdout=output)), \
                    patch("kit.runtime.ancestor_blockers.task_reason",return_value=""):
                if expected is None:
                    with self.assertRaises(Refused):
                        ready_in_checkout("/selected",7)
                else:
                    self.assertIs(ready_in_checkout("/selected",7),expected)
        # A Task already under work is held by a failed check, never by a Question asked along the way.
        from kit.runtime.tracker import started_gaps
        asked = b"Condition 2 failed: open Questions: #518.\nNot ready: condition 2 failed.\n"
        both = b"Condition 2 failed: open Questions: #518.\nCondition 7 failed: branch.\nNot ready: conditions 2, 7 failed.\n"
        for output,expected in [(asked,[]),(both,["Condition 7 failed: branch."])]:
            with patch("kit.runtime.tracker.subprocess.run",return_value=Mock(returncode=1,stdout=output)):
                self.assertEqual(started_gaps("/selected",7),expected)

    def test_recommendation_skips_claims_and_unready_tasks_and_stops_at_a_failed_read(self):
        queue = dict(project="P", iteration="current", scanned=4,
                     issues=[dict(issue=i, status="Planned", parent=9) for i in range(1,5)])
        ready = Mock(side_effect=[False,True])
        result = recommend(queue, {1}, ready)
        self.assertEqual(result, dict(iteration="current", issue=3, parent=9,
                                      status="Planned", next="register-scope"))
        self.assertEqual([call.args[0] for call in ready.call_args_list],[2,3])
        ready = Mock(side_effect=Refused("tracker unavailable"))
        with self.assertRaisesRegex(Refused, "tracker unavailable"):
            recommend(queue, {1}, ready)
        ready.assert_called_once_with(2)
        self.assertEqual(recommend(queue,{1,2,3,4},ready)["next"], "no-eligible-task")

    def test_selects_current_tasks_from_every_page_and_prioritizes_not_ready(self):
        self.config["project"]["tracker"]["iterationField"]="Sprint"
        field = {"configuration":{"iterations":[{"id":"A","startDate":"2026-12-01","duration":7}],
                                  "completedIterations":[]}}
        pages = []
        for number,status,iteration in [(4,"Planned","A"),(6,"Not Ready","B"),(7,"Not Ready","A")]:
            response = self.page(number,"p"+str(number) if number != 7 else None,count=3)
            node = response["data"]["node"]
            node["iterationField"] = field
            row = node["items"]["nodes"][0]
            row.update(iteration={"iterationId":iteration},status={"name":status})
            row["content"].update(state="OPEN",issueType={"name":"Task"},createdAt="2026-11-01T00:00:00Z",
                                  parent={"number":19,"repository":{"nameWithOwner":self.config["slug"]}})
            pages.append(response)
        read = Mock(side_effect=[{"id":"P"},*pages])
        result = selection_queue(self.config,date(2026,12,3),read=read)
        self.assertEqual(result["issues"],[{"issue":7,"parent":19,"status":"Not Ready"},{"issue":4,"parent":19,"status":"Planned"}])
        self.assertEqual(recommend(result,set(),lambda issue:issue==4)["issue"],4)
        self.assertEqual((result["iteration"],result["scanned"]),("A",3))
        self.assertIn("iteration=Sprint",read.call_args.args[0])
        field["configuration"]["iterations"][0]["title"]="MVP3"
        field["configuration"]["completedIterations"]=[dict(id="B",title="MVP1",startDate="2026-11-01",duration=7)]
        selected=selection_queue(self.config,date(2026,12,3),selected="MVP1",read=Mock(side_effect=[{"id":"P"},*pages]))
        self.assertEqual((selected["iteration"],[item["issue"] for item in selected["issues"]]),("B",[6]))
        self.config["project"]["labels"] = {"stream":["stream:tools","stream:web"]}
        for page in pages:
            row = page["data"]["node"]["items"]["nodes"][0]
            label = "stream:tools" if row["content"]["number"] == 4 else "stream:web"
            row["content"]["labels"] = dict(totalCount=1, nodes=[dict(name=label)])
        def scoped():
            return selection_queue(self.config,date(2026,12,3),streams=["stream:tools"],
                                   read=Mock(side_effect=[{"id":"P"},*pages]))
        self.assertEqual([item["issue"] for item in scoped()["issues"]],[4])
        pages[0]["data"]["node"]["items"]["nodes"][0]["content"]["labels"]["totalCount"] = 2
        labels = [[dict(name="debt")],[dict(name="stream:tools")]]
        read = Mock(side_effect=[{"id":"P"},*pages,labels])
        self.assertEqual(selection_queue(self.config,date(2026,12,3),streams=["stream:tools"],read=read)
                         ["issues"][0]["issue"],4)
        self.assertIn("repos/example/repo/issues/4/labels?per_page=100",read.call_args.args[0])
        pages[-1]["data"]["node"]["iterationField"] = {"configuration":{"iterations":[],"completedIterations":[]}}
        with self.assertRaises(Refused):
            selection_queue(self.config,date(2026,12,3),read=Mock(side_effect=[{"id":"P"},*pages]))

    def setUp(self):
        self.config = dict(slug="example/repo",project={"tracker":dict(kind="github-project",number=2,
                            owner="example",statusField="Status")})

    def test_board_without_iterations_still_selects_planned_tasks(self):
        page=self.page(6,count=1)
        node=page["data"]["node"]
        node["iterationField"]=None
        row=node["items"]["nodes"][0]
        row.update(iteration=None,status={"name":"Planned"})
        row["content"].update(state="OPEN",issueType={"name":"Task"},createdAt="2026-12-03")
        result=selection_queue(self.config,date(2026,12,3),selected="MVP1",read=Mock(side_effect=[{"id":"P"},page]))
        self.assertEqual((result["iteration"],result["issues"]), (None,[dict(issue=6,parent=None,status="Planned")]))

    def test_parallel_siblings_from_lowest_active_requirement_precede_new_work_and_refill_after_unblock(self):
        pages=[]
        rows=[(80,50,"In Progress"),(81,41,"In Progress"),(9,50,"Planned"),(8,40,"Planned"),
              (10,41,"Planned"),(13,41,"Planned")]
        for index,(issue,parent,status) in enumerate(rows):
            page=self.page(issue,str(index) if index+1<len(rows) else None,count=len(rows))
            node=page["data"]["node"]
            node["iterationField"]=None
            row=node["items"]["nodes"][0]
            row.update(status=dict(name=status),iteration=None)
            row["content"].update(state="OPEN",issueType=dict(name="Task"),createdAt=f"2026-11-{index+1:02}T00:00:00Z",
                                  parent=dict(number=parent,repository=dict(nameWithOwner=self.config["slug"])))
            pages.append(page)
        def pull(claimed,runnable):
            queue=selection_queue(self.config,date(2026,12,3),active=claimed,read=Mock(side_effect=[{"id":"P"},*pages]))
            return recommend(queue,claimed,runnable.__contains__)
        claimed={80,81}
        self.assertEqual(pull(claimed,{8,9,10,13})["issue"],10)
        claimed.add(10)
        self.assertEqual(pull(claimed,{8,9,13})["issue"],13)
        self.assertEqual(pull(claimed,{8,9})["issue"],9)
        self.assertEqual(pull(claimed|{9},{8,13})["issue"],13)
        self.assertEqual(pull(claimed,set())["next"],"no-eligible-task")

    def page(self, number, cursor=None, *, slug="example/repo", archived=False, count=2):
        row = dict(id="pi"+str(number),isArchived=archived,status={"name":"Complete"},
                   content=dict(__typename="Issue",number=number,id="i"+str(number),
                                repository={"nameWithOwner":slug}))
        return {"data":{"node":{"items":dict(totalCount=count,nodes=[row],
                    pageInfo=dict(hasNextPage=cursor is not None,endCursor=cursor))}}}

    def test_fetches_the_last_page_and_excludes_other_repositories(self):
        read = Mock(side_effect=[{"id":"P"},self.page(1,"next",slug="other/repo"),self.page(2)])
        result = status_queue(self.config,"Complete",read=read)
        self.assertEqual(result["scanned"],2)
        self.assertEqual(result["items"],[{"issue":2,"node":"i2","item":"pi2"}])
        self.assertIn("cursor=next",read.call_args.args[0])
        self.assertIn('filter=status:"Complete"',read.call_args.args[0])

    def test_incomplete_duplicate_or_partial_inventory_is_refused(self):
        for pages in ([self.page(1)], [self.page(1,"next"),self.page(1)],
                      [{"errors":[{"message":"unavailable"}]}], [self.page(1,"next"),self.page(2,count=3)]):
            with self.subTest(pages=pages), self.assertRaises(Refused):
                # a count that moves between pages is read again from the start before it is refused
                status_queue(self.config,"Complete",read=Mock(side_effect=[{"id":"P"},*pages]*4))
