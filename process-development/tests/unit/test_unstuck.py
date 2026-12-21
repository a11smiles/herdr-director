"""The last-resort resolver (unstuck): every wait of the process's own past its bound is acted on by a bounded ladder, and no
rung ever returns a Task to plan, drops a hold, resumes a stop the owner, a Question or the Governor holds, or touches a Task
that waits for its train or whose seat is not owed to it. The passes are the broker's: one a minute, over simulated hours, on
the kit's own fixtures (the refused handoff of test_refused_handoff, the recorded states of the liveness world); only the
terminals and the tracker are faked."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import unittest
from unittest.mock import Mock, patch

from kit.runtime import foresee, unstuck
from kit.runtime.dispatch import new_state
from liveness_world import Store
from test_refused_handoff import amended, sweep, told

MIN = 60
T0 = 100_000
WORKING = lambda lead: dict(state="live", address=lead.get("terminal"), status=dict(state="working"))
IDLE = lambda lead: dict(state="live", address=lead.get("terminal"), status=dict(state="idle"))


def parked_state(stage="qa", reason="QA evidence lacks the assigned case"):
    """Task #432 stopped by the process's own refusal of its handoff, as refused_handoff.park leaves it (a Governor stop)."""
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


def process_stop(stage="qa"):
    """The same stop held by the process alone: no Governor ruling is owed on it."""
    state = parked_state(stage)
    own = state["tasks"]["432"]["ownerDecision"]
    own.pop("governor")
    own["process"] = True
    state["tasks"]["432"]["approvedPlan"] = "planhash"
    return state


def queued_state(stage="qa", wait=3600):
    """Task #432 with an approved plan, queued for a seat."""
    state = parked_state(stage)
    task = state["tasks"]["432"]
    task.pop("ownerDecision")
    task.update(stage=stage, approvedPlan="planhash", slotEpoch=state["epoch"], slotWait=T0 - wait)
    return state


def seat_three(state):
    """Tasks 501-503 each hold a seat with an acknowledged lead."""
    for number in (501, 502, 503):
        state["tasks"][str(number)] = dict(stage="development", active=None, approvedPlan="p", slotEpoch=state["epoch"], criteria=[])
        lead = "%064x" % number
        state["actions"][lead] = dict(id=lead, issue=number, stage="issue-team", status="acknowledged", epoch=state["epoch"], terminal="t%d" % number)
        state["issueTeams"][str(number)] = lead
    return "%064x" % 501


def holds_lead(state, issue):
    lead = state["actions"].get(state["issueTeams"].get(str(issue))) or {}
    return lead if lead.get("status") == "acknowledged" and lead.get("epoch") == state["epoch"] else None


def foresee_key(row):
    return "%s|%s|%s" % (row["issue"], row.get("place"), row.get("who"))


class Rig:
    """One broker's passes over a journal in memory, one a minute as the sweep makes them; `world` is whatever else acts."""

    def __init__(self, state, *, world=None, observe=None, alert=None, cap=3):
        self.store, self.lines, self.seen, self.now, self.cap = Store(state), [], {}, T0, cap
        self.world, self.observe, self.alert = world, observe, alert
        self.cfg = dict(machine="m", worktree="/w", witness="/w/head")
        self.alerts = []
        getattr(unstuck, "TOLD", set()).clear()

    def state(self):
        return self.store.state

    def pass_(self, minutes=0):
        self.now += minutes * MIN
        rows = foresee.waiting(self.store.state, self.now)
        keys = {foresee_key(row) for row in rows}
        self.seen = {key: at for key, at in self.seen.items() if key in keys}
        for row in rows:
            if row.get("since") is None:
                self.seen.setdefault(foresee_key(row), self.now)
        said = unstuck.run(self.cfg, self.store, lambda: True, rows=rows, seen=self.seen, now=self.now, cap=self.cap, out=self.lines.append,
                           observe=self.observe, alert=self.alert or (lambda *a, **k: self.alerts.append(a[3])))
        if self.world:
            self.world(self)
        return said

    def run_minutes(self, count):
        for _ in range(count):
            self.pass_(1)

    def said(self, issue=432):
        return [line for line in self.lines if line.startswith("Unstuck: Task #%d " % issue)]

    def task(self, issue=432):
        return self.store.state["tasks"][str(issue)]


