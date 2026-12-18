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


def owed(channel, state, lead):
    """The step the idle-lead reminder would name."""
    return issue_team.owed_step(channel, state, lead)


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

    def lead_state(self, at=1000):
        lead = dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t1")
        asked = dict(lead="lead", nonce="n1")
        actions = dict(lead=lead, f1=failed("f1", at, epoch=1, baseMerge=dict(merge="m"), architectRequest=asked),
                       f2=failed("f2", at, epoch=1, baseMerge=dict(merge="m"), architectRequest=asked))
        return dict(epoch=1, actions=actions, stages={"7/development": ["f1", "f2"]}, issueTeams={"7": "lead"},
                    migrationInventory={"7": dict(pr=9, head="h")}), lead

    def test_the_process_launches_again_a_prepared_merge_whose_launch_never_started(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from kit.runtime.effects import NotDelivered, team_request
        state, lead = self.lead_state()
        channel = SimpleNamespace(enabled=lambda: True)
        seen = []
        def merge(ch, issue):
            seen.append((issue, team_request.get()))
            return dict(id="new", status="launched")
        wait = dispatch.LAUNCH_WAITS[1]
        self.assertEqual((issue_team.unstarted_run(state, 7), issue_team.launch_waits(state, 7, clock=lambda: 1000 + wait - 1)), (2, True))
        self.assertFalse(issue_team.retry_unstarted_launch(channel, state, lead, clock=lambda: 1000 + wait - 1, merge=merge))
        self.assertTrue(issue_team.retry_unstarted_launch(channel, state, lead, clock=lambda: 1000 + wait, merge=merge))
        # it is sent for the lead that asked for it, and the request context does not outlive the call
        self.assertEqual((seen, team_request.get()), ([(7, dict(lead="lead", nonce="n1"))], None))
        self.assertTrue(issue_team.retry_unstarted_launch(channel, state, lead, clock=lambda: 2000, merge=Mock(side_effect=NotDelivered("again"))))
        never = Mock()
        for change in (lambda s: s["actions"]["f2"].update(terminal="t9"), lambda s: s["actions"]["f2"].pop("baseMerge"),
                       lambda s: s["actions"]["f2"].update(architectRequest=dict(lead="other", nonce="n")),
                       lambda s: s["actions"].update(open=dict(id="open", issue=7, stage="qa", status="launched")),
                       lambda s: s["issueTeams"].update({"7": "other"})):
            other, lead = self.lead_state()
            change(other)
            self.assertFalse(issue_team.retry_unstarted_launch(channel, other, lead, clock=lambda: 9000, merge=never))
        self.assertFalse(issue_team.retry_unstarted_launch(SimpleNamespace(enabled=lambda: False), state, lead, clock=lambda: 9000, merge=never))
        never.assert_not_called()

    def test_a_lead_is_told_afresh_once_a_launch_that_was_refused_is_allowed_again(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        state, lead = self.lead_state()
        channel = SimpleNamespace(cfg=dict(targets={}))
        step = dict(next="correct-existing-pr-base", reason="PR #9 no longer merges.")
        with patch.object(issue_team, "team_status", return_value=dict(nextAction=step, role="developer", stage="development")):
            with patch.object(issue_team.time, "time", lambda: 1000 + dispatch.LAUNCH_WAITS[1] - 1):
                self.assertIsNone(owed(channel, state, lead))
            with patch.object(issue_team.time, "time", lambda: 5000):
                told = owed(channel, state, lead)
                self.assertTrue(told.startswith("correct-existing-pr-base: PR #9 no longer merges."))
                self.assertIn("an earlier refusal of this step no longer holds: the last 2 launches failed before the worker started", told)
                state["actions"]["f2"]["terminal"] = "t9"
                self.assertEqual(owed(channel, state, lead), "correct-existing-pr-base: PR #9 no longer merges.")

    def test_a_pr_parked_on_a_count_that_included_launches_that_never_started_is_released_without_asking(self):
        from unittest.mock import Mock
        from kit.runtime import owner_park
        from test_effects import MemoryStore
        from test_owner_park import HEAD, spent

        def advance(store, ask):
            return owner_park.park_exhausted({}, store, dict(slug="o/r", root="."), store.read()[1], lambda: True, post=Mock(),
                                             head=Mock(return_value=HEAD), clock=lambda: 500, ask=ask)
        def parked_store(never_started):
            store = MemoryStore()
            state = spent(store, turns=6)
            for n in range(never_started):
                state["actions"][f"qa{n}"].update(disposition="not-delivered", transport="exec-refused")
            state["actions"]["lead"].update(status="settled", disposition="owner-decision")
            state["migrationInventory"]["7"]["ownerDecision"] = dict(pr=81, head=HEAD, stage="qa", reason=owner_park.LIMIT, at=1,
                                                                     noticed=True, alert="q1")
            return store
        store, ask = parked_store(5), Mock()
        self.assertEqual(dispatch.turns_used(store.state, "7/qa"), 1)
        self.assertTrue(advance(store, ask))
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual(("ownerDecision" in entry, entry["slotWait"], entry["slotResumed"], entry["row"]["resumedBy"], owner_park.parked(entry)),
                         (False, 500, True, "turns-recounted", False))
        ask.assert_not_called()
        # a stage that really is used up, and a park its owner chose to keep, both stand
        for never_started, held in ((1, False), (5, True)):
            store = parked_store(never_started)
            store.state["migrationInventory"]["7"]["ownerDecision"].update(held=held, checkedAt=500)
            advance(store, ask)
            self.assertTrue(owner_park.parked(store.state["migrationInventory"]["7"]), (never_started, held))


if __name__ == "__main__":
    unittest.main()
