"""Task #433 (PR #700): the process's launch of the security review of the published head was lost, nothing launched it
again, the Task read as process-owned, and a seated lead answered its dispatch without a turn for two hours."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import foresee, task_security, wait_faults
from kit.runtime.dispatch import LaunchWaits, Refused
from kit.runtime.issue_team import delegate_security

HEAD, BASE, OLD = "c" * 40, "d" * 40, "9" * 40
EVIDENCE = "e" * 64
NOW = 1_797_858_000
# The review of one head and base has one identity: the hash of its project, issue, stage and cause (dispatch.reserve).
DEAD_ID = hashlib.sha256(json.dumps(["p", 433, "security", "security/" + EVIDENCE], separators=(",", ":")).encode()).hexdigest()


def dead(**fields):
    """The lost launch: reserved at 11:42, never sent, released as not-delivered (action 36698567f0)."""
    return dict(dict(id=DEAD_ID, issue=433, stage="security", cause="security/" + EVIDENCE, evidence=EVIDENCE, head=HEAD,
                     reviewBase=BASE, status="settled", disposition="not-delivered", transport="exec-refused", ordinal=6,
                     epoch=11, reservedAt=NOW - 4000, settledAt=NOW - 3900, launchError="the launch was recorded and never sent"),
                **fields)


def world(*reviews, seated=True):
    lead = dict(id="lead", issue=433, stage="issue-team", status="acknowledged" if seated else "settled", epoch=11, acknowledgedAt=NOW - 3000)
    actions = {row["id"]: row for row in reviews}
    actions["lead"] = lead
    task = dict(stage="verify-task-completion", active=None, publication=dict(pr=700, head=HEAD), slotEpoch=11,
                completionCheck=dict(head=HEAD, next="review-task-security", pr=700),
                securityReview=dict(action="old", head=OLD, base=BASE, verdict="fail"))
    return dict(project="p", epoch=11, owner=dict(machine="m"), landedTasks={}, slotLent={}, issueTeams={"433": "lead"},
                stages={"433/security": [row["id"] for row in reviews]}, actions=actions, tasks={"433": task})


def place(state):
    return foresee.standing(state, 433, NOW, None)[0]


class InHandTests(unittest.TestCase):
    def test_a_lost_launch_is_no_review_in_hand_but_a_review_out_or_settled_with_a_verdict_is(self):
        self.assertNotEqual(place(world(dead(), seated=False)), "process", "nothing is out and nothing is settled")
        self.assertNotEqual(place(world(dead(id="x", disposition="interrupted", transport="send-claimed", terminal="t9"), seated=False)), "process")
        for label, row in (("reserved", dict(id="r", status="reserved", disposition=None, transport="not-sent")),
                           ("settled with a verdict", dict(id="s", disposition="revision-required", transport="send-claimed",
                                                           terminal="t9", assessment="a" * 64))):
            with self.subTest(label):
                self.assertEqual(place(world(dead(**row), seated=False)), "process")


class RelaunchTests(unittest.TestCase):
    def admit(self, state):
        packet = dict(issue=433, pr=700, head=HEAD, base=BASE)
        return task_security.admit_security(state, 433, "security", "security/" + EVIDENCE, 11, packet=packet, evidence=EVIDENCE)

    def test_the_lost_launch_is_launched_again_as_a_new_uncounted_turn_and_the_new_one_is_not_launched_twice(self):
        state = world(dead())
        again = self.admit(state)
        self.assertNotEqual(again["id"], DEAD_ID)
        self.assertEqual((again["status"], again["head"], again["reviewBase"]), ("reserved", HEAD, BASE))
        self.assertEqual(state["stages"]["433/security"], [DEAD_ID, again["id"]])
        self.assertEqual(self.admit(state)["id"], again["id"], "the same request while it is out is that turn")

    def test_a_second_lost_launch_waits_before_the_third_instead_of_looping(self):
        state = world(dead())
        first = self.admit(state)
        state["actions"][first["id"]].update(dead(id=first["id"], settledAt=int(__import__("time").time())))
        with self.assertRaises(LaunchWaits):
            self.admit(state)


class DispatchTests(unittest.TestCase):
    def test_a_dispatch_made_while_the_relaunch_waits_is_answered_with_the_wait_and_not_refused(self):
        state = world(dead())
        channel = Mock()
        channel.cfg = dict(witness="/w/head", worktree="/w", machine="m")
        channel.enabled.return_value = True
        channel.store.read.return_value = (1, state)
        def waits(*args):
            raise LaunchWaits("the last 2 launches of this stage failed before the worker started")
        with patch("kit.runtime.config.project_binding", return_value={}), patch("kit.runtime.reviewer_launch.run_task_security", waits):
            answer = delegate_security(channel, state, 433)
        self.assertEqual((answer["next"], answer["head"]), ("await-security-launch", HEAD))
        self.assertNotIn("id", answer)
        with patch("kit.runtime.config.project_binding", return_value={}), \
                patch("kit.runtime.reviewer_launch.run_task_security", Mock(side_effect=Refused("security requires the independent model"))):
            with self.assertRaises(Refused):
                delegate_security(channel, state, 433)


class SilenceTests(unittest.TestCase):
    def faults(self, state, now):
        rows = [row for row in foresee.waiting(state, now, 3) if row["issue"] == 433]
        return wait_faults.faults(state, rows, now, 3, {}, {})

    def test_a_seated_lead_that_moves_nothing_for_a_step_owed_to_a_team_is_a_wait_fault_after_its_bound(self):
        state = world(dead())
        self.assertEqual(self.faults(state, NOW - 3000 + 600), [])
        found = self.faults(state, NOW)
        self.assertEqual([(row["kind"], row["issue"], row["bound"]) for row in found], [("lead-unmoved", 433, 30)])
        self.assertIn("past its 30-min bound", found[0]["text"])
        # a review that is out is the worker's turn, not a silent lead
        out = dead(id="out", status="launched", disposition=None, transport="send-claimed", terminal="t9")
        self.assertEqual(self.faults(world(out), NOW + 100000), [])
