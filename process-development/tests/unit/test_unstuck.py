"""The last-resort resolver (unstuck): every wait past its bound is acted on by a bounded ladder, so no Task stays stuck.
State is built with the kit's own fixtures (the refused handoff of test_refused_handoff, the recorded states of the liveness
world); only the terminals and the tracker are faked."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import unittest
from unittest.mock import patch

from kit.runtime import foresee, unstuck
from kit.runtime.dispatch import new_state
from kit.runtime.dispatch_wait import seated_lead
from liveness_world import Store
from test_refused_handoff import amended, sweep, told

MIN = 60
T0 = 100_000


def parked_state(stage="qa", reason="QA evidence lacks the assigned case"):
    """Task #432 stopped by the process's own refusal of its handoff, as refused_handoff.park leaves it."""
    base = amended(reason, stage=stage)
    base["stages"] = {"432/" + stage: ["r3"]}
    base["tasks"]["432"]["stage"] = stage
    told(base, 2, 9000)
    sweep(base, now=T0 - 3 * 3600)
    state = new_state("o/r")
    for key, value in base.items():
        if isinstance(value, dict) and isinstance(state.get(key), dict):
            state[key].update(value)
        else:
            state[key] = value
    state["issueTeams"] = {}
    state["tasks"]["432"]["ownerDecision"]["at"] = T0 - 3 * 3600
    return state


class Rig:
    """One broker's pass over a journal in memory; `defect` re-imposes whatever the kit would keep doing."""

    def __init__(self, state, *, defect=None, observe=None, alert=None):
        self.store, self.lines, self.seen, self.now = Store(state), [], {}, T0
        self.defect, self.observe, self.alert = defect, observe, alert
        self.cfg = dict(machine="m", worktree="/w", witness="/w/head")
        self.alerts = []

    def state(self):
        return self.store.state

    def pass_(self, minutes=0):
        self.now += minutes * MIN
        rows = foresee.waiting(self.store.state, self.now)
        for row in rows:
            if row.get("since") is None:
                self.seen.setdefault(foresee_key(row), self.now - 3600 * 3)
        said = unstuck.run(self.cfg, self.store, lambda: True, rows=rows, seen=self.seen, now=self.now, cap=3, out=self.lines.append,
                           observe=self.observe, alert=self.alert or (lambda *a, **k: self.alerts.append(a[3])))
        if self.defect:
            self.defect(self.store.state)
        return said

    def run_until(self, moving, bound, limit=12):
        passes = 0
        while not moving(self.state()) and passes < limit:
            passes += 1
            self.pass_(bound + 1)
        return passes


def queued(state, now):
    from kit.runtime import director
    return director.slot_queue(state, now)


def brief_of(state, issue):
    from kit.runtime import seat_yield
    return seat_yield.brief_note(state, issue)


def examine_again(state, issue, task):
    from kit.runtime import stop_rulings
    task["ownerDecision"]["examined"] = stop_rulings.examined(state, issue)
    return stop_rulings.reexamine(state, issue, task, T0)


def foresee_key(row):
    return "%s|%s|%s" % (row["issue"], row.get("place"), row.get("who"))


def moving_at_plan(state):
    task = state["tasks"]["432"]
    return task["stage"] == "plan" and not task.get("ownerDecision") and task.get("planReturn", {}).get("kind") == "unstuck"


