"""A dispatch its lead owes and does not send is sent by the process, and a lifted refusal is named to the lead."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import issue_team
from kit.runtime.dispatch import Refused

STEP = "dispatch plan with process-director dispatch-role 7 plan-reviewer"
KEY = hashlib.sha256(STEP.encode()).hexdigest()[:16]
IDLE = dict(state="live", address="t2", status=dict(state="done"), status_ms=9_000_000)


class OwedDispatchTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "outbox").mkdir()
        (self.area / "grant/team-replies").mkdir(parents=True)
        self.lead = dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t2",
                         acknowledgedAt=100, idleReminders=dict(step=KEY, count=1, at=9_000))
        self.state = dict(owner=dict(machine="m", terminal="d"), actions=dict(lead=self.lead))
        self.channel = SimpleNamespace(cfg=dict(worktree="/w"), enabled=lambda: True)
        self.asked = []

    def send(self, step=STEP, now=10_000, info=IDLE, status=None, result=None):
        def member(channel, area, state, lead, packet):
            self.asked.append(packet)
            if isinstance(result, Exception):
                raise result
            return result or dict(id="newreview000000")
        with patch.object(issue_team, "owed_step", return_value=step), \
                patch.object(issue_team, "team_status", return_value=status or dict(selfStage=False)), \
                patch.object(issue_team, "member_request", side_effect=member):
            return issue_team.send_owed_dispatch(self.channel, self.area, self.state, self.lead, clock=lambda: now,
                                                 observe=lambda *a: info)

    def test_a_dispatch_its_idle_lead_did_not_send_is_sent_by_the_process(self):
        self.assertTrue(self.send())
        self.assertEqual([(p["operation"], p["issue"], p["role"]) for p in self.asked], [("dispatch-role", 7, "plan-reviewer")])
        with self.subTest("an answer that names no turn is not a sent dispatch and is not asked for every minute"):
            self.asked.clear()
            waits = dict(next="await-existing-pr-ci", pr=81, head="h" * 40)
            self.assertFalse(self.send(result=waits), "the idle seat rule and the reminder go on")
            self.assertFalse(self.send(result=waits))
            self.assertEqual(len(self.asked), 1)
            other = "dispatch qa with process-director dispatch-role 7 qa-analyst"
            self.lead["idleReminders"] = dict(step=hashlib.sha256(other.encode()).hexdigest()[:16], count=1, at=9_000)
            self.assertTrue(self.send(step=other), "a new step is sent again")
            self.assertEqual(len(self.asked), 2)
        with self.subTest("an answer that names another role's correction has that dispatch sent as well"):
            self.asked.clear()
            self.channel.__dict__.pop("owedUnmoved")
            answers = [dict(next="correct-existing-pr-ci", pr=81, head="h" * 40, role="developer"), dict(id="devturn00000000")]
            with patch.object(issue_team, "owed_step", return_value=other), \
                    patch.object(issue_team, "team_status", return_value=dict(selfStage=False)), \
                    patch.object(issue_team, "member_request", side_effect=lambda c, a, s, l, packet: self.asked.append(packet) or answers.pop(0)):
                self.assertTrue(issue_team.send_owed_dispatch(self.channel, self.area, self.state, self.lead, clock=lambda: 10_000,
                                                              observe=lambda *a: IDLE))
            self.assertEqual([p["role"] for p in self.asked], ["qa-analyst", "developer"])
            self.assertNotEqual(self.asked[0]["nonce"], self.asked[1]["nonce"])

        with self.subTest("the security review of a published head that finished within the request is a sent dispatch"):
            self.channel.__dict__.pop("owedUnmoved", None)
            done = dict(id="sec", issue=7, stage="security", status="settled", disposition="approved", acknowledgedAt=5, head="h" * 40)
            self.channel.store = SimpleNamespace(read=lambda: (1, dict(self.state, actions=dict(self.state["actions"], sec=done))))
            step = "dispatch security with process-director dispatch-role 7 codex-reviewer"
            self.lead["idleReminders"] = dict(step=hashlib.sha256(step.encode()).hexdigest()[:16], count=1, at=9_000)
            with patch("builtins.print") as said:
                self.assertTrue(self.send(step=step, result=dict(issue=7, stage="security", head="h" * 40, id="sec", sentNow=True)))
            self.assertIn("Dispatch for #7 (codex-reviewer) sent by the process for its idle lead: sec", said.call_args.args[0])
            del self.channel.store

    def test_a_working_lead_its_own_stage_and_a_step_that_needs_its_judgement_are_left_to_the_lead(self):
        working = dict(IDLE, status=dict(state="working"))
        self.assertFalse(self.send(info=working))
        self.assertFalse(self.send(status=dict(selfStage=True)))
        self.assertFalse(self.send(step="resolve-refused-handoff: the process refused the handoff"))
        self.assertFalse(self.send(step="dispatch-role: decide it", status=dict(selfStage=False, nextAction=dict(next="dispatch-role"))),
                         "a dispatch-role step that names no role is not the process's to send")
        (self.area / "outbox/request-n1").write_text("{}")
        self.assertFalse(self.send())
        self.assertEqual(self.asked, [])
        (self.area / "outbox/request-n1").unlink()
        with self.subTest("a dispatch with its role named is sent when it appears: no reminder comes first"):
            self.lead.pop("idleReminders")
            self.assertTrue(self.send(now=9_001))
            self.assertEqual([p["role"] for p in self.asked], ["plan-reviewer"])
        with self.subTest("the step a gate correction, a base merge or a risk verdict gives its lead names its role too"):
            self.asked.clear()
            gate = dict(next="dispatch-role", issue=7, role="developer", reason="the pull request's delivery gates failed")
            step = "dispatch-role: the pull request's delivery gates failed on the published head: 3 unresolved review comments"
            self.assertTrue(self.send(step=step, status=dict(selfStage=False, nextAction=gate)))
            self.assertEqual([(p["operation"], p["issue"], p["role"]) for p in self.asked], [("dispatch-role", 7, "developer")])
        with self.subTest("an answer that is a turn settled earlier sent nobody: it is no sent dispatch and is said once"):
            self.asked.clear()
            old = dict(id="oldturn00000000", status="settled", disposition="referred-to-owner", settledAt=5)
            with patch("sys.stderr") as said:
                self.assertFalse(self.send(result=old))
                self.assertFalse(self.send(result=old))
            self.assertEqual(len(self.asked), 1)
            self.assertEqual(sum("settled referred-to-owner earlier: no worker was sent" in call.args[0]
                                 for call in said.write.call_args_list), 1)

    def test_a_refusal_of_the_dispatch_the_process_sent_goes_to_the_stop(self):
        stopped = []
        with patch("kit.runtime.refused_handoff.stop_refused_dispatch", side_effect=lambda *a: stopped.append(a[2]["role"]) or True):
            self.assertTrue(self.send(result=Refused("this plan already has a review receipt")))
        self.assertEqual(stopped, ["plan-reviewer"])


class LiftedRefusalTests(unittest.TestCase):
    def test_a_lead_last_refused_is_told_the_refusal_no_longer_applies_and_the_command(self):
        with tempfile.TemporaryDirectory() as scratch:
            area = Path(scratch)
            (area / "grant/team-replies").mkdir(parents=True)
            self.assertEqual(issue_team.lifted_refusal(area, STEP), "")
            reply = area / "grant/team-replies/n1"
            reply.write_text(json.dumps(dict(nonce="n1", accepted=False, stop=dict(reason="this plan already has a review receipt"))))
            self.assertEqual(issue_team.lifted_refusal(area, STEP),
                             ". The refusal 'this plan already has a review receipt' no longer applies: run "
                             "process-director dispatch-role 7 plan-reviewer now")
            self.assertEqual(issue_team.lifted_refusal(area, "resolve-refused-handoff: x"), "")
            later = area / "grant/team-replies/n2"
            later.write_text(json.dumps(dict(nonce="n2", accepted=True, result=dict(nextAction=None, stage="plan"))))
            os.utime(later, (reply.stat().st_mtime + 5,) * 2)
            self.assertIn("no longer applies", issue_team.lifted_refusal(area, STEP))
            later.write_text(json.dumps(dict(nonce="n2", accepted=True, result=dict(id="sent"))))
            os.utime(later, (reply.stat().st_mtime + 5,) * 2)
            self.assertEqual(issue_team.lifted_refusal(area, STEP), "")
            later.unlink()
            reply.write_text(json.dumps(dict(nonce="n1", accepted=True, result={})))
            self.assertEqual(issue_team.lifted_refusal(area, STEP), "")


if __name__ == "__main__":
    unittest.main()