def queued(state, now):
    from kit.runtime import director
    return director.slot_queue(state, now)


def brief_of(state, issue):
    from kit.runtime import seat_yield
    return seat_yield.brief_note(state, issue)


def returns(rig):
    """A world that re-imposes the stop whenever the Task is resumed: whatever resumes it ends in the same refusal."""
    stop = copy.deepcopy(rig.state()["tasks"]["432"]["ownerDecision"])

    def again(sim):
        task = sim.task()
        if task["stage"] not in ("plan", "owner-decision"):
            task.update(stage="owner-decision", ownerDecision=copy.deepcopy(stop))
    return again


class ProcessLadder(unittest.TestCase):
    def test_a_governor_stop_is_only_re_examined_and_never_resumed_over_hours(self):
        rig = Rig(parked_state())
        with patch("kit.runtime.owner_stop.resume") as resume:
            rig.run_minutes(8 * 60)
        resume.assert_not_called()
        task = rig.task()
        self.assertEqual(task["stage"], "owner-decision")
        self.assertTrue(task["ownerDecision"].get("governor"))
        self.assertTrue([line for line in rig.lines if "fresh-worker" in line or "fresh-team" in line] == [])

    def test_a_process_stop_goes_through_three_rungs_and_never_back_to_plan(self):
        rig = Rig(process_stop())
        rig.world = returns(rig)
        rig.run_minutes(10 * 60)
        names = [line.split()[3] for line in rig.said()]
        self.assertEqual(names[:3], ["fresh-worker:", "fresh-team:", "fresh-worker:"])   # a re-examination that changes nothing is not said
        self.assertNotIn("restart-at-plan:", names)
        task = rig.task()
        self.assertNotEqual(task["stage"], "plan")
        self.assertEqual(task["approvedPlan"], "planhash")
        self.assertNotIn("planReturn", task)

    def test_no_task_with_an_approved_plan_ever_returns_to_plan_in_two_days(self):
        rig = Rig(process_stop())
        rig.world = returns(rig)
        stages = set()
        for _ in range(48 * 60):
            rig.pass_(1)
            stages.add(rig.task()["stage"])
        self.assertNotIn("plan", stages)
        self.assertEqual(rig.task()["approvedPlan"], "planhash")

    def test_the_refusal_text_is_the_note_a_fresh_lead_is_given(self):
        rig = Rig(process_stop())
        rig.pass_(31)
        rig.pass_(31)
        brief = brief_of(rig.state(), 432)
        self.assertIn(parked_state()["tasks"]["432"]["ownerDecision"]["stopped"], brief)
        self.assertIsNone(rig.task().get("ownerDecision"))
        self.assertIn(432, queued(rig.state(), rig.now))

    def test_no_rung_deletes_a_yield_or_a_replacement_count(self):
        state = process_stop()
        task = state["tasks"]["432"]
        task["seatYields"] = [dict(at=T0 - 9000, step="s", mark=None, lead="x", kind="held", reason="r")]
        task["idleReplacements"] = {"qa": 2}
        rig = Rig(state)
        rig.world = returns(rig)
        rig.run_minutes(4 * 60)
        self.assertIn("fresh-team", " ".join(rig.lines))
        self.assertEqual(rig.task()["idleReplacements"], {"qa": 2})
        self.assertEqual(rig.task()["seatYields"][0]["reason"], "r")

    def test_a_task_with_a_publication_or_a_completion_check_is_never_given_a_fresh_team(self):
        for name in ("publication", "completionCheck"):
            state = process_stop()
            state["tasks"]["432"][name] = dict(pr=621, head="h", next="complete")
            rig = Rig(state)
            rig.world = returns(rig)
            rig.run_minutes(10 * 60)
            self.assertEqual(rig.task()["approvedPlan"], "planhash", name)
            self.assertFalse([line for line in rig.lines if "fresh-team" in line], name)
            self.assertNotEqual(rig.task()["stage"], "plan", name)

    def test_at_the_daily_cap_nothing_is_done_and_it_is_said_once_never_an_alert_or_a_restart(self):
        rig = Rig(process_stop())
        rig.world = returns(rig)
        rig.run_minutes(23 * 60)
        acted = rig.said()
        self.assertLessEqual(len([line for line in acted if "nothing more is done" not in line]), unstuck.CAP)
        self.assertEqual(len([line for line in acted if "nothing more is done" in line]), 1)
        self.assertEqual(rig.alerts, [])
        self.assertEqual(rig.task()["approvedPlan"], "planhash")

    def test_a_rung_that_changes_nothing_is_not_counted_nor_said(self):
        rig = Rig(parked_state())
        rig.run_minutes(4 * 60)
        self.assertEqual(rig.said(), [])
        self.assertEqual(rig.state().get("unstuck", {}).get("432", {}).get("spent"), [])

    def test_the_same_pass_twice_and_a_restart_do_not_act_twice(self):
        rig = Rig(process_stop())
        rig.pass_(31)
        writes, lines = rig.store.writes, list(rig.lines)
        self.assertGreater(writes, 0)
        rig.pass_(0)
        again = Rig(rig.state())
        again.now, again.seen = rig.now, rig.seen
        again.pass_(0)
        self.assertEqual((rig.store.writes, rig.lines[:len(lines)]), (writes, lines))
        self.assertEqual(again.store.writes, 0)

    def test_an_existing_pull_request_with_a_process_stop_is_resumed_never_sent_to_plan(self):
        state = new_state("o/r")
        state["epoch"], state["owner"] = 1, dict(machine="m", terminal="t")
        state.setdefault("migrationInventory", {})["413"] = dict(next="resume-existing-pr", pr=9, head="h" * 40, ownerDecision=dict(
            process=True, at=T0 - 3 * 3600, reason="the process holds it", stage="verify-existing-pr", resume="verify-existing-pr", receipt="x"))
        rig = Rig(state)
        rig.run_minutes(5 * 60)
        entry = rig.state()["migrationInventory"]["413"]
        self.assertNotIn("ownerDecision", entry)
        self.assertNotIn("413", rig.state().get("tasks", {}))


