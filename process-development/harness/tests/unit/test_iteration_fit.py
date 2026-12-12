import unittest

from kit.runtime.iteration_fit import iteration_capacity,task_budget,dependency_fit
from kit.runtime.dispatch import Refused


class IterationFitTests(unittest.TestCase):
    def test_capacity_counts_open_and_closed_tasks_across_the_board_without_charging_existing_members_twice(self):
        binding=dict(slug="o/r",project=dict(tracker=dict(owner="o",number=2,iterationField="Sprint",iterationTaskCap=3)))
        def item(i,kind,iteration,repo="o/r"):
            return dict(id=f"I{i}",iteration=dict(iterationId=iteration),
                        content=dict(__typename="Issue",number=i,repository=dict(nameWithOwner=repo),issueType=dict(name=kind)))
        rows=[item(1,"Task","a"),item(2,"Task","a","other/repo"),item(3,"Requirement","a"),item(4,"Task","b")]
        rows[0]["content"]["state"]="OPEN"
        rows[1]["content"]["state"]="CLOSED"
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
        self.assertFalse(measure([1,4,5])["fits"])
        rows.append(item(5,"Task","a"))
        self.assertTrue(measure([1])["fits"])
        rows.append(rows[0])
        with self.assertRaisesRegex(Refused,"inventory"):
            measure([1])

    def test_budget_distinguishes_measured_total_from_an_explicit_unmeasured_activity(self):
        self.assertEqual(task_budget(["- Budget: 90 minutes (writing 50, QA 25, delivery 15)"])["minutes"],90)
        self.assertEqual(task_budget(["- Budget: Unmeasured (implementation, QA, delivery)."])["status"],"unmeasured")
        self.assertNotIn("minutes",task_budget(["- Budget: 30 minutes implementation plus unmeasured delivery"]))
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
