"""The last-resort resolver (unstuck) does three things only: re-examine a stop the process or the Governor holds, say that a
blocker cannot start, and raise a Question's Alert again. It never resumes a stop, stands a team down, writes a yield, drops a
hold, stamps a queue place or returns a Task to plan, and never touches a seat, a queue head, a hold or a Task that waits for its train. The passes are the broker's: one a minute, over simulated hours, on
the kit's own fixtures (the refused handoff of test_refused_handoff, the recorded states of the liveness world); only the
terminals and the tracker are faked."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import ast
import copy
import inspect
import unittest
from unittest.mock import patch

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
        getattr(unstuck, "TRIED", {}).clear()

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



def examines(state, issue, record, now, entry=False, declares=None):
    """A re-examination that changes the record, as stop_rulings.reexamine does when the kit release moved."""
    record["examined"] = record.get("examined", 0) + 1
    return "the kit release changed"


class ReExamine(unittest.TestCase):
    def test_a_governor_stop_is_only_re_examined_and_never_resumed_over_hours(self):
        rig = Rig(parked_state())
        with patch("kit.runtime.owner_stop.resume") as resume:
            rig.run_minutes(8 * 60)
        resume.assert_not_called()
        task = rig.task()
        self.assertEqual(task["stage"], "owner-decision")
        self.assertTrue(task["ownerDecision"].get("governor"))
        self.assertEqual(rig.lines, [])

    def test_a_process_stop_is_never_resumed_stood_down_or_sent_to_plan_over_two_days(self):
        state = process_stop()
        state["tasks"]["432"]["seatYields"] = [dict(at=T0 - 9000, step="s", mark=None, lead="x", kind="held", reason="r")]
        state["tasks"]["432"]["idleReplacements"] = {"qa": 2}
        before = copy.deepcopy(state["tasks"]["432"])
        rig = Rig(state)
        with patch("kit.runtime.owner_stop.resume") as resume, patch("kit.runtime.owner_park.resume_turns") as turns, \
                patch("kit.runtime.seat_yield.give_up") as give:
            rig.run_minutes(48 * 60)
        for mock in (resume, turns, give):
            mock.assert_not_called()
        self.assertEqual((rig.task(), rig.lines, rig.store.writes), (before, [], 0))

    def test_an_existing_pull_request_with_a_process_stop_is_never_resumed(self):
        state = new_state("o/r")
        state["epoch"], state["owner"] = 1, dict(machine="m", terminal="t")
        entry = dict(next="resume-existing-pr", pr=9, head="h" * 40, ownerDecision=dict(
            process=True, at=T0 - 3 * 3600, reason="the process holds it", stage="verify-existing-pr", resume="verify-existing-pr", receipt="x"))
        state.setdefault("migrationInventory", {})["413"] = copy.deepcopy(entry)
        rig = Rig(state)
        with patch("kit.runtime.owner_park.resume_turns") as turns:
            rig.run_minutes(5 * 60)
        turns.assert_not_called()
        self.assertEqual(rig.state()["migrationInventory"]["413"], entry)

    def test_a_re_examination_that_changes_the_record_is_said_once_per_bound_and_counted(self):
        rig = Rig(parked_state())
        with patch("kit.runtime.stop_rulings.reexamine", side_effect=examines):
            rig.run_minutes(3 * 60)
        self.assertEqual(len(rig.said()), 3)
        self.assertEqual(len(rig.state()["unstuck"]["432"]["spent"]), 3)

    def test_a_re_examination_that_changes_nothing_writes_nothing_and_says_nothing(self):
        rig = Rig(parked_state())
        with patch("kit.runtime.stop_rulings.reexamine", return_value=None) as examine:
            rig.run_minutes(8 * 60)
        self.assertEqual((rig.lines, rig.store.writes), ([], 0))
        self.assertLessEqual(examine.call_count, 9)

    def test_at_the_daily_cap_nothing_is_done_and_it_is_said_once_never_an_alert(self):
        rig = Rig(parked_state())
        with patch("kit.runtime.stop_rulings.reexamine", side_effect=examines):
            rig.run_minutes(23 * 60)
        self.assertEqual(len([line for line in rig.lines if "capped" in line]), 1)
        self.assertLessEqual(len([line for line in rig.said() if "reexamine" in line]), unstuck.CAP)
        self.assertEqual(rig.alerts, [])

    def test_the_same_pass_twice_and_a_restart_do_not_act_twice(self):
        rig = Rig(parked_state())
        with patch("kit.runtime.stop_rulings.reexamine", side_effect=examines):
            rig.pass_(181)
            writes, lines = rig.store.writes, list(rig.lines)
            self.assertGreater(writes, 0)
            rig.pass_(0)
            again = Rig(rig.state())
            again.now, again.seen = rig.now, rig.seen
            again.pass_(0)
        self.assertEqual((rig.store.writes, rig.lines[:len(lines)]), (writes, lines))
        self.assertEqual(again.store.writes, 0)

    def test_a_stop_another_path_moved_this_pass_is_not_re_examined(self):
        rig = Rig(parked_state())
        real = unstuck.live_row
        with patch.object(unstuck, "live_row", side_effect=lambda state, issue, now: dict(real(state, issue, now), place="queued")), \
                patch("kit.runtime.stop_rulings.reexamine", side_effect=examines):
            rig.pass_(181)
        self.assertEqual((rig.lines, rig.store.writes), ([], 0))

    def test_no_code_in_unstuck_resumes_stands_down_or_writes_a_yield_a_hold_or_a_plan(self):
        tree = ast.parse(inspect.getsource(unstuck))
        tree.body[0].value.value = ""        # the module's own description
        text = ast.dump(tree)
        for word in ("resume", "resume_turns", "give_up", "seatYields", "idleReplacements", "slotWait", "approvedPlan",
                     "planReturn", "recall_team", "release", "owner_stop"):
            self.assertNotIn(word, text, word)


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
        self.assertEqual((rig.lines, rig.store.writes), ([], 0))

    def test_a_queued_head_with_free_seats_is_never_touched_over_hours(self):
        state = queued_state(wait=600)
        for number, stage in ((433, "qa"), (434, "conformance")):
            state["tasks"][str(number)] = dict(copy.deepcopy(state["tasks"]["432"]), stage=stage, slotWait=T0 - 500 + number)
        rig = Rig(state)
        before = copy.deepcopy(state["tasks"])
        rig.run_minutes(5 * 60)
        self.assertEqual((rig.state()["tasks"], rig.lines, rig.store.writes), (before, [], 0))

    def test_a_task_whose_lead_is_reserved_or_launched_is_never_stamped_into_the_queue(self):
        state = parked_state("development")
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        lead = "%064x" % 1
        state["actions"][lead] = dict(id=lead, issue=432, stage="issue-team", status="launched", epoch=state["epoch"], terminal="tl",
                                      reservedAt=T0 - 30, sendClaimedAt=T0 - 20, transport="send-claimed")
        state["issueTeams"]["432"] = lead
        task.update(stage="development", active=None, approvedPlan="p", slotEpoch=state["epoch"])
        for action in list(state["actions"].values()):
            if action.get("issue") == 432 and action["id"] != lead:
                action.update(status="settled", settledAt=T0 - 9000, acknowledgedAt=T0 - 9100, reservedAt=T0 - 9100, sendClaimedAt=T0 - 9100)
                action.pop("receiptRefusal", None)
        rig = Rig(state, observe=WORKING)
        rig.run_minutes(3 * 60)
        self.assertNotIn("slotWait", rig.task())
        self.assertEqual((rig.lines, rig.store.writes), ([], 0))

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
        self.assertEqual(rig.store.writes, 0)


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

    def test_an_answered_question_is_left_to_the_kit_and_nothing_is_released(self):
        state = self.owner_state(waitsOn=[900], resume="development")
        state["productQuestions"] = {"q": dict(number=900, status="answered")}
        rig = Rig(state)
        with patch("kit.runtime.owner_stop.resume") as resume, patch("kit.runtime.question_hold.release") as release, \
                patch("kit.runtime.stop_rulings.reexamine") as examine:
            rig.run_minutes(3 * 60)
        for mock in (resume, release, examine):
            mock.assert_not_called()
        self.assertEqual((rig.lines, rig.store.writes), ([], 0))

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

    def test_a_dependent_whose_blockers_are_delivered_is_left_to_the_kits_own_release(self):
        rig = Rig(self.blocked("delivered"))
        with patch("kit.runtime.question_hold.release") as release:
            rig.run_minutes(3 * 60)
        release.assert_not_called()
        self.assertEqual((rig.task()["stage"], rig.lines, rig.store.writes), ("owner-decision", [], 0))

    def test_a_blocker_that_cannot_start_is_said_once_and_its_hold_is_never_dropped(self):
        rig = Rig(self.blocked("orphan"))
        with patch("kit.runtime.dispatch_wait.release") as release:
            rig.run_minutes(5 * 60)
        release.assert_not_called()
        said = [line for line in rig.said() if "waits on #501, which cannot start" in line]
        self.assertEqual(len(said), 1)
        self.assertEqual(rig.task()["stage"], "owner-decision")


class Seated(unittest.TestCase):
    def build(self, worker=True):
        state = parked_state("development")
        task = state["tasks"]["432"]
        task.pop("ownerDecision")
        lead, work = "%064x" % 1, "%064x" % 2
        state["actions"][lead] = dict(id=lead, issue=432, stage="issue-team", status="acknowledged", epoch=state["epoch"], terminal="tl", acknowledgedAt=T0 - 9000)
        state["issueTeams"]["432"] = lead
        task.update(stage="development", active=None, approvedPlan="p", slotEpoch=state["epoch"])
        if worker:
            state["actions"][work] = dict(id=work, issue=432, stage="development", status="acknowledged", epoch=state["epoch"], terminal="tw",
                                          reservedAt=T0 - 60, sendClaimedAt=T0 - 50, acknowledgedAt=T0 - 40)
            task["active"] = work
        for action in list(state["actions"].values()):
            if action.get("issue") == 432 and action["id"] not in (lead, work):
                action.update(status="settled", settledAt=T0 - 3660, acknowledgedAt=T0 - 9100, reservedAt=T0 - 9100, sendClaimedAt=T0 - 9100)
                action.pop("receiptRefusal", None)
        return state

    def test_a_seat_is_never_touched_whatever_its_lead_or_worker_reads_for_days(self):
        for worker in (True, False):
            for observe in (IDLE, WORKING, lambda action: None):
                rig = Rig(self.build(worker), observe=observe)
                before = copy.deepcopy(rig.state())
                rig.run_minutes(3 * 60)
                self.assertTrue(holds_lead(rig.state(), 432), (worker, observe))
                self.assertEqual((rig.state()["actions"], rig.task(), rig.lines, rig.store.writes), (before["actions"], before["tasks"]["432"], [], 0))


class Safety(unittest.TestCase):
    def test_no_pass_seats_a_task_so_the_cap_cannot_be_passed(self):
        state = process_stop()
        seat_three(state)
        rig = Rig(state)
        seated = lambda s: sum(1 for number in range(1, 600) if holds_lead(s, number))
        before = seated(state)
        with patch("kit.runtime.stop_rulings.reexamine", side_effect=examines):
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

    def test_a_re_examination_that_raises_is_said_once_and_other_tasks_are_served(self):
        state = parked_state()
        state["tasks"]["433"] = copy.deepcopy(state["tasks"]["432"])
        rig = Rig(state)
        with patch("kit.runtime.stop_rulings.reexamine", side_effect=KeyError("receipt")):
            rig.run_minutes(3 * 60)
        self.assertEqual(len([line for line in rig.lines if line.startswith("Unstuck failed: Task #")]), 2)

    def test_one_task_with_dirty_data_never_stops_the_others(self):
        for name, dirty in (("candidates None", lambda st: st.update(jobs={"j": dict(job="train-build", candidates=None, issues=None)})),
                            ("at a string", lambda st: st.update(unstuck={"432": dict(episode="x", rung=1, at="x", spent=["y"])})),
                            ("book a list", lambda st: st.update(unstuck=[1])),
                            ("slotWait a string", lambda st: st["tasks"]["433"].update(stage="qa", slotWait="soon", approvedPlan="p", slotEpoch=3)),
                            ("ownerDecision a string", lambda st: st["tasks"]["433"].update(ownerDecision="x")),
                            ("stale spent row", lambda st: st.update(unstuck={"432": dict(spent=[T0 - 3 * 86400])}))):
            state = parked_state()
            own = state["tasks"]["432"]["ownerDecision"]
            for key in ("governor", "defect", "stopped", "question"):
                own.pop(key, None)
            own.update(waitsOn=[900], resume="development", at=T0)
            state["productQuestions"] = {"q": dict(number=900, status="asked")}
            state["tasks"]["433"] = dict(stage="development", criteria=[])
            dirty(state)
            rig = Rig(state)
            rig.run_minutes(10)
            self.assertEqual(len(rig.alerts), 1, name)
            self.assertNotEqual(rig.state().get("unstuck", {}).get("432", {}).get("spent", [])[:1], [T0 - 3 * 86400], name)

    def test_a_stale_spent_row_expires_after_a_day(self):
        state = parked_state()
        state["tasks"]["432"]["ownerDecision"]["at"] = T0 + 10 ** 7
        state["unstuck"] = {"432": dict(spent=[T0 - 2 * 86400]), "9": dict(spent=[T0 - 60])}
        rig = Rig(state)
        rig.pass_(1)
        self.assertEqual(list(rig.state()["unstuck"]), ["9"])

    def test_a_task_with_nothing_moving_costs_at_most_one_append_per_distinct_state_in_eight_hours(self):
        state = parked_state()
        own = state["tasks"]["432"]["ownerDecision"]
        for key in ("governor", "defect", "stopped", "question"):
            own.pop(key, None)
        own.update(waitsOnTasks=[501], at=T0 - 3 * 3600)
        rig = Rig(state)
        rig.run_minutes(8 * 60)
        self.assertEqual(rig.store.writes, 1)
        self.assertEqual(len(rig.said()), 1)


class Units(unittest.TestCase):
    def test_train_members_and_the_nearest_to_merging_come_first(self):
        state = parked_state()
        for number, stage in ((10, "plan"), (11, "complete"), (12, "qa")):
            state["tasks"][str(number)] = dict(stage=stage)
        state["jobs"] = {"x/2026-01-01T00:00": dict(job="train-build", issues=[12], candidates=[dict(issue=99)]),
                         "bad": dict(job="train-build", issues=None, candidates=None)}
        self.assertEqual([unstuck.nearness(state, n) for n in (12, 11, 10)], [0, 1, 4])

    def test_tidy_clears_what_moved_on_and_drops_what_is_stale(self):
        state = dict(unstuck={"1": dict(episode="a", rung=1, at=T0, spent=[T0 - 5]), "2": dict(spent=[T0 - 3 * 86400]), "3": 5})
        unstuck.tidy(state, T0, {"1": "b"})
        self.assertEqual(state["unstuck"], {"1": dict(spent=[T0 - 5])})
        self.assertFalse(unstuck.tidy(state, T0, {"1": "b"}))

    def test_due_rows_skip_a_task_that_waits_for_its_train_and_a_stage_the_process_takes(self):
        state = process_stop()
        rows = [dict(issue=432, stage="owner-decision", place="parked", who="process", reason="x", since=T0 - 7200)]
        self.assertEqual(len(unstuck.due_rows(state, rows, T0, 3, {})), 1)
        for stage in ("verify-task-completion", "publish-task-pr", "adjudicate-delivery-gate"):
            self.assertEqual(unstuck.due_rows(state, [dict(rows[0], stage=stage)], T0, 3, {}), [], stage)


class DryRunShape(unittest.TestCase):
    def test_no_brief_tells_a_worker_the_process_returned_its_task_to_plan(self):
        from kit.runtime import operational
        self.assertEqual(operational.draft_brief({}, dict(planReturn=dict(kind="unstuck", tried=["reexamine"]))), ("", None))


    def test_the_only_rung_is_a_re_examination(self):
        self.assertEqual((unstuck.RUNGS, set(unstuck.DO)), (("reexamine",), {"reexamine"}))


if __name__ == "__main__":
    unittest.main()
