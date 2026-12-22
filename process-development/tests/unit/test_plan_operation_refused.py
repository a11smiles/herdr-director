"""A Governor answer on a repeated-delivery-gate stop that the process finally refuses is recorded and held as a defect like any other."""
import unittest
from unittest.mock import patch

from kit.runtime import stop_rulings
from test_plan_operation_return import ISSUE, RETURN, stop, world
from test_stop_rulings import ruled


class RefusedAnswerTests(unittest.TestCase):
    def test_a_finally_refused_answer_is_recorded_and_the_stop_rests_as_a_defect_not_as_a_fault(self):
        cfg, store = world(self)
        stop(cfg, store)
        check = "governor ruling lacks an assigned criterion, next actor or closure condition: criterion"
        refused = dict(route="owner", reason="governor answer refused: " + check, refused=check, reasked=True)
        with patch.object(stop_rulings, "decide", lambda *args: dict(refused)):
            from io import StringIO
            from contextlib import redirect_stderr
            seen = StringIO()
            with redirect_stderr(seen):
                ruled(cfg, store, RETURN)
        task = store.read()[1]["tasks"][str(ISSUE)]
        self.assertNotIn("pending", seen.getvalue())
        self.assertEqual([row.get("closed") for row in task["governorRulings"]], [True])
        self.assertEqual((task["stage"], task["ownerDecision"]["defect"]), ("owner-decision", True))


if __name__ == "__main__":
    unittest.main()
