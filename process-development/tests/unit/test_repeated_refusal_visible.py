"""A stop held for a refusal that was told twice is visible as a process fix: who ruled, the words, the broker's under-work
output, the wait fault and one line in the log; and no backlog issue is asked for."""
import contextlib
import io
import unittest

from kit.runtime import foresee
from kit.runtime.stop_rulings import HOLD, RESUME_TURNS
from test_repeated_refusal import OMITS, refused_task
from test_stop_rulings import harness, ruled

SAID = "Task #7 held for process repair: its refinement turn was refused twice with the same words: "


def held_task(test, *texts, choice=RESUME_TURNS, **options):
    """The log of two passes over a Task whose stop was ruled on, the store, and the rows the owner sees a day later."""
    cfg, store = harness(test, refused_task(*texts))
    log = io.StringIO()
    with contextlib.redirect_stderr(log):
        ruled(cfg, store, choice, **options)
        ruled(cfg, store, choice, now=9000, **options)
    return log.getvalue(), store, foresee.under_work(store, now=20 + 3 * 3600)


class VisibleHoldTests(unittest.TestCase):
    def test_the_process_hold_names_who_ruled_and_the_words_and_is_a_process_fix(self):
        log, store, view = held_task(self, OMITS, OMITS)
        row = store.state["tasks"]["7"]["governorRulings"][-1]
        self.assertEqual((row["ruledBy"], row["refusal"]), ("process", OMITS))
        fixes = [one for one in view["processFix"] if one["issue"] == 7]
        self.assertEqual(len(fixes), 1)
        self.assertIn("held for process repair: its refinement turn was refused twice with the same words: " + OMITS[:100], fixes[0]["reason"])
        self.assertEqual(store.state.get("incidentalFindings", {}), {}, "no backlog issue is asked for")

    def test_the_wait_fault_says_it_and_the_log_says_it_once(self):
        log, store, view = held_task(self, OMITS, OMITS)
        faults = [one for one in view["waitFaults"] if one["issue"] == 7 and one["kind"] == "process-repair"]
        self.assertEqual(len(faults), 1)
        self.assertIn(SAID + OMITS[:100], faults[0]["reason"])
        self.assertEqual(log.count(SAID + OMITS), 1, log)

    def test_a_governor_hold_kept_after_a_refusal_is_recorded_as_the_governors_and_is_a_process_fix(self):
        log, store, view = held_task(self, "the data the broker requires is missing from the grant", choice=HOLD, closure="The grant lacks data.")
        row = store.state["tasks"]["7"]["governorRulings"][-1]
        self.assertEqual((row["ruledBy"], row["refusal"]), ("governor", "the data the broker requires is missing from the grant"))
        fixes = [one for one in view["processFix"] if one["issue"] == 7]
        self.assertEqual(len(fixes), 1)
        self.assertIn("the data the broker requires is missing from the grant", fixes[0]["reason"])


if __name__ == "__main__":
    unittest.main()
