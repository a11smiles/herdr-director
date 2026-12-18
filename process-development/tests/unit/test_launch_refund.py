"""A launch that fails before its worker starts is not a turn, and an adopted Task's status shows its criteria."""
import json
import tempfile
import unittest
from pathlib import Path

from kit.runtime import dispatch, issue_team
from kit.runtime.worker_receipts import action_area


def failed(key, at, **more):
    return dict(id=key, issue=7, stage="development", status="settled", disposition="not-delivered", transport="exec-refused",
                settledAt=at, **more)


class LaunchRefundTests(unittest.TestCase):
    def test_only_a_launch_no_terminal_ever_carried_is_unstarted(self):
        self.assertTrue(dispatch.unstarted(failed("a", 1)))
        for other in (failed("a", 1, terminal="t1"), dict(failed("a", 1), disposition="interrupted"),
                      dict(failed("a", 1), status="reserved"), dict(failed("a", 1), transport="send-claimed"), None, {}):
            self.assertFalse(dispatch.unstarted(other))

    def test_the_next_launch_waits_longer_after_each_failure_and_the_fifth_is_named_a_defect(self):
        state = dict(actions={"ok": dict(id="ok", status="settled", disposition="approved", terminal="t")})
        history = ["ok"]
        dispatch.launch_wait(state, history, 0)
        for run, wait in enumerate(dispatch.LAUNCH_WAITS + (900,), 1):
            key = f"f{run}"
            state["actions"][key] = failed(key, 1000, launchError="the checkout could not be made")
            history.append(key)
            dispatch.launch_wait(state, history, 1000 + wait)
            if wait:
                with self.assertRaises(dispatch.LaunchWaits) as refusal:
                    dispatch.launch_wait(state, history, 1000 + wait - 7)
                text = str(refusal.exception)
                self.assertIn(f"the last {run} launches of this stage failed before the worker started: the checkout could not be made", text)
                self.assertIn("next launch in 7 seconds", text)
                self.assertEqual("process defect" in text, run >= dispatch.LAUNCH_DEFECT)
        # a started turn in between ends the run
        state["actions"]["later"] = dict(id="later", status="settled", disposition="revision-required", terminal="t")
        dispatch.launch_wait(state, [*history, "later"], 1000)

    def test_an_adopted_tasks_status_shows_the_criteria_its_lead_was_granted(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="o/r", checkoutRoot=tmp)
            lead = "a" * 64
            state = dict(issueTeams={"7": lead})
            rows = [dict(criteria=["From the first worker"]), dict(), dict(criteria=["From the last worker"])]
            self.assertEqual(issue_team.granted_criteria(cfg, state, 7, rows), ["From the last worker"])
            self.assertEqual(issue_team.granted_criteria(cfg, dict(issueTeams={}), 7, []), [])
            grant = action_area(cfg, lead) / "grant"
            grant.mkdir(parents=True)
            (grant / "criteria.json").write_text(json.dumps(["One", "Two"]))
            self.assertEqual(issue_team.granted_criteria(cfg, state, 7, rows), ["One", "Two"])
            (grant / "criteria.json").write_text("not json")
            self.assertEqual(issue_team.granted_criteria(cfg, state, 7, rows), ["From the last worker"])


if __name__ == "__main__":
    unittest.main()