class ProcessLadder(unittest.TestCase):
    def test_a_stop_the_kit_never_clears_is_resumed_then_restarted_at_plan_within_four_rungs(self):
        state = parked_state()
        # base: re-examining the stop changes nothing (the kit release and the Task are what they were judged on)
        probe = copy.deepcopy(state)
        self.assertIsNone(examine_again(probe, 432, probe["tasks"]["432"]))

        def again(live):
            # the defect: whatever resumes it ends in the same refusal and the same park, until it is back at plan
            task = live["tasks"]["432"]
            if task["stage"] not in ("plan", "owner-decision"):
                task.update(stage="owner-decision", ownerDecision=copy.deepcopy(state["tasks"]["432"]["ownerDecision"]))
        rig = Rig(state, defect=again)
        passes = rig.run_until(moving_at_plan, 60)
        self.assertTrue(moving_at_plan(rig.state()))
        self.assertLessEqual(passes, 4)
        said = [line for line in rig.lines if line.startswith("Unstuck: Task #432 ")]
        self.assertEqual([line.split()[3] for line in said], ["reexamine:", "fresh-worker:", "fresh-team:", "restart-at-plan:"])
        # the exact refusal reached the next lead's brief through the kit's own note
        self.assertIn("QA evidence lacks the assigned case", " ".join(" ".join(said).split()))
        self.assertEqual(rig.state()["tasks"]["432"]["planReturn"]["tried"][-1], "restart-at-plan")

    def test_the_refusal_text_is_the_note_a_fresh_lead_is_given(self):
        rig = Rig(parked_state())
        rig.pass_()
        rig.pass_(61)
        task = rig.state()["tasks"]["432"]
        brief = brief_of(rig.state(), 432)
        self.assertIn(parked_state()["tasks"]["432"]["ownerDecision"]["stopped"], brief)
        self.assertIsNone(task.get("ownerDecision"))
        self.assertIn(432, queued(rig.state(), rig.now))

    def test_a_hold_admission_keeps_renewing_ends_at_plan(self):
        state = parked_state()
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        task.update(stage="development", dispatchWait=dict(at="admission", kind="gate", reason="requires a correction", since=T0 - 3 * 3600, mark="m", stage="development"))

        def refuse(live):
            row = live["tasks"]["432"]
            if row["stage"] != "plan":
                row.update(dispatchWait=dict(at="admission", kind="gate", reason="requires a correction", since=T0 - 3 * 3600, mark="m", stage="development"))
        rig = Rig(state, defect=refuse)
        passes = rig.run_until(lambda s: s["tasks"]["432"]["stage"] == "plan" and not s["tasks"]["432"].get("dispatchWait"), 30)
        self.assertEqual(rig.state()["tasks"]["432"]["stage"], "plan")
        self.assertLessEqual(passes, 5)

    def test_a_queued_task_with_a_free_seat_is_restamped_then_restarted(self):
        state = parked_state()
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        task.update(stage="development", slotWait=T0 - 3 * 3600)
        rig = Rig(state)
        self.assertEqual(foresee.waiting(state, T0)[0]["place"], "queued")
        passes = rig.run_until(lambda s: s["tasks"]["432"]["stage"] == "plan", 10)
        self.assertEqual(rig.state()["tasks"]["432"]["stage"], "plan")
        self.assertLessEqual(passes, 5)

    def test_only_the_head_of_the_queue_is_acted_on(self):
        state = parked_state()
        first = state["tasks"]["432"]
        first.pop("ownerDecision")
        first.update(stage="development", slotWait=T0 - 4 * 3600)
        state["tasks"]["433"] = dict(stage="development", slotWait=T0 - 3 * 3600, criteria=[], resolved=[], active=None)
        rig = Rig(state)
        rig.pass_()
        self.assertTrue(all("Task #433" not in line for line in rig.lines))
        self.assertEqual(rig.state()["tasks"]["433"]["slotWait"], T0 - 3 * 3600)

    def test_an_existing_pull_request_is_resumed_and_measured_again_never_sent_to_plan(self):
        state = new_state("o/r")
        state["epoch"], state["owner"] = 1, dict(machine="m", terminal="t")
        state.setdefault("migrationInventory", {})["413"] = dict(next="resume-existing-pr", slotWait=T0 - 3 * 3600, pr=9, head="h" * 40, completionCheck=dict(status="Complete"))
        rig = Rig(state)
        rig.run_until(lambda s: s["migrationInventory"]["413"].get("verifyCompletion") and "completionCheck" not in s["migrationInventory"]["413"], 10, limit=6)
        entry = rig.state()["migrationInventory"]["413"]
        self.assertTrue(entry["verifyCompletion"])
        self.assertNotIn("completionCheck", entry)
        self.assertNotIn("413", rig.state().get("tasks", {}))


