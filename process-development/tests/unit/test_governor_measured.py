"""A delivery-review stop is the Governor's to rule: its case carries the section of what the process measured at the head,
fresh, and the review's last findings; and a stop held for process repair is put to it once for each kit release."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import stop_rulings
from kit.runtime.measured_facts import SECTION
from kit.runtime.plans import save_bytes
from kit.runtime.stop_rulings import STOP
import test_delivery_review_rerun as rerun
import test_review_stop_never_released as stops

SECTION_OF_STOP = {"head": rerun.HEAD, "gates": [dict(name="review-threads", result="failed", evidence="2 review threads, 1 unresolved")]}


class GovernorCaseMeasuredTests(unittest.TestCase):
    def setUp(self):
        self.helper = stops.NoStopLiftedTests("test_a_task_stopped_for_three_reviews_that_said_the_same_stays_stopped_and_no_review_is_launched")
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)
        self.state, self.task = self.helper.stalled()
        self.task.update(stage="owner-decision", ownerDecision=dict(governor=STOP, stage="delivery-review", asked="again2", receipt="again2",
                                                                   resume="development", stopped="the review was run again to its limit",
                                                                   reason="the review was run again to its limit"))

    def case(self, measured):
        words = lambda cfg, key: json.dumps(dict(thread=1, path="a", line=1, comment="c", reason="r"))
        return stop_rulings.case(dict(self.helper.cfg, project="o/r"), self.state, 12, self.task, self.task["ownerDecision"], words=words,
                                 load=lambda action: dict(observed="x"), measured=measured)

    def test_the_case_for_a_delivery_review_stop_carries_the_fresh_section_and_the_last_findings(self):
        seen = []
        def measured(cfg, state, issue, record, own):
            seen.append((issue, own["stage"]))
            return SECTION_OF_STOP
        facts = json.loads(self.case(measured)["evidence"])
        self.assertEqual(seen, [(12, "delivery-review")])
        self.assertEqual(facts["measuredByTheProcess"], dict(SECTION_OF_STOP, section=SECTION))
        self.assertIn("the QA record says BLOCKED", facts["lastFindings"])
        self.assertIn(SECTION, facts["question"])

    def test_a_measurement_that_cannot_be_made_is_said_in_the_case_and_never_stops_the_governor(self):
        def broken(cfg, state, issue, record, own):
            raise OSError("remote unreachable")
        facts = json.loads(self.case(broken)["evidence"])
        self.assertEqual(facts["measuredByTheProcess"]["gates"], [])
        self.assertIn("could not be measured", facts["measuredByTheProcess"]["reason"])
        self.assertIn("lastFindings", facts)

    def test_a_stop_of_another_stage_gets_no_such_section(self):
        self.task["ownerDecision"]["stage"] = "development"
        facts = json.loads(self.case(lambda *args: SECTION_OF_STOP)["evidence"])
        self.assertNotIn("measuredByTheProcess", facts)


class ReexaminedOncePerReleaseTests(unittest.TestCase):
    def test_a_delivery_review_stop_held_for_repair_is_put_to_the_governor_once_for_each_kit_release_and_not_otherwise(self):
        from kit.runtime import kit_refresh
        helper = stops.NoStopLiftedTests("test_a_task_stopped_for_three_reviews_that_said_the_same_stays_stopped_and_no_review_is_launched")
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        state, task = helper.stalled()
        with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
            task.update(stage="owner-decision", ownerDecision=dict(
                governor=STOP, stage="delivery-review", asked="again2", receipt="again2", resume="development", defect=True,
                stopped="the review was run again to its limit", reason="held for process repair"))
            task["ownerDecision"]["examined"] = stop_rulings.examined(state, 12)
            self.assertIsNone(stop_rulings.reexamine(state, 12, dict(task), 100), "the same release is not asked again")
        with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
            record = dict(task)
            said = stop_rulings.reexamine(state, 12, record, 200)
            self.assertIn("kit release changed", said)
            self.assertNotIn("defect", record["ownerDecision"])
            record["ownerDecision"] = dict(record["ownerDecision"], defect=True, examined=stop_rulings.examined(state, 12))
            self.assertIsNone(stop_rulings.reexamine(state, 12, record, 300), "once for the release, not every pass")
