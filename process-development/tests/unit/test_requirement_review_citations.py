import unittest
from unittest.mock import patch

from kit.runtime import foresee, wait_faults
from kit.runtime.dispatch import Refused
from kit.runtime.requirement_review import criterion_delivery_gaps, numbered_criteria


class RequirementReviewCitationTests(unittest.TestCase):
    """Requirement #131: the review cited Task #852's criterion by its text, and the refusal said only '1 to 1'."""
    TEXT='Given an item that was deleted, when they open it, then the page shows "This isn\'t available".'

    def row(self,criterion):
        return dict(criterion=1,expected="The page shows it.",implementation=[dict(task=852,criterion=criterion)],
                    verification=[dict(task=852,criterion=1)],existing=dict(implementation=[],verification=[]))

    def test_a_criterion_cited_by_its_text_is_refused_with_the_number_and_the_valid_choices(self):
        tasks={852:dict(criteria=[self.TEXT])}
        with self.assertRaises(Refused) as caught:
            criterion_delivery_gaps(131,1,self.row(self.TEXT),tasks,set(),lambda ref:None)
        said=str(caught.exception)
        self.assertIn("never its text",said)
        self.assertIn("whole number 1 to 1",said)
        self.assertIn("1: Given an item that was deleted",said)
        self.assertEqual(criterion_delivery_gaps(131,1,self.row(1),tasks,set(),lambda ref:None),[])

    def test_the_packet_numbers_each_direct_tasks_criteria_as_the_validator_counts_them(self):
        context=dict(tasks=[dict(number=852,criteria=[self.TEXT]),dict(number=843,criteria=["a","b"])])
        self.assertEqual(numbered_criteria(context),{"852":[dict(criterion=1,text=self.TEXT)],
                                                     "843":[dict(criterion=1,text="a"),dict(criterion=2,text="b")]})


class SeatWaitReadingTests(unittest.TestCase):
    def test_a_registered_task_with_every_seat_taken_waits_for_a_seat_and_is_no_unknown_fault(self):
        state=dict(tasks={"843":dict(stage="plan",active=None)},landedTasks={},migrationInventory={})
        with patch.object(foresee,"standing",return_value=("unseated","no lead and not in the slot queue")), \
                patch.object(foresee,"seats_taken",return_value=3):
            row=foresee.waiting_row(state,"843",1000,3)
        self.assertIn("waits for a free seat (3 of 3 taken)",row["reason"])
        self.assertIsNone(wait_faults.classify(row,state["tasks"]["843"],state,False,3))
        with patch.object(foresee,"standing",return_value=("unseated","no lead and not in the slot queue")), \
                patch.object(foresee,"seats_taken",return_value=2):
            free=foresee.waiting_row(state,"843",1000,3)
        self.assertEqual(wait_faults.classify(free,state["tasks"]["843"],state,False,3)[0],"unknown")


if __name__=="__main__":
    unittest.main()