class OtherLadders(unittest.TestCase):
    def blocked(self, blocker_state):
        state = parked_state()
        task = state["tasks"]["432"]
        own = task["ownerDecision"]
        for name in ("governor", "defect", "stopped"):
            own.pop(name, None)
        own.update(waitsOnTasks=[501], ask=False, reason="Task #501 blocks it", at=T0 - 3 * 3600)
        if blocker_state == "faulted":
            state["tasks"]["501"] = dict(stage="owner-decision", ownerDecision=dict(governor="stop", defect=True, reason="held", at=T0 - 3 * 3600, stage="qa", resume="qa", receipt="x"))
        elif blocker_state == "delivered":
            state.setdefault("landedTasks", {})["501"] = dict(status="merged")
        elif blocker_state == "orphan":
            pass
        return state

    def test_a_dependent_is_never_touched_while_its_blocker_is_under_work(self):
        rig = Rig(self.blocked("faulted"))
        rig.pass_()
        rig.pass_(120)
        self.assertEqual(rig.state()["tasks"]["432"]["stage"], "owner-decision")
        self.assertTrue([line for line in rig.lines if "Task #501" in line and line.startswith("Unstuck: Task #501 ")])
        self.assertFalse([line for line in rig.lines if line.startswith("Unstuck: Task #432")])

    def test_a_dependent_whose_blockers_are_delivered_is_released(self):
        rig = Rig(self.blocked("delivered"))
        rig.pass_()
        task = rig.state()["tasks"]["432"]
        self.assertNotEqual(task["stage"], "owner-decision")
        self.assertIn(432, queued(rig.state(), rig.now))

    def test_a_blocker_that_cannot_start_is_said_once_and_the_dependent_is_not_moved(self):
        rig = Rig(self.blocked("orphan"))
        rig.pass_()
        rig.pass_(70)
        rig.pass_(70)
        said = [line for line in rig.lines if line.startswith("Unstuck: Task #432 waits on #501, which cannot start")]
        self.assertEqual(len(said), 1)
        self.assertEqual(rig.state()["tasks"]["432"]["stage"], "owner-decision")

    def question_state(self):
        state = parked_state()
        own = state["tasks"]["432"]["ownerDecision"]
        for name in ("governor", "defect", "stopped"):
            own.pop(name, None)
        own.update(waitsOn=[900], ask=False, at=T0 - 3 * 3600)
        return state

    def test_a_question_without_an_alert_is_alerted_once_and_nothing_else_is_done(self):
        rig = Rig(self.question_state())
        rig.pass_()
        rig.pass_(10)
        rig.pass_(10)
        self.assertEqual(len(rig.alerts), 1)
        self.assertEqual(rig.state()["tasks"]["432"]["stage"], "owner-decision")
        self.assertEqual(len([line for line in rig.lines if "re-alert" in line]), 1)

    def test_a_seated_lead_that_works_is_never_touched_and_one_that_does_not_is_stood_down(self):
        state = parked_state()
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        task.update(stage="development")
        state["actions"]["lead"] = dict(id="lead", issue=432, stage="issue-team", status="acknowledged", epoch=3, terminal="t1")
        state["issueTeams"] = {"432": "lead"}
        for key in ("r3",):
            state["actions"][key].update(status="settled", settledAt=T0 - 3 * 3600)
        rig = Rig(state, observe=lambda lead: dict(state="live", address="t1", status=dict(state="working")))
        rig.pass_()
        rig.pass_(300)
        self.assertEqual(rig.lines, [])
        rig.observe = lambda lead: dict(state="live", address="t1", status=dict(state="idle"))
        rig.pass_(60)
        rig.pass_(61)
        self.assertIsNone(seated_lead(rig.state(), 432))
        self.assertTrue([line for line in rig.lines if "fresh-worker" in line])


