import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from kit.runtime import places
from kit.runtime.train_slots import build_deferral

BUILD = "o/r/train-build/2026-12-22T%s:17:00+00:00"
APPROVED = datetime(2026, 12, 22, 3, 5, tzinfo=timezone.utc).timestamp()


def state(**builds):
    review = dict(issue=412, stage="delivery-review", status="settled", disposition="approved", pr=442, head="h", settledAt=APPROVED + 4 * 3600)
    return dict(actions=dict(review=review), jobs={BUILD % hour: dict(job="train-build", **row) for hour, row in builds.items()})


def place(at, **builds):
    with patch.object(places, "now", lambda: at, create=True):
        return places.ready_place(state(**builds), 412, 442, "h")[1]


class ReadyNamesTheNextRealBuild(unittest.TestCase):
    def test_it_names_the_next_build_after_now_not_an_hour_after_the_last_recorded_one(self):
        at = datetime(2026, 12, 22, 7, 40, tzinfo=timezone.utc)
        self.assertEqual(place(at, **{"06": dict(state="complete")}), "Ready: waits for the next train build (08:17 UTC)")
        self.assertEqual(place(at, **{"04": dict(state="complete")}), "Ready: waits for the next train build (08:17 UTC); "
                                                                       "the last recorded build, 04:17 UTC, is hours old")

    def test_a_last_build_that_failed_or_never_finished_is_said_plainly(self):
        at = datetime(2026, 12, 22, 7, 40, tzinfo=timezone.utc)
        self.assertEqual(place(at, **{"06": dict(state="reserved", fault="ModuleNotFoundError at director.py")}),
                         "Ready: waits for the next train build (08:17 UTC); the 06:17 UTC build failed (ModuleNotFoundError at director.py)")
        self.assertEqual(place(at, **{"06": dict(state="reserved")}),
                         "Ready: waits for the next train build (08:17 UTC); the 06:17 UTC build did not finish")


class ACompletedPromotionReservesNothing(unittest.TestCase):
    def test_a_promotion_that_already_ran_does_not_defer_the_builds_before_its_slot(self):
        from test_train_slots import BINDING, PROMOTION
        early = "o/r/train-build/2026-12-21T01:17:00+00:00"
        self.assertIsNone(build_deferral(BINDING, {"jobs": {PROMOTION: dict(state="complete")}}, early))
        self.assertIn("has reserved its slot", build_deferral(BINDING, {"jobs": {PROMOTION: dict(state="reserved")}}, early))
