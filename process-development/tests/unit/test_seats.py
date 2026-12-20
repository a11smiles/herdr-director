"""A seat is work: seats.holders is the one definition, seats.fill keeps every seat working, and every reading agrees."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import random
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import director, foresee, places, seat_yield, seats
from kit.runtime.dispatch import Refused

NOW = 100_000
FRESH = NOW - 10
OLD = NOW - 1000
STAGES = ("plan", "development", "qa", "conformance", "security", "verify-task-completion", "owner-decision", "complete")


def named_seats(state, live, cap):
    """The seats Selection's line names when every seat is taken (DirectorChannel.full_seats)."""
    import re
    from kit.runtime.director_channel import DirectorChannel
    text = DirectorChannel.full_seats(SimpleNamespace(broker=SimpleNamespace(capacity=lambda: (cap, live))), state)
    return {int(number) for number in re.findall(r"#(\d+) [^;(]+ \(", text)}


def place_of(state, issue, seated):
    return places.task_place(state, issue, seated=seated)


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state = copy.deepcopy(state)


def project(specs, cap):
    """A journal from generated specs: one Task for each, with the lead, the worker, the wait and the queue it names."""
    state = dict(project="p/r", epoch=1, owner=dict(machine="m", terminal="d"), landedTasks={}, stages={}, slotLent={},
                 issueTeams={}, actions={}, tasks={})
    live = set()
    for number, spec in specs.items():
        key = str(number)
        task = dict(stage=spec["stage"], slotEpoch=1, scope_evidence="e", criteria=["AC"], iterationStart=spec["iteration"],
                    slotAt=OLD)
        if spec["hold"]:
            task["dispatchWait"] = dict(kind="gate", reason="held by a gate", at="dispatch", since=OLD, stage=spec["stage"])
        lead = spec["lead"]
        if lead:
            action = dict(id=f"lead{number}", issue=number, stage="issue-team", epoch=1, terminal=f"t{number}",
                          status="acknowledged", acknowledgedAt=OLD)
            if lead == "launching":
                action.update(status="reserved", acknowledgedAt=None, reservedAt=FRESH)
            elif lead == "ended":
                action.update(status="settled", disposition="interrupted")
            elif lead == "dead":
                pass
            if lead in ("live", "launching"):
                live.add(action["terminal"])
            state["actions"][action["id"]] = action
            state["issueTeams"][key] = action["id"]
        if spec["worker"]:
            state["actions"][f"w{number}"] = dict(id=f"w{number}", issue=number, stage="development", epoch=1,
                                                 status="acknowledged", terminal=f"w{number}")
            live.add(f"w{number}")
        if spec["queued"] and not spec["worker"] and not lead:
            task["slotWait"] = spec["since"]
        state["tasks"][key] = task
    return state, live, cap


def specs_for(rng):
    return {number: dict(stage=(stage := rng.choice(STAGES)), lead=rng.choice((None, "live", "live", "ended", "launching", "dead")),
                         worker=rng.random() < 0.25 and stage not in ("owner-decision", "complete"), hold=rng.random() < 0.2, adm=rng.random() < 0.7, refuse=rng.random() < 0.1,
                         queued=rng.random() < 0.4, since=rng.randint(1, 900), iteration=rng.choice(("2026-12-01", "2026-12-15")))
            for number in range(100, 100 + rng.randint(1, 9))}


def expected(spec):
    """What the definition says of this spec, written out apart from the code under test: does the Task hold a seat?"""
    if spec["stage"] in ("owner-decision", "complete"):
        return spec["worker"]
    carried = spec["stage"] == "verify-task-completion"
    return spec["worker"] or (spec["lead"] in ("live", "launching") and spec["adm"] and not spec["hold"] and not carried)


def workable(spec):
    return (spec["stage"] not in ("owner-decision", "complete", "verify-task-completion") and spec["adm"] and not spec["hold"]
            and not spec["refuse"])


