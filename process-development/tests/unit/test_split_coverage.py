from copy import deepcopy
import unittest

from unittest.mock import Mock
from kit.runtime.split_coverage import current_sources,split_gaps
from kit.runtime.analyst import record_transfers,task_review
from kit.runtime.requirement_review import evaluate
from test_effects import MemoryStore


class SplitCoverageTests(unittest.TestCase):
    def setUp(self):
        self.original=dict(receipt="a"*64,issue=2808,criteria=["Release the observed runner.","Honor the first stop."],
                           outcomes=["Release the runner","Keep the first signal"],dependencies=[])
        self.tasks={2808:dict(number=2808,state="open",criteria=["Release the observed runner."],dependencies=[]),
                    2812:dict(number=2812,state="open",criteria=["Honor the first stop."],dependencies=[])}
        self.outcomes={2808:dict(results=["Release the runner"]),2812:dict(results=["Keep the first signal"])}
        self.assignment=dict(receipt=self.original["receipt"],issue=2808,owners=[
            dict(outcome=1,task=2808,criteria=[dict(original=1,target=1)],evidence="Cleanup owns the observed runner."),
            dict(outcome=2,task=2812,criteria=[dict(original=2,target=1)],evidence="The signal Task verifies first stop wins.")])

    def gaps(self,assignments):
        return split_gaps([self.original],assignments,self.tasks,self.outcomes,"o/r")

    def test_narrowed_source_and_new_sibling_preserve_every_outcome_and_criterion_once(self):
        self.assertEqual(self.gaps([self.assignment]),[])
        for mutate in (lambda a:a["owners"].pop(),lambda a:a["owners"][1].update(task=2808),
                       lambda a:(a["owners"].pop(),a["owners"][0]["criteria"].append(dict(original=2,target=1))),
                       lambda a:a["owners"][1]["criteria"][0].update(original=1),
                       lambda a:a["owners"][0]["criteria"][0].update(target=2)):
            changed=deepcopy(self.assignment)
            mutate(changed)
            self.assertEqual(self.gaps([changed])[0]["issue"],2808)
        self.tasks[2808]["criteria"].append("Honor the first stop.")
        self.outcomes[2808]["results"].append("Keep the first signal")
        self.assertTrue(self.gaps([self.assignment]))

    def test_missing_or_fabricated_dependency_cannot_complete_the_assignment(self):
        edge=dict(number=9,repository="o/r",type="Task",rule="same-parent-peer",state="open")
        self.original["dependencies"]=[edge]
        self.assertIn("#9",self.gaps([self.assignment])[0]["reason"])
        self.tasks[2812]["dependencies"]=[edge]
        self.assertEqual(self.gaps([self.assignment]),[])
        self.tasks[2808]["dependencies"]=[dict(edge,number=99)]
        self.assertIn("#99",self.gaps([self.assignment])[0]["reason"])

    def test_an_open_compound_task_that_kept_its_shape_needs_no_split_assignment(self):
        source=dict(receipt="a"*64,issue=123,criteria=["First result.","Second result."],outcomes=["one","two"],dependencies=[])
        tasks={123:dict(number=123,state="open",criteria=source["criteria"],dependencies=[])}
        outcomes={123:dict(results=["one","two"])}
        self.assertEqual(split_gaps([source],[],tasks,outcomes,"o/r"),[])
        # A Task whose written scope was narrowed is being split: its outcomes need the analyst's assignment.
        tasks[123]["criteria"]=["First result."]
        self.assertEqual(split_gaps([source],[],tasks,outcomes,"o/r")[0]["issue"],123)
        tasks[123]["criteria"]=source["criteria"]
        # A Task that is gone from the Requirement was split, and the analyst's report assigns its outcomes.
        tasks[123]["state"]="closed"
        self.assertEqual(split_gaps([source],[],tasks,outcomes,"o/r"),
                         [dict(issue=123,reason="missing split assignment for the original assessment")])
        del tasks[123]
        self.assertEqual(split_gaps([source],[],tasks,outcomes,"o/r")[0]["issue"],123)

    def test_open_original_can_transfer_all_work_but_cannot_supply_any_parent_coverage(self):
        self.tasks[2814]=dict(self.tasks[2808],number=2814)
        self.tasks[2808]=dict(self.tasks[2808],criteria=self.original["criteria"])
        self.assignment["owners"][0]["task"]=2814
        context=dict(repository="o/r",digest="d",feature=dict(number=1),requirement=dict(number=2,criteria=["Clean up."]),
                     tasks=list(self.tasks.values()),size=dict(ready=True),questions=[])
        outcomes=[dict(issue=n,results=["one"]) for n in (2,2812,2814)]
        outcomes.append(dict(issue=2808,results=self.original["outcomes"]))
        target=dict(task=2808,criterion=1)
        report=dict(digest="d",outcomes=outcomes,questions=[],gaps=[],splitCoverage=[self.assignment],
                    criteria=[dict(criterion=1,expected="The runner exits.",implementation=[target],verification=[target],
                                   existing=dict(implementation=[],verification=[]))])
        def check():
            return evaluate(context,report,self.fail,split_sources=[self.original])
        self.assertFalse(check()["ready"])
        target["task"]=2814
        self.assertEqual(check()["splitDeliveries"],{2808:[2812,2814]})

    def test_removed_aggregate_needs_native_closure_and_its_old_number_cannot_reenter_development(self):
        self.tasks[2814]=dict(self.tasks.pop(2808),number=2814)
        self.outcomes[2814]=self.outcomes.pop(2808)
        self.assignment["owners"][0]["task"]=2814
        binding=dict(slug="o/r",root=".",project=dict(tracker=dict(requirementCoverage=True)))
        row=dict(number=2808,type=dict(name="Task"),state="open",url="https://api.github.com/repos/o/r/issues/2808")
        context=dict(tasks=list(self.tasks.values()))
        observed,=current_sources([self.original],context,binding,Mock(return_value=row))
        self.original=observed
        self.assertIn("retired",self.gaps([self.assignment])[0]["reason"])
        row["state"]="closed"
        self.original,=current_sources([observed],context,binding,Mock(return_value=row))
        self.assertEqual(self.gaps([self.assignment]),[])
        store=MemoryStore()
        store.state.update(project="o/r",owner=dict(machine="m"))
        store.state["stages"]["1945/requirement-review"]=["assessment"]
        for _ in range(2):
            record_transfers(dict(machine="m"),store,binding,lambda:True,1945,dict(id="assessment"),{2808:[2812,2814]})
        self.assertEqual(store.tip,1)
        result=task_review(dict(machine="m"),store,binding,2808,lambda:True,None,
                           ready=self.fail,review=self.fail)
        self.assertFalse(result["ready"])
        self.assertEqual(result["next"],"use-split-delivery-tasks")
        self.assertEqual(result["targets"],[2812,2814])
