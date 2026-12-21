"""A seat kept for the blocker of a held Task is taken by that blocker in the same pass, through the real admission."""
import hashlib
import time
import io
import unittest
import tempfile
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import bootstrap, director
from kit.runtime.broker import CapacityFull
from kit.runtime.authority import canonical
from kit.runtime.task_recovery import assignment
from kit.runtime.director_channel import DirectorChannel
from kit.runtime.dispatch import Refused
from test_bootstrap_branches import BootstrapFixture
from test_effects import MemoryStore

HELD, BLOCKER, ONE, TWO, THREE = 20, 30, 10, 11, 12
QUEUE = [41, 42, 43]
OWNER = dict(machine="m", terminal="td")
LIVE = ["t10", "t11"]


def reserved(state, number, transport="not-sent"):
    key = hashlib.sha256(canonical([state["project"], state["epoch"], number, "issue-team"])).hexdigest()
    state["actions"][key] = dict(id=key, issue=number, stage="issue-team", epoch=state["epoch"], status="reserved", transport=transport,
                                 cause="issue-assignment", ordinal=1, reservedAt=1, assignedAgent=dict(harness="claude", model="m"))
    state["issueTeams"][str(number)] = key
    return state["actions"][key]


def seated(state, number, terminal):
    key = f"lead{number}"
    state["actions"][key] = dict(id=key, issue=number, stage="issue-team", epoch=state["epoch"], status="acknowledged", terminal=terminal)
    state["issueTeams"][str(number)] = key


def shape(state):
    """Cap 3: #10 and #11 work with leads out; #20 waits on #30, whose reserved lead never left; three Tasks queue."""
    epoch = state["epoch"]
    state.update(issueTeams={}, taskRecovery={}, slotLent={}, landedTasks={})
    work = dict(stage="development", slotEpoch=epoch, scope_evidence="e", active=None)
    state["tasks"] = {str(n): dict(work) for n in (ONE, TWO, BLOCKER)}
    state["tasks"][str(HELD)] = dict(stage="owner-decision", ownerDecision=dict(waitsOnTasks=[BLOCKER], stage="plan", noticed=True))
    for n in QUEUE:
        state["tasks"][str(n)] = dict(work, slotWait=100 + n, active=None)
    seated(state, ONE, "t10")
    seated(state, TWO, "t11")
    reserved(state, BLOCKER)
    state["taskRecovery"] = {str(BLOCKER): dict(issue=BLOCKER, stage="development", next="verify-gate", source="s", owner="director", due=1)}
    return state


class Fixture:
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = MemoryStore()
        self.store.state.update(owner=OWNER, directorLaunch=dict(OWNER, id="d" * 64, state="launched"))
        shape(self.store.state)
        # The pick selection made earlier still waits for a seat, as it did live: it stood before the reserved lead.
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=3, pendingIssue=QUEUE[0], dispatchOrigin="o")
        self.cfg = dict(machine="m", project="r", automaticSources=True, witness=str(self.root / "head"),
                        worktree=str(self.root), targets={})
        self.live = list(LIVE)
        self.broker = Mock()
        self.broker.capacity.side_effect = lambda: (3, list(self.live))
        self.broker.check_iteration = None
        self.sent = []
        self.channel = DirectorChannel(self.cfg, self.store, self.broker, Mock(), enabled=Mock(return_value=True))
        self.addCleanup(self.channel.close)
        self.channel.team_transport = self.transport
        self.channel.select = Mock(return_value=dict(next="no-eligible-task"))
        launch = patch("kit.runtime.herdr.find_launch", return_value=None)
        launch.start()
        self.addCleanup(launch.stop)

    def transport(self, action):
        self.sent.append(action["issue"])
        self.live.append("tnew")
        return "tnew"

    now = 1_000_000

    def pass_(self, step=61):
        """One Director pass, a minute (or `step` seconds) after the last."""
        self.now += step
        now = self.now
        with redirect_stderr(io.StringIO()) as said:
            cycle = bootstrap.first_action(self.channel, self.root, OWNER, self.store.state["epoch"], wake=True,
                                           clock=lambda: now)
        return cycle, said.getvalue()

    def occupied(self):
        return director.occupied_issues(self.store.state, self.live)


    def lead(self, number=BLOCKER):
        return self.store.state["actions"][self.store.state["issueTeams"][str(number)]]

    def leads_out(self):
        return sorted(row["issue"] for row in self.store.state["actions"].values()
                      if row["stage"] == "issue-team" and row["status"] != "settled" and row.get("terminal") in self.live)

    def without_cycle(self):
        state = self.store.read()[1]
        state.pop("directorBootstrap", None)
        return state


