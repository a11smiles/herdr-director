"""A correction turn that delivered and was refused is no lost turn: it counts, and the same refusal twice releases the gaps.

Live shape: the analyst reported "no description change is owed", every settlement was refused with the one same sentence
(`lastRefusal`, no `receiptRefusal`), the worker went idle and its turn ended `interrupted`/`idleClosed`. That was read as "no
worker delivered", the turn was taken off the count, and the same correction was sent again for ever. A refused turn counts toward
the bounds; two in a row refused with the identical refusal release the held Task (once, as at the bound) and a fresh review is due."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest

from kit.runtime import idle_worker, requirement_correction as rc, undelivered
from test_requirement_correction import NUMBERED, REVIEW, verdict as reviewed
from test_requirement_undelivered_turns import StoppedCase

REFUSAL = "criteria correction differs from its measured Requirement or assignment"


def verdict():
    """The review's verdict with the Requirement's criteria already numbered (the process numbers them once, in the first turn)."""
    found = reviewed()
    return dict(found, gaps=[g for g in found["gaps"] if g["reason"] != rc.UNWRITTEN], questionRoutes=[])


class RefusedCase(StoppedCase):
    def setUp(self):
        super().setUp()
        self.bodies[32] = NUMBERED

    def refuse(self, text=REFUSAL):
        """The worker's settle was refused and it then went idle: the process ends the turn as idle_worker does."""
        row = self.turn()
        row.update(status="acknowledged", terminal="t9", lastRefusal=text)
        idle_worker.end_turn(self.store.state, row, self.now, False)

    def again(self):
        self.step()
        self.bodies[601] = self.bodies[601] + "\nNote.\n"
        return self.step(verdict())


class RefusedTurnTests(RefusedCase):
    def test_a_refused_turn_that_ended_idle_is_not_lost_and_is_not_taken_off_the_count(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.refuse()
        self.assertFalse(undelivered.lost(self.turn()))
        self.step()
        self.assertEqual((self.row()["turns"], self.row().get("lostActions", []), self.row()["undelivered"]), (1, [], 0))

    def test_the_second_turn_in_a_row_refused_with_the_identical_refusal_releases_the_gaps_and_sends_nothing_more(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.refuse()
        self.assertEqual(self.again(), rc.CORRECTING)
        self.refuse()
        self.assertEqual(self.again(), rc.OWNER)
        self.assertEqual(len(self.sent), 2, "no third turn is sent for the same refusal")
        row = self.row()
        self.assertIn(601, row["faultIssues"], "the Task the gap named no longer holds")
        self.assertEqual(row["reviewAfresh"], REVIEW, "a fresh review is due")
        findings = list(self.store.state["incidentalFindings"].values())
        self.assertEqual([f["status"] for f in findings], ["awaiting-architect"])
        self.assertEqual(self.again(), rc.OWNER)
        self.assertEqual((len(self.sent), len(self.store.state["incidentalFindings"])), (2, 1), "released once, and quiet after")

    def test_one_refusal_and_then_a_delivered_correction_is_not_released(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.refuse()
        self.assertEqual(self.again(), rc.CORRECTING)
        self.settle(None, disposition="revision-required")
        self.assertEqual(self.again(), rc.CORRECTING)
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn("faultIssues", self.row())

    def test_two_refusals_with_different_words_are_not_the_same_refusal(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.refuse()
        self.assertEqual(self.again(), rc.CORRECTING)
        self.refuse("a corrected description of #601 dropped a section it had")
        self.assertEqual(self.again(), rc.CORRECTING)
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn("faultIssues", self.row())


class OwedAnswerTests(RefusedCase):
    def test_an_owner_answer_with_tries_left_is_dispatched_again_after_two_identical_refusals(self):
        owed = reviewed()
        owed = dict(owed, gaps=[g for g in owed["gaps"] if g["reason"] != rc.UNWRITTEN])
        self.assertEqual(self.step(owed), rc.CORRECTING)
        self.refuse()
        self.step()
        self.bodies[601] = self.bodies[601] + "\nNote.\n"
        self.assertEqual(self.step(owed), rc.CORRECTING)
        self.refuse()
        self.step()
        self.bodies[601] = self.bodies[601] + "\nNote 2.\n"
        self.assertEqual(self.step(owed), rc.CORRECTING, "the owner's answer has tries left: it is never released")
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn("faultIssues", self.row())


class SameTextRefusedTests(RefusedCase):
    def test_a_single_refusal_of_a_turn_that_ended_idle_does_not_resolve_the_correction_for_unchanged_text(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.refuse()
        self.step()
        self.assertEqual(self.step(verdict()), rc.CORRECTING, "one refusal never releases the gaps")
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("faultIssues", self.row())


class LostTurnTests(RefusedCase):
    def test_a_turn_no_worker_delivered_is_still_taken_off_the_count_and_sent_again(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.stop()
        self.assertTrue(undelivered.lost(self.turn()))
        self.step()
        self.assertEqual((self.row()["turns"], self.row()["undelivered"]), (0, 1))
        self.assertEqual(self.again(), rc.CORRECTING)
        self.assertEqual(len(self.sent), 2)


if __name__ == "__main__":
    unittest.main()
