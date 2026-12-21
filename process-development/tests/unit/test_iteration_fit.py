import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.iteration_limits import ENVIRONMENT
from kit.runtime.iteration_fit import iteration_capacity,task_budget,dependency_fit
from kit.runtime.dispatch import Refused


class IterationFitTests(unittest.TestCase):
    def test_capacity_counts_open_tasks_only_across_the_board_without_charging_existing_members_twice(self):
        binding=dict(slug="o/r",project=dict(tracker=dict(owner="o",number=2,iterationField="Sprint",statusField="Status",
                                                          doneStatus="Done",iterationTaskCap=3)))
        def item(i,kind,iteration,repo="o/r",state="OPEN",status=None):
            return dict(id=f"I{i}",iteration=dict(iterationId=iteration),status=dict(name=status) if status else None,
                        content=dict(__typename="Issue",number=i,state=state,repository=dict(nameWithOwner=repo),issueType=dict(name=kind)))
        rows=[item(1,"Task","a"),item(2,"Task","a","other/repo"),item(3,"Requirement","a"),item(4,"Task","b")]
        def read(args):
            if args[0]=="project":
                return dict(id="P")
            end="after=next" in args
            schedule=dict(configuration=dict(iterations=[dict(id="a",duration=2)],completedIterations=[]))
            return dict(data=dict(node=dict(id="P",schedule=schedule,items=dict(totalCount=len(rows),nodes=rows[2:] if end else rows[:2],
                             pageInfo=dict(hasNextPage=not end,endCursor=None if end else "next")))))
        def measure(tasks):
            return iteration_capacity(binding,"a",tasks,read)
        result=measure([1,4])
        self.assertEqual((result["assigned"],result["availableSlots"],result["additionalTasks"],result["fits"]),(2,1,[4],True))
        self.assertFalse(measure([1,4,5,6])["fits"])
        rows.append(item(5,"Task","a"))
        self.assertTrue(measure([1])["fits"])
        rows.append(item(6,"Task","a",state="CLOSED"))
        rows.append(item(7,"Task","a",status="done"))
        closed=measure([1,6,7])
        self.assertEqual((closed["assigned"],closed["additionalTasks"],closed["fits"]),(3,[],True))
        rows.append(rows[0])
        with self.assertRaisesRegex(Refused,"inventory"):
            measure([1])

    def test_capacity_takes_the_owners_machine_limit_when_the_project_names_none(self):
        binding=dict(slug="o/r",project=dict(tracker=dict(owner="o",number=2,iterationField="Sprint",statusField="Status",
                                                          iterationTaskCap=150)))
        def read(args):
            if args[0]=="project":
                return dict(id="P")
            schedule=dict(configuration=dict(iterations=[dict(id="a",duration=2)],completedIterations=[]))
            return dict(data=dict(node=dict(id="P",schedule=schedule,items=dict(totalCount=0,nodes=[],
                             pageInfo=dict(hasNextPage=False,endCursor=None)))))
        with tempfile.TemporaryDirectory() as home:
            brokers=Path(home)/".process/brokers"
            brokers.mkdir(parents=True)
            (brokers/(hashlib.sha256(b"o/r").hexdigest()+".json")).write_text(json.dumps(dict(tracker=dict(iterationTaskCap=7))))
            with patch.dict(os.environ,HOME=home):
                os.environ.pop(ENVIRONMENT,None)
                self.assertEqual(iteration_capacity(binding,"a",[1],read)["limit"],7)
                with patch.dict(os.environ,{ENVIRONMENT:'{"iterationTaskCap":9}'}):
                    self.assertEqual(iteration_capacity(binding,"a",[1],read)["limit"],9)

    def test_budget_distinguishes_measured_total_from_an_explicit_unmeasured_activity(self):
        self.assertEqual(task_budget(["- Budget: 90 minutes (writing 50, QA 25, delivery 15)"])["minutes"],90)
        self.assertEqual(task_budget(["- Budget: Unmeasured (implementation, QA, delivery)."])["status"],"unmeasured")
        self.assertNotIn("minutes",task_budget(["- Budget: 30 minutes implementation plus unmeasured delivery"]))
        self.assertEqual(task_budget(["- Budget: about an hour"]),dict(status="described",observation="about an hour"))
        self.assertEqual(task_budget(["- Budget: 0 minutes"])["status"],"described")
        self.assertEqual(task_budget(["- Iteration: MVP1"])["status"],"missing")
        self.assertEqual(task_budget(["- Budget: 30 minutes\n- Budget: 90 minutes"])["status"],"ambiguous")

    def test_dependency_estimate_uses_only_open_native_peers_and_keeps_unmeasured_durations_unknown(self):
        def task(n,minutes,peers=()):
            budget=dict(status="reported",minutes=minutes) if minutes else dict(status="unmeasured")
            return dict(number=n,state="open",budget=budget,dependencies=[
                dict(number=p,state="open",rule="same-parent-peer",repository="o/r") for p in peers])
        tasks=[task(3,30),task(4,45,[3]),task(5,60)]
        tasks[1]["dependencies"].append(dict(number=88,state="open",rule="different-type",repository="o/r"))
        self.assertEqual(dependency_fit("o/r",tasks),dict(cycle=[],unknown=[],longestKnownChain=[3,4],
                                                        longestKnownMinutes=75,totalMinutes=135))
        tasks[0]["budget"]=dict(status="unmeasured")
        partial=dependency_fit("o/r",tasks)
        self.assertEqual((partial["unknown"],partial["longestKnownMinutes"],partial["totalMinutes"]),([3],60,None))
        tasks[0]["dependencies"]=task(3,30,[4])["dependencies"]
        self.assertEqual(set(dependency_fit("o/r",tasks)["cycle"]),{3,4})

    def test_capacity_refuses_an_unverifiable_cap_inventory_duration_or_member(self):
        def binding(cap=3):
            return dict(slug="o/r",project=dict(tracker=dict(owner="o",number=2,iterationField="Sprint",statusField="Status",iterationTaskCap=cap)))
        def task(i,item_id=None,repo="o/r"):
            return dict(id=item_id or f"I{i}",iteration=dict(iterationId="a"),
                        content=dict(__typename="Issue",number=i,repository=dict(nameWithOwner=repo),issueType=dict(name="Task")))
        def reader(pages=None,duration=2,errors=None,node_id="P",iterations=None):
            pages=pages or [[task(1)]]
            def read(args):
                if args[0]=="project":
                    return dict(id="P")
                cursor=next((a[6:] for a in args if a.startswith("after=")),None)
                n=int(cursor or 0)
                schedule=dict(configuration=dict(iterations=iterations if iterations is not None else
                                                 [dict(id="a",duration=duration+n)],completedIterations=[]))
                last=n==len(pages)-1
                nodes=sum(pages,[])
                return dict(data=dict(node=dict(id=node_id,schedule=schedule,items=dict(
                    totalCount=len(nodes),nodes=pages[n],pageInfo=dict(hasNextPage=not last,endCursor=None if last else str(n+1))))),
                    errors=errors)
            return read
        for name,cap,read,message in (
                ("cap zero",0,reader(),"invalid registered iteration Task cap"),
                ("cap text","3",reader(),"invalid registered iteration Task cap"),
                ("graphql errors",3,reader(errors=[{}]),"incomplete iteration capacity"),
                ("other project node",3,reader(node_id="Q"),"incomplete iteration capacity"),
                ("unknown iteration",3,reader(iterations=[]),"cannot verify the duration"),
                ("zero duration",3,reader(duration=0),"cannot verify the duration"),
                ("duration changes",3,reader(pages=[[task(1)],[task(2)]]),"duration changed"),
                ):
            with self.subTest(name),self.assertRaisesRegex(Refused,message):
                iteration_capacity(binding(cap),"a",[1],read)
        # Dirty board data is dealt with, not refused: an unreadable item is skipped and a Task listed twice counts once.
        skipped=iteration_capacity(binding(3),"a",[1],reader(pages=[[dict(id="I1",iteration=dict(iterationId="a"),content=None)]]))
        self.assertEqual((skipped["assigned"],skipped["additionalTasks"]),(0,[1]))
        twice=iteration_capacity(binding(3),"a",[1],reader(pages=[[task(1),task(1,"I1b")]]))
        self.assertEqual((twice["assigned"],twice["additionalTasks"]),(1,[]))
        other=iteration_capacity(binding(),"a",[1],reader(pages=[[task(1,repo="other/repo")]]))
        self.assertEqual((other["assigned"],other["additionalTasks"]),(1,[1]))
