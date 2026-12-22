"""Sessions of finished work are closed, a receipt refused for good ends its turn, and a lost launch is recorded."""
import copy
import json
import subprocess
import unittest

from kit.runtime import lingering_sessions as ls
from kit.runtime import monitor
from kit.runtime.journal import Conflict

NOW = 1_800_000_000
CFG = dict(project="o/proj", machine="m", worktree="/w/proj")
SETTLED, LOST, DEAD, OLDER, TEXT, LEAD, STRAY, LIVE = ("%x" % n * 64 for n in range(1, 9))


class Store:
    def __init__(self, state):
        self.state, self.writes = state, 0

    def read(self):
        return self.writes, copy.deepcopy(self.state)

    def append(self, tip, state):
        if tip != self.writes:
            raise Conflict("moved")
        self.state, self.writes = copy.deepcopy(state), self.writes + 1
        return self.writes


def row(key, status, stage="security", issue=7, **more):
    return dict(dict(id=key, status=status, stage=stage, issue=issue, epoch=1, ordinal=1), **more)


def journal():
    refused = dict(at=NOW - 4000, count=3, reason="acknowledgment lacks matching launch receipt")
    return dict(project=CFG["project"], epoch=1, owner=dict(machine="m", terminal="t0"), directorLaunch=dict(id="9" * 64, terminal="t0"),
                tasks={"7": dict(active=DEAD), "8": dict(textCorrection=dict(action=TEXT, status="settled"))},
                actions={SETTLED: row(SETTLED, "settled", terminal="t1", settledAt=NOW - 600, disposition="approved"),
                         LOST: row(LOST, "reserved", stage="backlog-filing", transport="send-claimed", sendClaimedAt=NOW - 900),
                         DEAD: row(DEAD, "acknowledged", terminal="t3", receiptRefusal=refused, acknowledgedAt=NOW - 5000),
                         TEXT: row(TEXT, "acknowledged", stage="requirement-review", issue=8, terminal="t4", planningSubject="text",
                                   lastRefusal="differs"),
                         LEAD: row(LEAD, "acknowledged", stage="issue-team", terminal="t5")})


def quiet():
    state = journal()
    for key in (DEAD, TEXT):
        del state["actions"][key]
    return state


def terminal(address, receipt, *, name="worker", project=CFG["project"], age=7200):
    return dict(address=address, name=name, state="live", labels={"process.action": receipt, "process.project": project},
                created_ms=(NOW - age) * 1000)


class Hc:
    def __init__(self, *terminals):
        self.terminals, self.calls = {t["address"]: t for t in terminals}, []

    def __call__(self, argv, **how):
        self.calls.append(argv[1:3])
        if argv[:2] == ["hc", "ls"]:
            rows = [{k: t[k] for k in ("address", "name", "state")} for t in self.terminals.values()]
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(terminals=rows)), "")
        if argv[:2] == ["hc", "get"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.terminals[argv[-1]]), "")
        if argv[1] == "rm":
            self.terminals.pop(argv[2], None)
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    def closed(self):
        return sorted({call[1] for call in self.calls if call[0] == "kill"})