class KeptBlockerTests(Fixture, unittest.TestCase):
    def test_the_blocker_whose_lead_never_left_is_launched_in_one_pass_by_the_real_admission(self):
        self.pass_()
        self.assertEqual((self.sent, self.lead()["status"], self.lead()["terminal"]), ([BLOCKER], "launched", "tnew"))
        self.assertEqual(self.occupied(), {ONE, TWO, BLOCKER})
        for _ in range(3):
            self.pass_()
        self.assertEqual(self.sent, [BLOCKER])

    def test_with_every_seat_out_nothing_is_launched_and_the_seats_never_exceed_the_cap_while_seats_free_and_fill(self):
        seated(self.store.state, THREE, "t12")
        self.store.state["tasks"][str(THREE)] = dict(stage="development", slotEpoch=1, scope_evidence="e", active=None)
        self.live.append("t12")
        for number in range(20):
            if number == 6:
                self.live.remove("t12")
                self.store.state["actions"][f"lead{THREE}"]["status"] = "settled"
                self.store.state["tasks"][str(THREE)]["stage"] = "complete"
            if number == 12:
                self.live.remove("t10")
                self.store.state["actions"][f"lead{ONE}"]["status"] = "settled"
            self.pass_()
            self.assertLessEqual(len(self.leads_out()), 3)
            if number < 6:
                self.assertEqual(self.sent, [])
        self.assertEqual(self.sent, [BLOCKER])

    def test_a_send_that_is_in_flight_is_left_alone_and_so_is_a_blocker_with_earlier_settled_turns(self):
        self.lead()["transport"] = "send-claimed"
        self.pass_()
        self.assertEqual((self.sent, self.lead()["transport"]), ([], "send-claimed"))
        self.lead()["transport"] = "not-sent"
        self.store.state["actions"]["earlier"] = dict(id="earlier", issue=BLOCKER, stage="development", epoch=1, status="settled")
        self.pass_()
        self.assertEqual(self.sent, [BLOCKER])


class RefusedBlockerTests(Fixture, unittest.TestCase):
    def test_a_launch_the_transport_refuses_is_asked_once_and_idle_passes_over_an_hour_write_nothing(self):
        def refuse(action):
            self.sent.append(action["issue"])
            raise Refused("the machine refuses the launch")
        self.channel.team_transport = refuse
        self.pass_()
        settled = self.without_cycle()
        for step in (300, 3600, 4000):
            self.assertEqual(self.pass_(step)[1], "")
        self.assertEqual((self.sent, self.without_cycle()), ([BLOCKER], settled))

    def test_a_launch_that_does_not_go_out_is_recorded_once_as_the_base_hold_and_asked_no_more(self):
        with patch("kit.runtime.directions.dispatch_hold", return_value=dict(id="h")):
            task = self.store.state["tasks"][str(BLOCKER)]
            self.store.state["taskRecovery"][str(BLOCKER)]["source"] = assignment(self.store.state, str(BLOCKER), task)["source"]
            self.pass_()
            held = self.store.state["taskRecovery"][str(BLOCKER)]["admissionHold"]
            written = self.without_cycle()
            for _ in range(3):
                self.pass_()
        self.assertEqual((self.sent, self.without_cycle()), ([], written))
        self.assertIn("did not go out", held)

    def test_two_held_tasks_that_wait_on_one_blocker_launch_it_once(self):
        self.store.state["tasks"]["21"] = dict(self.store.state["tasks"][str(HELD)])
        self.pass_()
        self.assertEqual((self.sent, self.leads_out()), ([BLOCKER], [ONE, TWO, BLOCKER]))