class Safety(unittest.TestCase):
    def test_no_rung_seats_a_task_so_the_cap_cannot_be_passed(self):
        state = parked_state()
        for number in (1, 2, 3):
            state["tasks"][str(number)] = dict(stage="development", active="a%d" % number)
            state["actions"]["l%d" % number] = dict(id="l%d" % number, issue=number, stage="issue-team", status="acknowledged", epoch=3, terminal="t%d" % number)
            state["issueTeams"][str(number)] = "l%d" % number
        rig = Rig(state)
        seated = lambda s: sum(1 for number in range(1, 500) if seated_lead(s, number))
        before = seated(state)
        for _ in range(6):
            rig.pass_(61)
            self.assertEqual(seated(rig.state()), before)
            self.assertIsNone(seated_lead(rig.state(), 432))

    def test_an_idle_pass_with_no_faults_writes_nothing_and_says_nothing(self):
        state = parked_state()
        state["tasks"]["432"]["ownerDecision"]["at"] = T0 - 60
        rig = Rig(state)
        rig.pass_()
        rig.pass_(2)
        self.assertEqual((rig.store.writes, rig.lines), (0, []))

    def test_the_same_pass_twice_and_a_restart_do_not_act_twice(self):
        rig = Rig(parked_state())
        rig.pass_()
        writes, lines = rig.store.writes, list(rig.lines)
        self.assertGreater(writes, 0)
        rig.pass_(0)
        again = Rig(rig.state())
        again.now, again.seen = rig.now, rig.seen
        again.pass_(0)
        self.assertEqual((rig.store.writes, rig.lines[:len(lines)]), (writes, lines))
        self.assertEqual(again.store.writes, 0)

    def test_a_task_another_path_moved_this_pass_is_not_acted_on(self):
        rig = Rig(parked_state())
        real = unstuck.live_row
        with patch.object(unstuck, "live_row", side_effect=lambda state, issue, now: dict(real(state, issue, now), place="queued")):
            rig.pass_()
        self.assertEqual(rig.state()["tasks"]["432"]["stage"], "owner-decision")
        self.assertNotIn("unstuck", rig.state())

    def test_a_rung_that_raises_is_logged_and_counts_as_tried_and_other_tasks_are_served(self):
        state = parked_state()
        other = copy.deepcopy(state["tasks"]["432"])
        state["tasks"]["433"] = other
        rig = Rig(state)
        with patch.dict(unstuck.DO, {"reexamine": lambda ctx: (_ for _ in ()).throw(KeyError("receipt"))}):
            rig.pass_()
        self.assertEqual(len([line for line in rig.lines if line.startswith("Unstuck failed: Task #")]), 2)
        self.assertEqual(rig.state()["unstuck"]["432"]["rung"], 1)
        rig.pass_(61)
        self.assertTrue([line for line in rig.lines if line.startswith("Unstuck: Task #432 fresh-worker")])

    def test_at_most_two_full_ladders_a_day_then_one_restart_at_plan_and_never_an_alert(self):
        state = parked_state()

        def again(live):
            task = live["tasks"]["432"]
            if task["stage"] != "owner-decision":
                task.update(stage="owner-decision", ownerDecision=copy.deepcopy(state["tasks"]["432"]["ownerDecision"]))
        rig = Rig(state, defect=again)
        for _ in range(23):
            rig.pass_(61)
        acted = [line for line in rig.lines if line.startswith("Unstuck: Task #432")]
        self.assertLessEqual(len(acted), 9)
        self.assertTrue([line for line in acted if "restarted" in line and "times in 24 hours" in line])
        self.assertEqual(rig.alerts, [])

    def test_train_members_and_the_nearest_to_merging_come_first(self):
        state = parked_state()
        for number, stage in ((10, "plan"), (11, "complete"), (12, "qa")):
            state["tasks"][str(number)] = dict(stage=stage)
        state["jobs"] = {"x/2026-01-01T00:00": dict(job="train-build", candidates=[dict(issue=12)])}
        self.assertEqual([unstuck.nearness(state, n) for n in (12, 11, 10)], [0, 1, 4])


class DryRunShape(unittest.TestCase):
    def test_every_ladder_name_is_a_function(self):
        self.assertEqual(set(unstuck.RUNGS), set(unstuck.DO))


if __name__ == "__main__":
    unittest.main()