class LingeringSessions(unittest.TestCase):
    def pass_(self, hc, state=None, memory=None, at=NOW, **more):
        said, store = [], Store(state or journal())
        closed = ls.sweep(CFG, store, {} if memory is None else memory, clock=lambda: at, run=hc, out=said.append,
                          find=lambda *_: None, **more)
        return closed, said, store

    def test_a_settled_worker_is_closed_and_a_lead_the_director_and_an_alert_are_not(self):
        hc = Hc(terminal("t1", SETTLED), terminal("t5", LEAD), terminal("t0", "9" * 64), terminal("t6", SETTLED, name="ask-q"),
                terminal("t7", SETTLED, project="o/other"), terminal("t8", SETTLED, name="start-proj"))
        closed, said, _ = self.pass_(hc, state=quiet())
        self.assertEqual((closed, hc.closed()), (["t1"], ["t1"]))
        self.assertEqual(said, ["Closed 1 sessions of settled work: t1 worker"])
        self.assertEqual(self.pass_(Hc(terminal("t1", SETTLED)), state=quiet(), memory=dict(due=NOW + 5))[0], [])

    def test_a_session_nothing_points_at_is_said_once_after_its_bound_and_a_young_one_is_left(self):
        hc, memory = Hc(terminal("t9", STRAY), terminal("t10", STRAY, age=60)), {}
        self.assertEqual(self.pass_(hc, state=quiet(), memory=memory)[0], [])
        closed, said, _ = self.pass_(hc, state=quiet(), memory=memory, at=NOW + 90)
        self.assertEqual((closed, hc.closed()), (["t9"], ["t9"]))
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0].startswith("Session fault: t9 worker was live with no unsettled action"))

    def test_a_receipt_refused_for_good_and_a_turn_settled_by_another_route_end_and_close_their_sessions(self):
        hc = Hc(terminal("t3", DEAD), terminal("t4", TEXT), terminal("t5", LEAD))
        closed, said, store = self.pass_(hc)
        actions = store.state["actions"]
        self.assertEqual(sorted(closed), ["t3", "t4"])
        self.assertEqual([actions[key]["status"] for key in (DEAD, TEXT, LEAD)], ["settled", "settled", "acknowledged"])
        self.assertEqual(actions[DEAD]["disposition"], "interrupted")
        self.assertIn("refused 3 times", actions[DEAD]["endedBy"]["reason"])
        self.assertEqual(actions[TEXT]["endedBy"]["reason"], "its correction was settled by another route")
        self.assertIsNone(store.state["tasks"]["7"]["active"])
        self.assertEqual(self.pass_(hc, state=store.state, at=NOW + 90)[1], [])

    def test_a_refusal_still_inside_its_bound_or_answered_by_an_acknowledgment_ends_nothing(self):
        state = journal()
        state["actions"][DEAD]["receiptRefusal"]["at"] = NOW - 100
        state["actions"][TEXT]["status"] = "settled"
        self.assertEqual(self.pass_(Hc(terminal("t3", DEAD)), state=state)[2].writes, 0)
        state["actions"][DEAD]["receiptRefusal"]["at"] = NOW - 4000
        state["actions"][DEAD]["acknowledgedAt"] = NOW - 10
        self.assertIsNone(ls.refused_out(state["actions"][DEAD], NOW))

    def test_a_launch_herdr_carries_but_the_journal_lost_is_recorded_and_its_turn_given_time_to_be_read(self):
        store, said = Store(quiet()), []
        memory = {}
        state = store.state
        state["actions"][LOST]["receiptRefusal"] = dict(at=NOW - 4000, count=3, reason="acknowledgment lacks matching launch receipt")
        closed = ls.sweep(CFG, store, memory, clock=lambda: NOW, run=Hc(terminal("t11", LOST)), out=said.append, find=lambda *_: "t11")
        row_ = store.state["actions"][LOST]
        self.assertEqual((row_["status"], row_["terminal"], closed), ("launched", "t11", []))
        self.assertTrue(said[0].startswith("Launch of backlog-filing for #7 recorded from Herdr"))
        ls.sweep(CFG, store, memory, clock=lambda: NOW + 90, run=Hc(terminal("t11", LOST)), out=said.append, find=lambda *_: "t11")
        self.assertEqual(store.state["actions"][LOST]["status"], "launched")
        later = NOW + 400
        ls.sweep(CFG, store, memory, clock=lambda: later, run=Hc(terminal("t11", LOST)), out=said.append, find=lambda *_: "t11")
        self.assertEqual(store.state["actions"][LOST]["status"], "settled")

    def test_without_a_configured_deadline_a_lost_launch_is_read_back_after_the_default(self):
        store = Store(quiet())
        store.state["actions"][LOST].update(reservedAt=NOW - 100)
        monitor.reconcile_ack(CFG, store, LOST, lambda: True, {}, find=lambda *_: "t11", now=lambda: NOW)
        self.assertEqual(store.state["actions"][LOST]["status"], "reserved")
        monitor.reconcile_ack(CFG, store, LOST, lambda: True, {}, find=lambda *_: "t11", now=lambda: NOW + monitor.ACK_DEADLINE)
        self.assertEqual((store.state["actions"][LOST]["status"], store.state["actions"][LOST]["terminal"]), ("launched", "t11"))