class Waits(unittest.TestCase):
    def test_a_task_that_waits_for_its_train_is_never_touched(self):
        state = parked_state("qa")
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        task.update(stage="verify-task-completion", completionCheck=dict(next="complete", pr=621, head="h"), approvedPlan="planhash",
                    slotEpoch=state["epoch"])
        state["jobs"] = {"tb": dict(job="train-build", state="complete", issues=[432], candidates=[dict(pr=621, issues=[432], head="h")])}
        before = copy.deepcopy(state)
        rig = Rig(state)
        rig.run_minutes(6 * 60)
        self.assertEqual((rig.lines, rig.store.writes), ([], 0))
        self.assertEqual(rig.state()["tasks"], before["tasks"])

    def test_a_queue_head_with_every_seat_busy_is_never_touched_while_leads_change(self):
        state = queued_state()
        lead = seat_three(state)

        def changes(rig):
            minute = int((rig.now - T0) // 60)
            row = rig.state()["actions"][lead]
            row["status"] = "settled" if minute % 20 in (0, 1) and minute else "acknowledged"
            if row["status"] == "settled":
                row["disposition"] = "interrupted"
        rig = Rig(state, world=changes, observe=WORKING)
        rig.run_minutes(4 * 60)
        self.assertEqual(rig.lines, [])
        self.assertEqual(rig.task()["slotWait"], T0 - 3600)
        self.assertNotIn("unstuck", rig.state())

    def test_a_queue_head_with_a_reserved_replacing_lead_is_not_owed_a_free_seat(self):
        state = queued_state()
        seat_three(state)
        for number in (502, 503):
            del state["tasks"][str(number)]["slotEpoch"]
            state["actions"]["%064x" % number].update(status="reserved")
        rig = Rig(state, observe=WORKING)
        rig.run_minutes(3 * 60)
        self.assertEqual(rig.said(), [])
        self.assertNotIn("432", rig.state().get("unstuck", {}))

    def test_a_queued_head_with_free_seats_is_timed_from_the_first_pass_that_saw_them_and_never_moved(self):
        state = queued_state(wait=600)
        for number, stage in ((433, "qa"), (434, "conformance")):
            state["tasks"][str(number)] = dict(copy.deepcopy(state["tasks"]["432"]), stage=stage, slotWait=T0 - 500 + number)
        rig = Rig(state)
        rig.run_minutes(5 * 60)
        self.assertEqual([rig.task(n)["slotWait"] for n in (432, 433, 434)], [T0 - 600, T0 - 500 + 433, T0 - 500 + 434])
        self.assertEqual([task["stage"] for task in rig.state()["tasks"].values()], ["qa", "qa", "conformance"])
        self.assertEqual(rig.lines, [])
        self.assertEqual(rig.state()["unstuck"]["432"]["free"], T0 + 60)
        self.assertNotIn("433", rig.state()["unstuck"])

    def test_the_free_seat_clock_starts_again_when_a_seat_is_taken_inside_the_bound(self):
        state = queued_state()
        lead = seat_three(state)
        state["actions"][lead]["status"] = "settled"
        del state["issueTeams"]["501"]
        state["tasks"]["501"]["stage"] = "owner-decision"
        rig = Rig(state)
        rig.run_minutes(9)
        self.assertEqual(rig.state()["unstuck"]["432"]["free"], T0 + 60)
        state = rig.state()
        state["tasks"]["501"]["stage"] = "development"
        rig.pass_(1)
        self.assertNotIn("free", rig.state().get("unstuck", {}).get("432", {}))

    def test_a_hold_the_broker_keeps_writing_is_never_dropped_and_the_task_never_queued(self):
        state = parked_state("qa")
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        hold = lambda now: dict(at="admission", kind="gate", reason="Task #432 requires resolve-requirement-correction", since=now, mark="m", stage="qa")
        task.update(stage="qa", approvedPlan="planhash", slotEpoch=state["epoch"], dispatchWait=hold(T0 - 60))
        stood = []

        def broker(rig):
            row = rig.task()
            if not row.get("dispatchWait"):
                stood.append(rig.now)
                row["dispatchWait"] = hold(rig.now)
        rig = Rig(state, world=broker)
        rig.run_minutes(6 * 60)
        self.assertEqual(stood, [])
        self.assertEqual(rig.lines, [])
        self.assertTrue(rig.task()["dispatchWait"])

    def test_a_resting_task_is_not_stamped_into_the_queue(self):
        state = parked_state("qa")
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        from kit.runtime import seat_yield
        task.update(stage="development", approvedPlan="planhash", slotEpoch=state["epoch"], slotWait=T0 - 7200, slotYielded=T0 - 7200)
        task["seatYields"] = [dict(at=T0 - 7200, step="s", mark=seat_yield.mark(state, 432), lead="x", kind="process", reason="r")]
        self.assertEqual(foresee.waiting(state, T0)[0]["place"], "resting")
        rig = Rig(state)
        rig.run_minutes(4 * 60)
        self.assertEqual(rig.task()["slotWait"], T0 - 7200)
        self.assertEqual(rig.task()["slotYielded"], T0 - 7200)
        self.assertEqual(len(rig.task()["seatYields"]), 1)


class OwnerQuestionAndBlockers(unittest.TestCase):
    def owner_state(self, **own):
        state = parked_state()
        task = state["tasks"]["432"]
        stop = task["ownerDecision"]
        for name in ("governor", "process", "defect", "question", "examined"):
            stop.pop(name, None)
        stop.update(at=T0, **own)
        task["approvedPlan"] = "planhash"
        return state

    def test_an_owner_stop_without_an_alert_is_never_resumed_over_hours(self):
        rig = Rig(self.owner_state())
        with patch("kit.runtime.owner_stop.resume") as resume:
            rig.run_minutes(5 * 60)
        resume.assert_not_called()
        self.assertTrue(rig.task()["ownerDecision"])
        self.assertEqual(rig.lines, [])

    def test_an_answered_question_is_released_by_question_hold_only(self):
        state = self.owner_state(waitsOn=[900], resume="development")
        state["productQuestions"] = {"q": dict(number=900, status="answered")}
        rig = Rig(state)
        with patch("kit.runtime.owner_stop.resume") as resume, patch("kit.runtime.stop_rulings.reexamine") as examine:
            rig.run_minutes(60)
        resume.assert_not_called()
        examine.assert_not_called()
        self.assertNotIn("ownerDecision", rig.task())
        self.assertEqual(len(rig.said()), 1)

    def test_a_release_that_raises_is_retried_the_next_pass(self):
        state = self.owner_state(waitsOn=[900], resume="development")
        state["productQuestions"] = {"q": dict(number=900, status="answered")}
        rig = Rig(state)
        with patch("kit.runtime.question_hold.release", side_effect=OSError("busy")):
            rig.run_minutes(20)
        self.assertTrue(rig.task().get("ownerDecision"))
        self.assertNotIn("episode", rig.state().get("unstuck", {}).get("432", {}))
        rig.run_minutes(2)
        self.assertNotIn("ownerDecision", rig.task())

    def test_a_question_whose_alert_is_open_is_left_alone_and_one_without_is_asked_again_once(self):
        state = self.owner_state(waitsOn=[900], resume="development", question="alertkey")
        state["productQuestions"] = {"q": dict(number=900, status="asked")}
        state["questions"] = {"alertkey": dict(state="open", action="product-question/900")}
        rig = Rig(state)
        rig.run_minutes(60)
        self.assertEqual((rig.alerts, rig.lines), ([], []))
        del state["questions"]
        other = Rig(state)
        other.run_minutes(60)
        self.assertEqual(len(other.alerts), 1)
        self.assertEqual(len([line for line in other.lines if "re-alert" in line]), 1)

    def test_a_failed_alert_is_retried_the_next_pass_not_settled(self):
        state = self.owner_state(waitsOn=[900], resume="development")
        state["productQuestions"] = {"q": dict(number=900, status="asked")}
        calls = []

        def alert(*args, **kwargs):
            calls.append(len(calls))
            if len(calls) == 1:
                raise OSError("HTTP 502")
        rig = Rig(state, alert=alert)
        rig.run_minutes(30)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len([line for line in rig.lines if "re-alert" in line]), 1)

    def blocked(self, blocker_state):
        state = parked_state()
        own = state["tasks"]["432"]["ownerDecision"]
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
        rig.run_minutes(5 * 60)
        self.assertEqual(rig.task()["stage"], "owner-decision")
        self.assertFalse(rig.said())
        self.assertTrue(rig.task(501)["ownerDecision"])

    def test_a_dependent_whose_blockers_are_delivered_is_released_and_a_failed_release_is_retried(self):
        rig = Rig(self.blocked("delivered"))
        with patch("kit.runtime.question_hold.release", side_effect=OSError("busy")):
            rig.run_minutes(5)
        self.assertEqual(rig.task()["stage"], "owner-decision")
        rig.run_minutes(1)
        self.assertNotEqual(rig.task()["stage"], "owner-decision")
        self.assertIn(432, queued(rig.state(), rig.now))

    def test_a_blocker_that_cannot_start_is_said_once_and_its_hold_is_never_dropped(self):
        rig = Rig(self.blocked("orphan"))
        with patch("kit.runtime.dispatch_wait.release") as release:
            rig.run_minutes(5 * 60)
        release.assert_not_called()
        said = [line for line in rig.said() if "waits on #501, which cannot start" in line]
        self.assertEqual(len(said), 1)
        self.assertEqual(rig.task()["stage"], "owner-decision")


