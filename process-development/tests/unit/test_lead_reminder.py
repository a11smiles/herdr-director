"""A lead that sits idle while its Task waits on it is told what the Task waits on, and that step also wakes it."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import issue_team
from kit.runtime.idle_worker import REMIND_AFTER
from test_effects import MemoryStore


def step_of(channel, state, lead):
    return issue_team.owed_step(channel, state, lead)


class LeadReminderTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "outbox").mkdir()
        (self.area / "grant/team-replies").mkdir(parents=True)
        self.store = MemoryStore()
        state = self.store.state
        state["owner"] = dict(machine="m", terminal="director")
        self.lead = dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t2", acknowledgedAt=100)
        state["actions"]["lead"] = self.lead
        state["issueTeams"] = {"7": "lead"}
        state["tasks"] = {"7": dict(stage="completion", active=None)}
        self.channel = SimpleNamespace(cfg=dict(worktree="/w", machine="m", targets=dict(completion=dict(role="architect"))),
                                       store=self.store, enabled=lambda: True)
        self.status = dict(stage="completion", role="architect", nextAction=None, selfStage=True)
        self.sent = []
        self.now = 10_000
        self.idle = dict(state="live", address="t2", status=dict(state="done"), status_ms=9_000_000)

    def remind(self):
        state = self.store.read()[1]
        with patch.object(issue_team, "team_status", return_value=self.status), \
                patch.object(issue_team, "worker_launch_parent", return_value="director"):
            return issue_team.remind_idle_lead(self.channel, self.area, state, state["actions"]["lead"], clock=lambda: self.now,
                                               observe=lambda *a: self.idle, send=lambda *a: self.sent.append(a))

    def test_the_step_a_lead_owes_is_named_and_a_step_held_elsewhere_is_not(self):
        state = self.store.state
        owed = lambda: (lambda: step_of(self.channel, state, self.lead))()
        with patch.object(issue_team, "team_status", side_effect=lambda *a: self.status):
            self.assertEqual(owed(), "dispatch completion with process-director dispatch-role 7 architect")
            self.status = dict(self.status, nextAction=dict(next="dispatch-review-of-delivered-head", reason="Dispatch  qa\nnow."))
            self.assertEqual(owed(), "dispatch-review-of-delivered-head: Dispatch qa now.")
            for held in ("route-owner-decision", "await-existing-pr-ci"):
                self.status = dict(self.status, nextAction=dict(next=held))
                self.assertIsNone(owed())
            self.status = dict(stage="verify-task-completion", role=None, nextAction=None)
            self.assertIsNone(owed())
            state["actions"]["own"] = dict(id="own", issue=7, stage="completion", status="launched", epoch=1, terminal="t2",
                                           architectRequest=dict(lead="lead", selfStage="completion"))
            self.assertEqual(owed(), "your completion assignment own is ready in this session: read "
                                     "/run/process-grant/team-stages/own/brief.txt, carry it out and settle it")
            state["actions"]["own"].update(terminal="t9", architectRequest=dict(lead="lead"))
            self.assertIsNone(owed())
            state["actions"].pop("own")
            state["tasks"] = {}
            self.assertIsNone(owed())

    def test_a_step_that_appears_for_an_idle_lead_that_had_none_is_told_at_once(self):
        # As it stood for #413: seated before its completion was measured, its lead stopped with no step named.
        owed, self.status = self.status, dict(stage="verify-task-completion", role=None, nextAction=None)
        self.now = 9_000 + 30
        self.assertFalse(self.remind())
        self.status = owed
        self.now += 60
        self.assertTrue(self.remind())
        self.assertIn("waits on you: dispatch completion with process-director dispatch-role 7 architect", self.sent[0][1])
        # It is one of the two reminders of that step: the next comes at the idle interval, as before.
        self.assertFalse(self.remind())
        self.assertEqual(self.store.state["actions"]["lead"]["idleReminders"]["count"], 1)
        # A lead that is working is not interrupted with it.
        self.setUp()
        self.status = dict(stage="verify-task-completion", role=None, nextAction=None)
        self.assertFalse(self.remind())
        self.status, self.idle = owed, dict(self.idle, status=dict(state="working"))
        self.assertFalse(self.remind())

    def test_an_idle_lead_is_reminded_twice_for_a_step_and_again_for_the_next_step(self):
        # A lead seated with its step already owed is told it in the first check that finds it idle: its time for
        # the step counts from there. The reminders after that keep the idle interval.
        self.now = 9_000 + 1
        self.assertTrue(self.remind())
        self.assertEqual(self.store.state["actions"]["lead"]["idleReminders"]["first"], self.now)
        self.now += REMIND_AFTER - 1
        self.assertFalse(self.remind())
        self.now += 1 - REMIND_AFTER
        terminal, text = self.sent[0]
        self.assertEqual(terminal, "t2")
        self.assertTrue(text.startswith("resume. Task #7 waits on you: dispatch completion with process-director dispatch-role 7 architect."))
        self.assertFalse(self.remind())
        self.now += REMIND_AFTER
        self.assertTrue(self.remind())
        self.now += 1799
        self.assertFalse(self.remind())
        self.assertEqual(self.store.state["actions"]["lead"]["idleReminders"]["count"], 2)
        with self.subTest("a step still owed is named again every half hour: the seat is never held in silence"):
            self.now += 1
            self.assertTrue(self.remind())
            self.assertFalse(self.remind())
            self.assertEqual(self.store.state["actions"]["lead"]["idleReminders"]["count"], 3)
            self.sent.pop()
            self.now += REMIND_AFTER
        self.assertEqual(self.store.state["actions"]["lead"]["status"], "acknowledged")
        self.status = dict(self.status, nextAction=dict(next="dispatch-verified-correction"))
        self.assertTrue(self.remind())
        self.assertEqual((len(self.sent), self.store.state["actions"]["lead"]["idleReminders"]["count"]), (3, 1))

    def test_a_lead_that_works_waits_on_the_broker_or_owes_nothing_is_left_alone(self):
        self.now = 50_000
        cases = dict(working=lambda: self.idle.update(status=dict(state="working")),
                     waiting=lambda: (self.area / "outbox/request-n1").write_text("{}"),
                     nothing=lambda: setattr(self, "status", dict(stage="qa", role=None, nextAction=None)),
                     limited=lambda: self.store.state["actions"]["lead"].update(rateHolds=dict(a=dict(wakeAt=1))),
                     disabled=lambda: setattr(self.channel, "enabled", lambda: False),
                     unreadable=lambda: setattr(self, "status", dict()))
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                self.now = 50_000
                change()
                self.assertFalse(self.remind())
                self.assertEqual(self.sent, [])
        self.setUp()
        self.now = 50_000
        (self.area / "outbox/request-n1").write_text("{}")
        (self.area / "grant/team-replies/n1").write_text("{}")
        self.assertFalse(issue_team.unanswered_request(self.area))
        self.assertTrue(self.remind())

    def test_the_owed_step_is_a_wake_cue_of_its_own(self):
        state = self.store.state
        state["actions"]["settled"] = dict(id="settled", issue=7, stage="qa", status="settled", epoch=1,
                                           architectRequest=dict(lead="lead"))
        channel = SimpleNamespace(cfg=self.channel.cfg, enabled=lambda: True, store=Mock())
        channel.store.read.return_value = ("tip", state)
        with patch("kit.runtime.herdr.find_launch", return_value="t2"), \
                patch("kit.runtime.herdr.worker_launch_parent", return_value="director"), \
                patch.object(issue_team, "team_status", side_effect=lambda *a: self.status), \
                patch("kit.runtime.issue_team.subprocess.run") as send:
            wake = lambda: issue_team.wake_architect(channel, self.area, state, self.lead)
            wake()
            wake()
            self.assertEqual(send.call_count, 1)
            self.status = dict(self.status, nextAction=dict(next="correct-task-metadata"))
            wake()
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args.args[0], ["hc", "send", "t2", "resume"])
            self.status = dict()
            wake()
            self.assertEqual(send.call_count, 3)


if __name__ == "__main__":
    unittest.main()
