"""A seat that frees with a Task queued for it is filled within a minute, whatever the Task waited for."""
import io
from concurrent.futures import Future
from contextlib import redirect_stderr
from unittest.mock import patch

from kit.runtime import director
from kit.runtime.broker import CapacityFull
from kit.runtime.admission import LaunchHeld
from kit.runtime.director import occupied_issues, require_slot
from kit.runtime.workflow import begin_task
from test_bootstrap_branches import BootstrapFixture

T0 = 1_000_000


class Sync:
    def submit(self, fn, *args):
        future = Future()
        try:
            future.set_result(fn(*args))
        except BaseException as error:
            future.set_exception(error)
        return future

    def shutdown(self, **_):
        pass


class SeatWorld(BootstrapFixture):
    """Three seats; two Tasks hold one each. A third lead settles at T0, so a seat is free from T0 on."""
    def setUp(self):
        super().setUp()
        self.clock = [T0 - 1000]
        self.leads = []
        self.channel.pool = Sync()
        self.broker.capacity.side_effect = self.capacity
        self.channel.dispatch.side_effect = self.dispatch
        self.channel.select.side_effect = CapacityFull("project issue cap reached")
        state = self.store.state
        state["directorLaunch"]["terminal"] = "t1"
        for issue in (101, 102, 103):
            self.holder(issue)
        self.sent = {}

    def holder(self, issue):
        state = self.store.state
        begin_task(state, issue, ["Deliver"])
        state["tasks"][str(issue)].update(scope_evidence="v", slotEpoch=1, stage="development", active=None)
        lead = f"lead{issue}"
        state["actions"][lead] = dict(id=lead, issue=issue, stage="issue-team", status="acknowledged", epoch=1,
                                      terminal=f"t{issue}", transport="send-claimed")
        state.setdefault("issueTeams", {})[str(issue)] = lead

    def capacity(self):
        live = {row["terminal"] for row in self.store.state["actions"].values()
                         if row.get("terminal") and row["status"] != "settled"}
        return 3, live

    def dispatch(self, area, packet, state):
        issue = packet["issue"]
        _, live = self.capacity()
        current = self.store.state
        require_slot(current, occupied_issues(current, live), 3, issue)
        if current["tasks"].get(str(issue), {}).get("dispatchWait"):
            raise LaunchHeld("held")
        lead = f"lead{issue}-{len(self.sent)}"
        current["actions"][lead] = dict(id=lead, issue=issue, stage="issue-team", status="acknowledged", epoch=1,
                                        terminal=f"t{issue}", transport="send-claimed")
        current.setdefault("issueTeams", {})[str(issue)] = lead
        current["tasks"][str(issue)].pop("slotWait", None)
        current["tasks"][str(issue)]["slotEpoch"] = 1
        self.sent[issue] = self.clock[0]
        return dict(id=lead, stage="issue-team")

    def free_seat(self):
        self.store.state["actions"]["lead103"].update(status="settled", terminal=None)
        self.store.state["tasks"]["103"].update(stage="complete")

    def queue(self, issue, **fields):
        begin_task(self.store.state, issue, ["Deliver"])
        self.store.state["tasks"][str(issue)].update(scope_evidence="v", slotEpoch=1, stage="plan", active=None,
                                                      slotWait=T0 - 5, **fields)

    def run_until(self, seconds, *, stop=None):
        with patch("kit.runtime.director_channel.find_director", return_value="t1"), \
                patch.object(director.time, "time", lambda: self.clock[0]), \
                patch("kit.runtime.director_channel.time.time", lambda: self.clock[0]), \
                patch("kit.runtime.bootstrap.recovery_owns_stage", return_value=False), \
                patch("kit.runtime.bootstrap.find_launch", return_value=None), \
                patch("kit.runtime.bootstrap.terminal_identity", return_value=("x", None)), redirect_stderr(io.StringIO()):
            for second in range(seconds):
                self.clock[0] = T0 + second
                self.channel.scheduled_bootstrap(self.clock[0])
                if stop and stop():
                    break

    def assert_sent_within_a_minute(self, issue):
        self.assertIn(issue, self.sent)
        self.assertLessEqual(self.sent[issue] - T0, 60)
        _, live = self.capacity()
        self.assertLessEqual(len(occupied_issues(self.store.state, live)), 3)


class SeatFreedTests(SeatWorld):
    def prepare(self):
        # a pass ended before the seat freed, one minute-wake apart from now
        self.free_seat()
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=3, action=dict(next="observe-capacity"),
                                                     wakeAt=T0 - 1000 + 60)

    def test_a_registered_queued_task_is_sent_within_a_minute(self):
        self.queue(367)
        self.prepare()
        self.run_until(120)
        self.assert_sent_within_a_minute(367)

    def test_a_held_pending_pick_does_not_keep_the_queue_head_waiting(self):
        self.queue(367)
        self.queue(480, dispatchWait=dict(kind="gate", reason="held", at="admission", since=T0 - 900, stage="plan", mark="m"))
        self.store.state["tasks"]["480"].pop("slotWait")
        self.prepare()
        self.store.state["directorBootstrap"].update(pendingIssue=480, dispatchOrigin="o")
        self.run_until(120)
        self.assert_sent_within_a_minute(367)

    def test_a_queue_head_of_a_later_iteration_waits_no_more_than_a_pass_for_the_earlier_one(self):
        self.queue(367, iterationStart="2026-12-30")
        self.store.state["boardOrder"] = dict(working="2026-11-30")
        self.store.state["project"] = "r"
        self.prepare()
        self.run_until(120)
        self.assert_sent_within_a_minute(367)

    def test_a_queue_head_that_stops_resting_a_moment_after_the_seat_freed_is_sent_when_it_does(self):
        self.queue(367)
        from kit.runtime.seat_yield import REST
        task = self.store.state["tasks"]["367"]
        task.update(slotWait=T0 - REST + 30, slotYielded=T0 - REST + 30, seatYields=[dict(kind="idle")])
        self.prepare()
        self.run_until(120)
        self.assert_sent_within_a_minute(367)

    def test_an_existing_pr_at_the_head_of_the_queue_is_offered_the_seat_within_a_minute(self):
        self.store.state.setdefault("migrationInventory", {})["700"] = dict(slotWait=T0 - 5, pr=7, head="h", next="resume-existing-pr")
        self.prepare()
        offered = []
        def select(*a, **k):
            offered.append(self.clock[0])
            raise CapacityFull("x")
        self.channel.select.side_effect = select
        self.run_until(120)
        self.assertTrue(offered and offered[0] - T0 <= 60)


class IdleTests(SeatWorld):
    def test_a_free_seat_nobody_waits_for_is_looked_at_once_a_minute_and_never_early(self):
        self.free_seat()
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=3, action=dict(next="no-eligible-task"), wakeAt=T0)
        self.channel.select.side_effect = None
        self.channel.select.return_value = dict(next="no-eligible-task")
        start = self.store.tip
        self.run_until(3600)
        self.assertLessEqual(self.store.tip - start, 2 * 61)    # two journal entries a pass, one pass a minute
        self.assertNotIn("fast", self.store.state["directorBootstrap"])