class Seated(unittest.TestCase):
    def build(self):
        state = parked_state("development")
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        lead, work = "%064x" % 1, "%064x" % 2
        state["actions"][lead] = dict(id=lead, issue=432, stage="issue-team", status="acknowledged", epoch=state["epoch"], terminal="tl", acknowledgedAt=T0 - 9000)
        state["actions"][work] = dict(id=work, issue=432, stage="development", status="acknowledged", epoch=state["epoch"], terminal="tw",
                                      reservedAt=T0 - 60, sendClaimedAt=T0 - 50, acknowledgedAt=T0 - 40)
        state["issueTeams"]["432"] = lead
        task.update(stage="development", active=work, approvedPlan="p", slotEpoch=state["epoch"])
        for action in list(state["actions"].values()):
            if action.get("issue") == 432 and action["id"] not in (lead, work):
                action.update(status="settled", settledAt=T0 - 9000, acknowledgedAt=T0 - 9100, reservedAt=T0 - 9100, sendClaimedAt=T0 - 9100)
                (action.get("receiptRefusal") or {}).update(at=T0 - 9000)
        return state, lead, work

    def observer(self, box, lead, fail=()):
        def observe(action):
            minute = int((box[0].now - T0) // 60)
            if action["id"] == lead:
                return IDLE(dict(terminal="tl"))
            if minute in fail:
                raise TimeoutError("hc get timed out")
            return WORKING(dict(terminal="tw"))
        return observe

    def test_a_lead_whose_worker_works_is_never_touched_even_when_one_read_fails(self):
        for fail in ((), (61, 121)):
            state, lead, work = self.build()
            box = [None]
            rig = Rig(state, observe=self.observer(box, lead, fail))
            box[0] = rig
            rig.run_minutes(130)
            self.assertTrue(holds_lead(rig.state(), 432), fail)
            self.assertEqual(rig.state()["actions"][work]["status"], "acknowledged", fail)
            self.assertEqual(rig.lines, [], fail)

    def test_a_turn_the_broker_records_between_the_read_and_the_write_stops_the_rung(self):
        state, lead, work = self.build()
        box = [None]

        def observe(action):
            rig = box[0]
            minute = int((rig.now - T0) // 60)
            if action["id"] == lead or minute < 61:
                return IDLE(dict(terminal="tl" if action["id"] == lead else "tw"))
            live = rig.store.state
            following = "%064x" % 3
            if following not in live["actions"]:
                live["actions"][work].update(status="settled", settledAt=rig.now, disposition="approved")
                live["actions"][following] = dict(id=following, issue=432, stage="conformance", status="reserved", epoch=live["epoch"], reservedAt=rig.now)
                live["tasks"]["432"].update(active=following)
            return IDLE(dict(terminal="tw"))
        rig = Rig(state, observe=observe)
        box[0] = rig
        for _ in range(125):
            rig.pass_(1)
            if rig.said():
                break
        self.assertTrue(holds_lead(rig.state(), 432))
        self.assertEqual(rig.said(), [])

    def test_a_lead_that_does_not_work_past_the_bound_is_stood_down_and_the_task_queued(self):
        state, lead, work = self.build()
        state["actions"][work].update(status="settled", settledAt=T0 - 9000)
        state["tasks"]["432"]["active"] = None
        rig = Rig(state, observe=IDLE)
        rig.run_minutes(3 * 60)
        self.assertIsNone(holds_lead(rig.state(), 432))
        self.assertTrue([line for line in rig.lines if "fresh-worker" in line])


class Safety(unittest.TestCase):
    def test_no_rung_seats_a_task_so_the_cap_cannot_be_passed(self):
        state = process_stop()
        seat_three(state)
        rig = Rig(state, world=returns(Rig(process_stop())))
        seated = lambda s: sum(1 for number in range(1, 600) if holds_lead(s, number))
        before = seated(state)
        for _ in range(8 * 60):
            rig.pass_(1)
            self.assertEqual(seated(rig.state()), before)
            self.assertIsNone(holds_lead(rig.state(), 432))

    def test_an_idle_pass_with_no_faults_writes_nothing_and_says_nothing(self):
        state = parked_state()
        state["tasks"]["432"]["ownerDecision"]["at"] = T0 + 10 ** 7
        rig = Rig(state)
        rig.run_minutes(20)
        self.assertEqual((rig.store.writes, rig.lines), (0, []))

    def test_a_task_another_path_moved_this_pass_is_not_acted_on(self):
        rig = Rig(process_stop())
        real = unstuck.live_row
        with patch.object(unstuck, "live_row", side_effect=lambda state, issue, now: dict(real(state, issue, now), place="queued")):
            rig.pass_(31)
        self.assertEqual(rig.task()["stage"], "owner-decision")
        self.assertEqual(rig.state().get("unstuck", {}).get("432", {}).get("spent", []), [])

    def test_a_rung_that_raises_is_logged_once_counts_as_tried_and_other_tasks_are_served(self):
        state = process_stop()
        state["tasks"]["433"] = copy.deepcopy(state["tasks"]["432"])
        rig = Rig(state)
        with patch.dict(unstuck.DO, {"reexamine": lambda ctx: (_ for _ in ()).throw(KeyError("receipt"))}):
            rig.pass_(31)
        self.assertEqual(len([line for line in rig.lines if line.startswith("Unstuck failed: Task #")]), 2)
        self.assertEqual(rig.state()["unstuck"]["432"]["rung"], 1)
        rig.pass_(31)
        self.assertTrue([line for line in rig.lines if line.startswith("Unstuck: Task #432 fresh-worker")])

    def test_one_task_with_dirty_data_never_stops_the_others(self):
        for name, dirty in (("candidates None", lambda st: st.update(jobs={"j": dict(job="train-build", candidates=None, issues=None)})),
                            ("at a string", lambda st: st.update(unstuck={"432": dict(episode="x", rung=1, at="x", spent=["y"])})),
                            ("book a list", lambda st: st.update(unstuck=[1])),
                            ("slotWait a string", lambda st: st["tasks"]["433"].update(stage="qa", slotWait="soon", approvedPlan="p", slotEpoch=3)),
                            ("stale spent row", lambda st: st.update(unstuck={"432": dict(spent=[T0 - 3 * 86400])}))):
            state = process_stop()
            state["tasks"]["433"] = dict(stage="development", criteria=[])
            dirty(state)
            rig = Rig(state)
            rig.run_minutes(65)
            self.assertTrue([line for line in rig.said() if "reexamine" in line or "fresh-worker" in line], name)
            self.assertNotEqual(rig.state().get("unstuck", {}).get("432", {}).get("spent", [])[:1], [T0 - 3 * 86400], name)

    def test_a_stale_spent_row_expires_after_a_day(self):
        state = parked_state()
        state["tasks"]["432"]["ownerDecision"]["at"] = T0 + 10 ** 7
        state["unstuck"] = {"432": dict(spent=[T0 - 2 * 86400]), "9": dict(spent=[T0 - 60])}
        rig = Rig(state)
        rig.pass_(1)
        self.assertEqual(list(rig.state()["unstuck"]), ["9"])


class Units(unittest.TestCase):
    def test_train_members_and_the_nearest_to_merging_come_first(self):
        state = parked_state()
        for number, stage in ((10, "plan"), (11, "complete"), (12, "qa")):
            state["tasks"][str(number)] = dict(stage=stage)
        state["jobs"] = {"x/2026-01-01T00:00": dict(job="train-build", issues=[12], candidates=[dict(issue=99)]),
                         "bad": dict(job="train-build", issues=None, candidates=None)}
        self.assertEqual([unstuck.nearness(state, n) for n in (12, 11, 10)], [0, 1, 4])

    def test_tidy_clears_what_moved_on_and_drops_what_is_stale(self):
        state = dict(unstuck={"1": dict(episode="a", rung=1, at=T0, spent=[T0 - 5]), "2": dict(spent=[T0 - 3 * 86400]), "3": 5,
                              "4": dict(free=T0 - 9, spent=[])})
        unstuck.tidy(state, T0, {"1": "b"}, {"4"})
        self.assertEqual(state["unstuck"], {"1": dict(spent=[T0 - 5]), "4": dict(free=T0 - 9, spent=[])})
        self.assertFalse(unstuck.tidy(state, T0, {"1": "b"}, {"4"}))

    def test_a_terminal_that_cannot_be_read_is_unknown_never_dead(self):
        lead = dict(id="l", terminal="t1")

        def broken(_):
            raise TimeoutError("hc")
        self.assertIsNone(unstuck.live({}, {}, lead, broken))
        self.assertIs(unstuck.live({}, {}, lead, IDLE), False)
        self.assertIs(unstuck.live({}, {}, lead, WORKING), True)

    def test_due_rows_skip_a_task_that_waits_for_its_train_and_a_stage_the_process_takes(self):
        state = process_stop()
        rows = [dict(issue=432, stage="owner-decision", place="parked", who="process", reason="x", since=T0 - 7200)]
        self.assertEqual(len(unstuck.due_rows(state, rows, T0, 3, {})), 1)
        for stage in ("verify-task-completion", "publish-task-pr", "adjudicate-delivery-gate"):
            self.assertEqual(unstuck.due_rows(state, [dict(rows[0], stage=stage)], T0, 3, {}), [], stage)


class DryRunShape(unittest.TestCase):
    def test_every_ladder_name_is_a_function_and_none_restarts_at_plan(self):
        self.assertEqual(set(unstuck.RUNGS), set(unstuck.DO))
        self.assertNotIn("restart-at-plan", unstuck.RUNGS)


if __name__ == "__main__":
    unittest.main()