class SeatWordsTests(Fixture, unittest.TestCase):
    def free_seat(self):
        for key in (f"lead{BLOCKER}",):
            self.store.state["actions"].pop(self.store.state["issueTeams"].pop(str(BLOCKER)))
        self.store.state["tasks"][str(BLOCKER)].pop("slotEpoch")

    def test_the_free_seat_is_named_kept_while_admission_gives_the_queue_head_nothing(self):
        self.free_seat()
        state = self.store.read()[1]
        occupied = director.occupied_issues(state, self.live)
        self.assertEqual(director.seats_left_for_others(state, occupied, 3),
                         [f"a free seat is kept for Task #{BLOCKER}, which Task #{HELD} waits on"])
        self.assertIn("the free seat is kept for a blocker", self.channel.full_seats(state))

    def test_the_queue_head_is_named_once_the_kept_slot_is_lent_and_a_full_house_says_every_seat_is_taken(self):
        self.free_seat()
        self.store.state["slotLent"][str(BLOCKER)] = dict(reason="its launch is held: x", at=1)
        state = self.store.read()[1]
        occupied = director.occupied_issues(state, self.live)
        self.assertEqual(director.seats_left_for_others(state, occupied, 3),
                         [f"#{QUEUE[0]} waits in the slot queue and is given the free seat first"])
        self.assertIn("the free seat goes to the queue head", self.channel.full_seats(state))
        self.live.append("t12")
        seated(state, THREE, "t12")
        self.assertTrue(self.channel.full_seats(state).startswith("every team seat is taken (3): "))


class StalePickTests(BootstrapFixture):
    def test_a_pick_that_takes_no_seat_is_dropped_with_one_line_and_the_pass_goes_on(self):
        bootstrap._PASSED_OVER.clear()
        self.store.state["tasks"] = {"50": dict(stage="owner-decision", ownerDecision=dict(stage="plan"))}
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=4, pendingIssue=50, dispatchOrigin="o")
        self.channel.select.side_effect = CapacityFull("project issue cap reached")
        lines = []
        for step in range(3):
            with redirect_stderr(io.StringIO()) as said:
                cycle = self.start(wake=True, clock=lambda: time.time() + 3600 * (step + 1))
            lines.append(said.getvalue().count("passed over"))
        self.assertEqual((cycle["action"]["next"], "pendingIssue" in cycle), ("observe-capacity", False))
        self.channel.dispatch.assert_not_called()
        self.assertEqual(lines, [1, 0, 0])

    def test_a_pick_passed_over_before_the_cap_is_full_is_not_kept_and_a_registered_task_is_still_picked_up(self):
        bootstrap._PASSED_OVER.clear()
        self.store.state["tasks"] = {"60": dict(stage="plan", scope_evidence="e", active=None, slotEpoch=1, startGroup="g",
                                                registrationOrigin="g")}
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=4, pendingIssue=61, dispatchOrigin="o")
        self.channel.dispatch.side_effect = Refused("held")
        self.channel.select.side_effect = CapacityFull("project issue cap reached")
        cycle = self.start()
        self.assertEqual((cycle["action"]["next"], "pendingIssue" in cycle, "dispatchOrigin" in cycle), ("observe-capacity", False, False))
        self.channel.dispatch.side_effect = None
        self.channel.dispatch.return_value = dict(id="a" * 64, stage="refinement")
        cycle = self.start(wake=True, clock=lambda: time.time() + 3600)
        self.assertEqual((cycle["action"]["next"], self.channel.dispatch.call_args.args[1]["issue"]), ("dispatched", 60))
