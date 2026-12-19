"""A seat whose team does nothing for fifteen minutes is given to the next work, and a second idle turn at the same
step goes to the Governor."""
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import director, places, seat_yield
from kit.runtime.broker import CapacityFull

STEP = "dispatch plan with process-director dispatch-role 7 plan-reviewer"
NOW = 10_000
IDLE = dict(state="live", address="t2", status=dict(state="idle"), status_ms=(NOW - 100) * 1000)


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state = copy.deepcopy(state)


def seated(**task):
    lead = dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t2", acknowledgedAt=100)
    plan = dict(id="plan1", issue=7, stage="plan", status="settled", disposition="approved", epoch=1, settledAt=NOW - 1000)
    return dict(project="r", epoch=1, owner=dict(machine="m", terminal="d"), actions=dict(lead=lead, plan1=plan),
                issueTeams={"7": "lead"}, stages={"7/plan": ["plan1"]},
                tasks={"7": dict(stage="plan", slotEpoch=1, criteria=["AC1"], **task)})


class SeatYieldTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "outbox").mkdir()
        (self.area / "grant/team-replies").mkdir(parents=True)
        self.store = Store(seated())
        self.channel = SimpleNamespace(cfg=dict(worktree="/w"), enabled=lambda: True, store=self.store)
        self.closed, self.said = [], []

    def check(self, step=STEP, now=NOW, info=IDLE):
        state = self.store.read()[1]
        lead = state["actions"][state["issueTeams"]["7"]]
        with patch.object(seat_yield, "idle_step", return_value=step), \
                patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
            return seat_yield.yield_idle_seat(self.channel, self.area, state, lead, clock=lambda: now, observe=lambda *a: info,
                                              close=lambda cfg, live, lead: self.closed.append(lead["id"]), out=self.said.append)

    def test_an_idle_seat_yields_to_the_queue_and_selection_and_its_task_keeps_its_stage(self):
        self.store.state["tasks"]["9"] = dict(stage="development", slotWait=50, criteria=["AC1"])
        self.assertEqual(director.teamed_issues(self.store.state), {7})
        self.assertTrue(self.check())
        state = self.store.state
        task, lead = state["tasks"]["7"], state["actions"]["lead"]
        self.assertEqual((task["stage"], task["slotWait"], "slotResumed" in task, len(task["seatYields"])), ("plan", NOW, False, 1))
        self.assertEqual(task["seatYields"][0]["reason"], "yielded its seat after 15 idle minutes: " + STEP)
        self.assertEqual((lead["status"], lead["disposition"], self.closed), ("settled", "interrupted", ["lead"]))
        self.assertIn("stood down", self.said[0])
        self.assertEqual(director.teamed_issues(state), set())
        with patch.object(director.time, "time", return_value=NOW + 10):
            self.assertEqual(places.line_up(state), [9], "the queue and selection have the seat first")
        with patch.object(director.time, "time", return_value=NOW + seat_yield.REST):
            self.assertEqual(places.line_up(state), [9, 7], "then it waits at the back")
        with patch.object(director.time, "time", return_value=NOW + 10):
            with self.assertRaises(CapacityFull):
                director.require_slot(state, set(), 1, 7)
            director.require_slot(state, set(), 1, 9)
            state["tasks"].pop("9")
            director.require_slot(state, set(), 1)
            self.assertEqual(seat_yield.place_note(state["tasks"]["7"]), "; yielded its seat after 15 idle minutes: " + STEP + " (yielded 1 time)")
        with patch.object(director.time, "time", return_value=NOW + seat_yield.REST):
            director.require_slot(state, set(), 1, 7)
        self.assertIn("The step was: " + STEP, seat_yield.brief_note(state, 7))
        self.assertEqual(seat_yield.brief_note(seated(), 7), "")

    def test_a_seat_is_kept_while_anyone_works_it_or_the_process_holds_the_next_move(self):
        self.assertFalse(self.check(step=None), "the process holds the next move")
        self.assertFalse(self.check(info=dict(IDLE, status=dict(state="working"))))
        self.assertFalse(self.check(info=dict(IDLE, status_ms=(NOW - 20) * 1000)), "the lead stopped a moment ago")
        self.assertFalse(self.check(info=dict(IDLE, address="t9")))
        self.assertFalse(self.check(now=NOW - 200), "a turn settled less than fifteen minutes ago")
        (self.area / "outbox/request-n1").write_text("{}")
        self.assertFalse(self.check(), "the lead waits on the broker's answer")
        (self.area / "outbox/request-n1").unlink()
        state = self.store.state
        state["actions"]["dev"] = dict(id="dev", issue=7, stage="development", status="acknowledged", epoch=1, acknowledgedAt=1)
        self.assertFalse(self.check(), "a worker's turn is out")
        state["actions"].pop("dev")
        state["taskPRReviewAttempts"] = dict(a=dict(issue=7, running=True))
        self.assertFalse(self.check(), "the process runs a review of it")
        state.pop("taskPRReviewAttempts")
        state["actions"]["lead"]["rateHolds"] = dict(a=dict(at=1))
        self.assertFalse(self.check(), "the lead's account is rate-held")
        state["actions"]["lead"].pop("rateHolds")
        self.assertFalse(self.check(now=NOW - 950))
        state["tasks"]["7"]["correction"] = "c" * 64
        self.assertFalse(self.check(), "the broker saw the Task's state change, though no turn recorded it")
        self.assertEqual((state["actions"]["lead"]["status"], self.closed), ("acknowledged", []))
        self.assertTrue(self.check(now=NOW + seat_yield.IDLE_AFTER))

    def test_a_second_yield_at_the_same_step_with_nothing_changed_goes_to_the_governor(self):
        def reseat(state, name):
            task = state["tasks"]["7"]
            task.pop("slotWait")
            state["actions"][name] = dict(id=name, issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t2",
                                          acknowledgedAt=NOW + 500)
            state["issueTeams"]["7"] = name
        self.assertTrue(self.check())
        reseat(self.store.state, "lead2")
        later = NOW + 500 + seat_yield.IDLE_AFTER
        still = dict(IDLE, status_ms=(later - 100) * 1000)
        self.assertTrue(self.check(now=later, info=still))
        task = self.store.state["tasks"]["7"]
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["governor"], own["stage"], own["resume"], own["ask"]), ("owner-decision", "stop", "plan", "plan", False))
        self.assertIn("two leads in turn left the same step undone", own["reason"])
        self.assertEqual((self.store.state["actions"]["lead2"]["disposition"], "slotWait" in task), ("owner-decision", False))
        self.assertIn("the Governor rules on it", self.said[-1])
        with self.subTest("a Task whose state changed between yields again instead"):
            self.store.state = seated()
            self.assertTrue(self.check())
            reseat(self.store.state, "lead2")
            self.store.state["actions"]["plan2"] = dict(id="plan2", issue=7, stage="plan", status="settled", epoch=1,
                                                         disposition="revision-required", settledAt=NOW + 100)
            self.assertTrue(self.check(now=later, info=still))
            task = self.store.state["tasks"]["7"]
            self.assertEqual((task["stage"], len(task["seatYields"]), "ownerDecision" in task), ("plan", 2, False))
        with self.subTest("a stage the lead carried itself is ended with the seat and given to the next lead as the same step"):
            from kit.runtime.dispatch import idle_closed
            def own(state, name, lead):
                state["actions"][name] = dict(id=name, issue=7, stage="refinement", status="acknowledged", epoch=1, terminal="t2",
                                              cause="after/x", acknowledgedAt=NOW - 1000, architectRequest=dict(lead=lead, selfStage="refinement"))
                state["tasks"]["7"]["active"] = name
            self.store.state = seated()
            own(self.store.state, "a" * 64, "lead")
            state = self.store.read()[1]
            self.assertFalse(seat_yield.held_elsewhere(state, state["actions"]["lead"]))
            told = "your refinement assignment %s is ready in this session: read /run/%s/brief.txt, carry it out and settle it"
            if True:
                first = told % ("a" * 12, "a" * 64)
                self.assertTrue(self.check(step=first))
                turn = self.store.state["actions"]["a" * 64]
                self.assertEqual((turn["disposition"], turn["idleClosed"]["seatYielded"], self.store.state["tasks"]["7"]["active"]),
                                 ("interrupted", True, None))
                self.assertTrue(idle_closed(turn))
                reseat(self.store.state, "lead2")
                own(self.store.state, "b" * 64, "lead2")
                state = self.store.read()[1]
                second = told % ("b" * 12, "b" * 64)
                self.assertTrue(self.check(step=second, now=later, info=still))
            self.assertEqual(self.store.state["tasks"]["7"]["ownerDecision"]["governor"], "stop")
            self.assertEqual(self.store.state["actions"]["b" * 64]["disposition"], "interrupted")
        with self.subTest("an existing pull request is stopped the same way"):
            state = seated()
            entry = dict(pr=81, head="h" * 40, seatYields=[dict(step="x", mark="y", at=1, reason="r")])
            state["migrationInventory"] = {"7": entry}
            state["tasks"].pop("7")
            with patch("kit.runtime.owner_park.needed_stage", return_value="qa"):
                seat_yield.stop(state, 7, entry, STEP, NOW)
            self.assertEqual((entry["ownerDecision"]["governor"], entry["ownerDecision"]["stage"], entry["ownerDecision"]["pr"]), ("stop", "qa", 81))


if __name__ == "__main__":
    unittest.main()
