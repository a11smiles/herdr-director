"""Selection decides from recorded facts with a function that touches nothing; measuring and handing out are separate."""
import copy
import io
import itertools
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import scope_intake
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Conflict
from kit.runtime.scope_intake import decide, fact_inputs, register_selected
from test_effects import MemoryStore

# The documented order in which one pass offers a free seat: the blocker a held Task waits on, the queue head (an
# existing PR that waits for a slot), an existing PR row, an unstarted Task, and the blocker of a later iteration.
LENT, HEAD, EXISTING, UNSTARTED, LATER = ORDER = [123, 456, 789, 321, 654]
NOW = 10_000
STATES = ["startable", "notready", "parked", "missing", "stale-inputs"]
KIND = {LENT: "row", EXISTING: "existing", UNSTARTED: "row", LATER: "row"}


def world(states):
    """The journal state, the queue and the claimed Tasks for one pass: the fact of each candidate as `states` says."""
    state = new_state("r")
    state.update(epoch=1, project="o/r", owner=dict(machine="host", terminal="t1"))
    state["tasks"] = {"999": dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                  ownerDecision=dict(waitsOnTasks=[LENT, LATER], ask=False))}
    state["migrationInventory"] = {str(HEAD): dict(next="resume-existing-pr", slotWait=5, pr=9, head="h", iterationStart="2026-12-01"),
                                   str(EXISTING): dict(next="resume-existing-pr", pr=8, head="g", row=dict(issue=EXISTING, status="Old"))}
    claimed = {999}
    if states[HEAD] == "parked":
        state["migrationInventory"][str(HEAD)]["ownerDecision"] = dict(pr=9, head="h")
    if states[HEAD] == "notready":
        claimed.add(HEAD)
    queue = dict(iteration="week", starts={"week": "2026-12-01", "later": "2027-01-01"}, titles={},
                 issues=[dict(issue=LENT, parent=9, status="Todo", iteration="week"),
                         dict(issue=UNSTARTED, parent=9, status="Todo", iteration="week"),
                         dict(issue=LATER, parent=9, status="Todo", iteration="later")],
                 existing=[dict(issue=EXISTING, parent=9, status="In Progress", iteration="week")])
    rows = {row["issue"]: row for row in [*queue["issues"], *queue["existing"]]}
    facts = {}
    for issue, how in states.items():
        if issue == HEAD or how == "missing":
            continue
        fact = dict(kind=KIND[issue], startable=how == "startable", next="x", reason="" if how == "startable" else how,
                    blockedBy=[], measuredAt=NOW - 1, held=False,
                    inputs=fact_inputs(rows[issue], state["migrationInventory"], issue))
        if how == "stale-inputs":
            fact["inputs"] = dict(row="other", receipt="other")
        facts[str(issue)] = fact
    state["candidateFacts"] = facts
    return state, queue, claimed