def world(state, live, cap, specs):
    """The channel of this world, and the seat a Task is given: a live lead, unless its gate refuses."""
    store = Store(state)
    seated = []
    def seat(issue, journal):
        spec = specs[issue]
        if not spec["adm"] or spec["hold"] or spec["refuse"] or spec["stage"] in ("owner-decision", "complete", "verify-task-completion"):
            raise Refused("its dispatch is refused at seating")
        _, current = store.read()
        name = f"seat{issue}"
        current["actions"][name] = dict(id=name, issue=issue, stage="issue-team", epoch=1, terminal=f"s{issue}", status="acknowledged",
                                        acknowledgedAt=NOW)
        current["issueTeams"][str(issue)] = name
        current["tasks"][str(issue)].pop("slotWait", None)
        current["tasks"][str(issue)]["slotAt"] = NOW
        store.state = current
        live.add(f"s{issue}")
        seated.append(issue)
    channel = SimpleNamespace(cfg=dict(machine="m"), store=store, enabled=lambda: True, broker=SimpleNamespace(capacity=lambda: (cap, live)),
                              boot_check_at=5)
    return channel, seat, seated


class SeatTests(unittest.TestCase):
    def test_a_seat_is_held_only_by_work_in_hand(self):
        state, live, _ = project({101: dict(stage="development", lead="live", worker=False, hold=False, adm=True, refuse=False,
                                            queued=False, since=1, iteration="2026-12-01")}, 3)
        self.assertEqual(seats.holders(state, live, NOW), {101: "lead live"})
        with self.subTest("a lead that cannot take any step holds nothing, with no idle wait"):
            state["tasks"]["101"]["dispatchWait"] = dict(kind="gate", reason="held", at="dispatch", since=NOW, stage="development")
            self.assertEqual(seats.holders(state, live, NOW), {})
            del state["tasks"]["101"]["dispatchWait"]
            state["tasks"]["101"]["seatWait"] = dict(cause="held", reason="await-admission", mark=seat_yield.mark(state, 101), at=NOW)
            self.assertEqual(seats.holders(state, live, NOW), {})
            state["tasks"]["101"]["stage"] = "qa"
            self.assertEqual(seats.holders(state, live, NOW), {101: "lead live"}, "its state changed: the recorded verdict is stale")
        with self.subTest("a worker out holds the seat, and a launch for its grace only"):
            state["actions"]["w"] = dict(id="w", issue=101, stage="qa", epoch=1, status="launched", terminal="tw")
            state["tasks"]["101"]["dispatchWait"] = dict(kind="gate", reason="held", at="dispatch", since=NOW, stage="qa")
            self.assertEqual(seats.holders(state, live | {"tw"}, NOW), {101: "qa out"})
            state["actions"].pop("w")
            state["actions"]["lead101"].update(status="reserved", reservedAt=NOW - 5)
            del state["tasks"]["101"]["dispatchWait"]
            self.assertEqual(seats.holders(state, set(), NOW), {101: "lead launching"})
            self.assertEqual(seats.holders(state, set(), NOW + seats.LAUNCH_GRACE + 10), {})

    def test_a_task_held_for_process_repair_or_with_a_settled_or_stale_worker_turn_holds_no_seat(self):
        """The live record: #31 at development 'with development out' while held for process repair, no session working."""
        state, live, _ = project({31: dict(stage="development", lead="live", worker=True, hold=False, adm=True, refuse=False,
                                           queued=False, since=1, iteration="2026-12-01")}, 3)
        self.assertEqual(seats.holders(state, live, NOW), {31: "development out"})
        state["actions"]["w31"]["stamp"] = NOW
        state["actions"]["w31"]["acknowledgedAt"] = OLD
        self.assertEqual(seats.holders(state, live - {"w31"}, NOW).get(31), "lead live", "its worker terminal is gone: a stale flag")
        state["actions"]["w31"]["status"] = "settled"
        self.assertEqual(seats.holders(state, live, NOW), {31: "lead live"}, "a settled turn is no worker out")
        state["tasks"]["31"].update(stage="owner-decision", ownerDecision=dict(governor="hold", process=True, reason="process repair"))
        state["actions"]["w31"]["status"] = "acknowledged"
        self.assertEqual(seats.holders(state, live, NOW), {}, "held for process repair: nobody works it, whatever turn is recorded")

    def test_the_free_seat_goes_to_the_first_task_with_work_and_a_refused_task_is_skipped_in_the_same_pass(self):
        specs = {n: dict(stage="development", lead=None, worker=False, hold=False, adm=True, refuse=False, queued=True, since=n,
                         iteration="2026-12-01") for n in (201, 202, 203)}
        specs[201]["refuse"] = True
        state, live, cap = project(specs, 2)
        channel, seat, seated = world(state, live, cap, specs)
        said = []
        with patch.object(seats, "admission_wait", return_value=None):
            text = seats.fill(channel, NOW, seat=seat, say=said.append, close=lambda *a: None)
        self.assertEqual(seated, [202, 203], "#201 is refused at seating and #202 and #203 take the seats in the same pass")
        self.assertEqual(text, "Seats 2/2: #202 development (lead live), #203 development (lead live); skipped at seating: "
                               "#201 (its dispatch is refused at seating)")
        self.assertEqual(said, [text])
        again = []
        with patch.object(seats, "admission_wait", return_value=None):
            seats.fill(channel, NOW + 1, seat=seat, say=again.append, close=lambda *a: None)
            seats.fill(channel, NOW + 2, seat=seat, say=again.append, close=lambda *a: None)
        self.assertEqual(again, ["Seats 2/2: #202 development (lead live), #203 development (lead live)"], "one line a change")

    def test_the_seats_after_a_pass_are_work_and_every_reading_of_them_agrees(self):
        rng = random.Random(7)
        for round_ in range(300):
            specs = specs_for(rng)
            cap = rng.randint(1, 4)
            state, live, cap = project(specs, cap)
            channel, seat, seated = world(state, live, cap, specs)
            before = {number: expected(spec) for number, spec in specs.items()}
            said = []
            with patch.object(seats, "admission_wait", side_effect=lambda ch, st, issue: None if specs[issue]["adm"] else dict(
                    cause="held", reason="its next step is a wait")), patch("kit.runtime.dispatch_wait.standing", lambda st, issue: st["tasks"][str(issue)].get("dispatchWait")):
                seats.fill(channel, NOW, seat=seat, say=said.append, close=lambda *a: None)
                state = channel.store.state
                held = seats.holders(state, live, NOW)
                ints = {issue for issue in held if type(issue) is int}
                with self.subTest(round=round_):
                    # (i) every holder has work in hand by the definition, written out apart from the code
                    for issue in ints:
                        spec = specs[issue]
                        self.assertTrue(before[issue] or issue in seated or spec["worker"], (issue, spec, held[issue]))
                    # no seat beyond the cap, and none counted for a Task the definition says holds none
                    self.assertLessEqual(len(held), max(cap, sum(before.values())))
                    for number, spec in specs.items():
                        if before[number]:
                            self.assertIn(number, ints, (number, spec))
                    # (ii) a free seat means that nothing else is workable
                    if len(held) < cap:
                        left = [number for number, spec in specs.items() if number not in ints and workable(spec)]
                        self.assertEqual(left, [], (specs, held))
                    # (iii) Selection's reading, the under-work reading and the panel's reading are the holders
                    named = named_seats(state, live, cap)
                    self.assertEqual(named, ints)
                    rows = {row["issue"]: row for row in foresee.waiting(state, NOW)}
                    self.assertEqual({issue for issue, row in rows.items() if row["place"] == "seated"}, ints & set(rows))
                    for issue in ints:
                        self.assertEqual(place_of(state, issue, ints)[0] in ("parked", "queued", "held"), False, issue)
                    # a queue that is seated in its priority: the earliest iteration first
                    order = [specs[issue]["iteration"] for issue in seated]
                    self.assertEqual(order, sorted(order))

    def test_a_seat_that_stays_empty_beside_workable_work_is_a_recorded_fault_and_never_silent(self):
        specs = {301: dict(stage="development", lead=None, worker=False, hold=False, adm=True, refuse=True, queued=True, since=5,
                           iteration="2026-12-01")}
        state, live, cap = project(specs, 2)
        channel, seat, _ = world(state, live, cap, specs)
        said = []
        with patch.object(seats, "admission_wait", return_value=None):
            seats.fill(channel, NOW, seat=seat, say=said.append, close=lambda *a: None)
            self.assertFalse([line for line in said if line.startswith("Seat fault")])
            seats.fill(channel, NOW + seats.FAULT_AFTER + 1, seat=seat, say=said.append, close=lambda *a: None)
        faults = [line for line in said if line.startswith("Seat fault:")]
        self.assertEqual(len(faults), 1)
        self.assertIn("#301", faults[0])
        self.assertEqual(len(channel.store.state["seatFaults"]), 1)
        for later in range(60):
            with patch.object(seats, "admission_wait", return_value=None):
                seats.fill(channel, NOW + seats.FAULT_AFTER + 2 + later * 400, seat=seat, say=said.append, close=lambda *a: None)
        self.assertLessEqual(len(channel.store.state["seatFaults"]), seats.FAULTS_KEPT)


if __name__ == "__main__":
    unittest.main()
