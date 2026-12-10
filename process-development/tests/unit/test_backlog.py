import unittest
from kit.runtime.backlog import Task, choose, merged_parent, requirement_fits, Refused


class BacklogTests(unittest.TestCase):
    def test_freeing_a_project_slot_admits_only_work_that_is_ready_for_intake(self):
        args = dict(iteration="MVP1", active_requirements={12}, claimed=set(), all_pages_read=True)
        tasks = [Task(41, 12, "MVP1", "Needs Review", (), 1),
                 Task(42, 12, "MVP1", "Complete", (), 1),
                 Task(43, 12, "MVP1", "Planned", (), 2)]
        self.assertIsNone(choose(tasks, available=0, **args))
        self.assertEqual(choose(tasks, available=1, **args), tasks[2])
        self.assertIsNone(choose(tasks[:2], available=1, **args))

    def test_eligible_not_ready_work_precedes_planned_work_in_the_current_iteration(self):
        tasks = [Task(1,9,"current","Not Ready",(99,),1),Task(2,10,"current","Planned",(),2)]
        args = dict(iteration="current",active_requirements=set(),claimed=set(),available=1,all_pages_read=True)
        self.assertEqual(choose(tasks,**args).number,2)
        tasks[0] = Task(1,9,"current","Not Ready",(),1)
        self.assertEqual(choose(tasks,**args).number,1)
        args["claimed"] = {1}
        self.assertEqual(choose(tasks,**args).number,2)
        tasks[0] = Task(1,9,"other","Not Ready",(),1)
        self.assertEqual(choose(tasks,**args).number,2)

    def test_existing_requirement_and_true_dependencies(self):
        tasks = [
            Task(2, 1, "A", "Planned", (), 1),
            Task(3, 2, "A", "Planned", (), 1),
            Task(4, 2, "A", "Planned", (9,), 0),
        ]
        args = dict(
            iteration="A",
            active_requirements={2},
            claimed=set(),
            available=1,
            all_pages_read=True,
        )
        self.assertEqual(choose(tasks, **args).number, 3)
        args["claimed"] = {3}
        self.assertEqual(choose(tasks, **args).number, 2)
        args["all_pages_read"] = False
        with self.assertRaises(Refused):
            choose(tasks, **args)

    def test_size_and_rollup(self):
        item = Task(2, 1, "A", "Planned", (), 0)
        self.assertTrue(requirement_fits([item] * 10, "A"))
        self.assertFalse(requirement_fits([item] * 11, "A"))
        self.assertFalse(requirement_fits([item], "B"))
        self.assertEqual(merged_parent(["Merged", "Done"], "In Progress"), "Merged")
        self.assertEqual(
            merged_parent(["Planned", "Done"], "In Progress"), "In Progress"
        )
        self.assertEqual(merged_parent([], "Planned"), "Planned")
        self.assertEqual(merged_parent(["Merged"], "Done"), "Done")