class PureDecisionTests(unittest.TestCase):
    def test_deciding_reads_the_record_and_nothing_else(self):
        state, queue, claimed = world({issue: "startable" for issue in ORDER})
        def touched(*_, **__):
            raise AssertionError("decide reached outside the record")
        before = copy.deepcopy((state, queue))
        with patch.object(subprocess, "run", touched), patch.object(subprocess, "Popen", touched), \
                patch.object(scope_intake, "query", touched), patch.object(scope_intake, "save_bytes", touched), \
                patch("kit.runtime.effects.deliver", touched), patch("builtins.open", touched), \
                patch("kit.runtime.journal.Conflict", touched):
            found = decide(state, queue, claimed, touched, NOW, own=True, blockers=True)
            seen = decide(state, queue, claimed, None, NOW, own=True, blockers=True, tried={LENT: "gone"})
        self.assertEqual((found[0]["issue"], seen[0]["issue"]), (LENT, HEAD))
        self.assertEqual((state, queue), before, "the record it was given is left as it was")
        self.assertEqual((found.loans, found.after), ({}, [(LENT, None)]), "the picked blocker gives its slot back once it was handed out")
        # a candidate nobody measured is a measurement wanted, never a pick
        bare = decide(dict(state, candidateFacts={}), queue, claimed, None, NOW, own=True, blockers=True)
        self.assertEqual((bare[0]["issue"], [w["issue"] for w in bare.wanted][:1], bare.passed[0]), (HEAD, [LENT], (LENT, "not measured yet")))

    def test_a_record_that_cannot_be_read_is_a_reason_never_an_error(self):
        state, queue, claimed = world({issue: "startable" for issue in ORDER})
        junk = [None, 0, "x", [], [None], {"x": None}, True, 1.5]
        fields = ["candidateFacts", "migrationInventory", "tasks", "slotLent", "taskRecovery", "boardOrder", "slotWait"]
        for field, value in itertools.product(fields, junk):
            with self.subTest(field=field, value=repr(value)):
                found = decide(dict(state, **{field: value}), queue, claimed, None, NOW, own=True, blockers=True)
                self.assertEqual(len(found), 4)
        for field, value in itertools.product(["issues", "existing", "others", "starts", "titles", "iteration"], junk):
            with self.subTest(queue=field, value=repr(value)):
                self.assertEqual(len(decide(state, dict(queue, **{field: value}), claimed, None, NOW, own=True, blockers=True)), 4)
        for value in junk:
            with self.subTest(fact=repr(value)):
                facts = {str(issue): value for issue in ORDER}
                self.assertEqual(len(decide(dict(state, candidateFacts=facts), queue, claimed, None, NOW, own=True, blockers=True)), 4)
                parts = dict(kind=value, startable=value, measuredAt=value, inputs=value, reason=value, held=value, blockedBy=value, review=value)
                facts = {str(issue): dict(parts) for issue in ORDER}
                self.assertEqual(len(decide(dict(state, candidateFacts=facts), queue, claimed, None, NOW, own=True, blockers=True)), 4)
                self.assertEqual(len(decide(state, queue, value, None, value, own=True, blockers=True, seated=value, tried=value)), 4)
        # a fact measured from a row or receipt that has moved is stale, whatever else it says
        facts = dict(state["candidateFacts"], **{"x": 1, "123": dict(state["candidateFacts"]["123"], inputs="late")})
        self.assertEqual(decide(dict(state, candidateFacts=facts), queue, claimed, None, NOW, own=True, blockers=True)[0]["issue"], HEAD)
        # a part of the record that cannot be read is named and left out; the rest of the decision stands
        bad = decide(dict(state, slotLent={"x": {}, "123": dict(reason="r", at=1)}), queue, claimed, None, NOW, own=True, blockers=True)
        self.assertEqual(bad[0]["issue"], LENT)
        self.assertTrue(any("'x'" in text and "ignored" in text for text in bad.faults), bad.faults)
        mixed = dict(stage="owner-decision", ownerDecision=dict(waitsOnTasks=[1, "a"], ask=False))
        wrong = decide(dict(state, tasks=dict(state["tasks"], **{"902": mixed})), queue, claimed, None, NOW, own=True, blockers=True)
        self.assertEqual(wrong[0]["issue"], HEAD)
        self.assertEqual(len(wrong.faults), 1)
        self.assertTrue(wrong.faults[0].startswith("the Tasks a held Task waits on could not be read"), wrong.faults)
        broken = decide(dict(state, tasks=None), queue, claimed, 7, "now", own=True, blockers=True)
        self.assertEqual((broken[0]["issue"], len(broken.faults)), (EXISTING, 2), broken.faults)
        # whatever else fails inside is said as one fault and selects nothing
        with patch.object(scope_intake, "_decide", side_effect=KeyError("x")):
            lost = decide(state, queue, claimed, None, NOW, own=True)
        self.assertEqual((lost[0], len(lost.faults)), (None, 1))
        self.assertTrue(lost.faults[0].startswith("decision failed on ") and lost.faults[0].endswith("nothing is selected this pass"))

    def test_the_pick_is_the_first_startable_candidate_in_documented_order_whatever_the_facts_of_the_others(self):
        for states in itertools.product(STATES, repeat=len(KIND)):
            for head in ("startable", "parked", "notready"):
                how = {**dict(zip(KIND, states)), HEAD: head}
                state, queue, claimed = world(how)
                found = decide(state, queue, claimed, None, NOW, own=True, blockers=True)
                expected = next((issue for issue in ORDER if how[issue] == "startable"), None)
                with self.subTest(how=how):
                    self.assertEqual((found[0] or {}).get("issue"), expected)
                    ahead = ORDER[:ORDER.index(expected)] if expected else ORDER
                    owed = {issue for issue in ahead if issue != HEAD and how[issue] in ("missing", "stale-inputs")}
                    self.assertEqual({w["issue"] for w in found.wanted}, owed)


class FillTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        state = new_state("r")
        state.update(epoch=1, owner=dict(machine="host", terminal="t1"), scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        self.store.state.update(state)
        self.asked = []

    def select(self, rows, *, coverage=None, ready=None):
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
        def check(root, issue):
            self.asked.append(issue)
            return True
        claimed = set(map(int, self.store.state.get("tasks", {})))
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            return register_selected(dict(machine="host", witness=root + "/head"), self.store, dict(slug="r", root=root),
                                     dict(issues=rows, iteration="week"), claimed, 1, lambda: True, observe=observe,
                                     ready=ready or check, coverage=coverage, blockers=lambda *_: [])

    def test_three_free_seats_are_filled_in_one_pass_each_though_no_fact_was_recorded_and_the_facts_are_kept_once(self):
        rows = [dict(issue=n, parent=9, status="Todo") for n in (31, 32, 33, 34)]
        picked = [self.select(rows)["issue"] for _ in range(3)]
        self.assertEqual(picked, [31, 32, 33])
        # each pass measured and then decided again in the same pass: no pass was spent only on measuring
        self.assertEqual(self.asked, [31, 32, 33])
        self.assertNotIn("candidateFacts", self.store.state, "a fact is kept for the pass and never written to the journal")
        tip = self.store.tip
        self.assertEqual(self.select(rows)["issue"], 34)
        self.assertEqual(self.store.tip - tip, 1, "the registration is the only write")

    def test_a_measurement_that_fails_for_any_reason_never_changes_the_pick_or_the_seat(self):
        failures = [Conflict("busy"), OSError("gone"), subprocess.CalledProcessError(1, "gh"), KeyError("x"), ValueError("x"), RuntimeError("x")]
        rows = [dict(issue=n, parent=9, status="Todo") for n in (31, 32)]
        for failure in failures:
            self.setUp()
            def ready(root, issue, failure=failure):
                if issue == 31:
                    raise failure
                return True
            with self.subTest(failure=repr(failure)):
                result = self.select(rows, ready=ready)
                self.assertEqual((result["next"], result["issue"]), ("dispatch", 32))
                self.assertIn("could not be measured", dict(scope_intake.passed_over(dict(slug="r"))).get(31, ""))
        # a journal that refuses the loans still hands the pick out; the loan is made when it can be
        self.setUp()
        self.store.state["tasks"] = {"900": dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                                 ownerDecision=dict(waitsOnTasks=[31], ask=False))}
        real = self.store.append
        def refuse(tip, state):
            if "slotLent" in state:
                raise OSError("disk")
            return real(tip, state)
        with patch.object(self.store, "append", refuse):
            self.assertEqual(self.select(rows, ready=lambda root, issue: issue != 31)["issue"], 32)
        self.assertNotIn("slotLent", self.store.state)
        self.select(rows, ready=lambda root, issue: issue != 31)
        self.assertIn("31", self.store.state["slotLent"])
