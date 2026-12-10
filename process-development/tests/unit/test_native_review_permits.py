"""Review exceptions and the native reviewer reservations that consume them."""
import hashlib
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.native_review_permits import (consume, identity, issue_permit, replay_reservation, require_admission,
                                                 require_owned_project, require_request, reserve_worker, stage_position,
                                                 stopped_native)
from test_effects import MemoryStore


class ConflictingStore(MemoryStore):
    """Rejects the first appends the way a concurrent writer would."""
    def __init__(self, losses):
        super().__init__()
        self.losses = losses

    def append(self, base, state):
        if self.losses:
            self.losses -= 1
            raise Conflict()
        return super().append(base, state)


SUBJECT = dict(issue=9, operation="submit", version=1, candidate="a" * 64, head="b" * 40)


class IdentityTests(unittest.TestCase):
    def test_only_an_exact_issue_operation_version_digest_and_commit_has_an_identity(self):
        self.assertEqual(len(identity(SUBJECT)), 64)
        self.assertEqual(identity(dict(SUBJECT, head="c" * 64)), identity(dict(SUBJECT, head="c" * 64)))
        self.assertNotEqual(identity(SUBJECT), identity(dict(SUBJECT, version=2)))
        broken = ([], dict(SUBJECT, extra=1), dict(SUBJECT, issue=0), dict(SUBJECT, issue=True),
                  dict(SUBJECT, version=-1), dict(SUBJECT, operation="merge"),
                  dict(SUBJECT, candidate="A" * 64), dict(SUBJECT, head="b" * 41))
        for subject in broken:
            with self.subTest(subject=subject), self.assertRaisesRegex(Refused, "exact issue"):
                identity(subject)


class StoppedNativeTests(unittest.TestCase):
    def state(self, *rows, key="9/plan"):
        actions = {f"r{i}": dict(id=f"r{i}", ordinal=i, **row) for i, row in enumerate(rows)}
        return dict(actions=actions, stages={key: list(actions)}), key

    def test_a_stop_is_reported_only_for_a_final_native_rejection_that_cannot_be_retried(self):
        native = dict(stage="native-review", disposition="revision-required")
        central = dict(stage="plan-review", disposition="revision-required")
        cases = (
            ((), None),
            ((dict(native, disposition="approved"),), None),
            ((dict(native, disposition="pending"),), None),
            ((central,), None),
            ((native,), None),
            ((native, native), "r1"),
            ((central, native), "r1"),
            ((dict(native, exception=True),), "r0"),
            ((dict(native, disposition="exhausted"),), "r0"),
        )
        for rows, expected in cases:
            state, key = self.state(*rows)
            with self.subTest(rows=rows):
                self.assertEqual(stopped_native(state, key), expected)
        state, key = self.state(dict(native, exception=True))
        state["stages"] = {"native/" + key: ["r0"]}
        self.assertEqual(stopped_native(state, key), "r0")


class IssuePermitTests(unittest.TestCase):
    def request(self, **changes):
        base = dict(schema=1, operation="issue-review-permit", project="r", epoch=1, subject=SUBJECT,
                    source="owner", reason="because", expires=50)
        return dict(base, **changes)

    def store(self, store=None):
        store = store or MemoryStore()
        store.state.update(project="r", owner={"machine": "m"})
        return store

    def issue(self, store, **changes):
        return issue_permit(store, "m", "r", self.request(**changes), lambda: 10)

    def test_invalid_or_foreign_requests_issue_no_permit(self):
        store = self.store()
        bad = (dict(schema=2), dict(project="other"), dict(expires=10), dict(expires=True), dict(source=" "),
               dict(reason="x" * 4001), dict(source=3))
        for change in bad:
            with self.subTest(change=change), self.assertRaisesRegex(Refused, "invalid signed review exception"):
                self.issue(store, **change)
        with self.assertRaisesRegex(Refused, "invalid signed review exception"):
            issue_permit(store, "m", "r", {k: v for k, v in self.request().items() if k != "reason"}, lambda: 10)
        with self.assertRaisesRegex(Refused, "owning broker"):
            issue_permit(store, "", "r", self.request(), lambda: 10)
        store.state["owner"] = {"machine": "other"}
        with self.assertRaisesRegex(Refused, "owning broker"):
            self.issue(store)
        self.assertNotIn("nativeReviewPermits", store.state)

    def test_issuing_is_idempotent_and_survives_a_concurrent_writer_but_not_a_perpetual_one(self):
        store = self.store(ConflictingStore(2))
        issued = self.issue(store)
        self.assertEqual(issued, dict(id=identity(SUBJECT), status="issued"))
        store.state["nativeReviewPermits"][issued["id"]]["status"] = "spent"
        tip = store.tip
        self.assertEqual(self.issue(store)["status"], "spent")
        self.assertEqual(store.tip, tip)
        with self.assertRaisesRegex(Conflict, "needs journal reconciliation"):
            self.issue(self.store(ConflictingStore(8)))


class ConsumeNativeWorkerTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(project="r", owner={"machine": "m"})
        self.evidence = hashlib.sha256(b"evidence").hexdigest()
        self.worker = dict(harness="codex", model=None, evidence=self.evidence)

    def consume(self, phase="ordinary", subject=SUBJECT, store=None, **kwargs):
        return consume(store or self.store, "m", "r", subject, phase, lambda: 10, kwargs.pop("enabled", lambda: True),
                       kwargs.pop("turns", 0), **kwargs)

    def permit(self, phase):
        request = dict(schema=1, operation="issue-review-permit", project="r", epoch=1, subject=SUBJECT,
                       source="owner", reason="r", expires=50)
        issue_permit(self.store, "m", "r", request, lambda: 10)

    def test_a_native_worker_is_reserved_once_and_replays_return_the_same_reservation(self):
        first = self.consume(worker=self.worker, verify_assignment=lambda state: None)
        action = self.store.state["actions"][first["action"]]
        self.assertEqual((first["status"], action["status"], action["stage"], action["exception"]),
                         ("reserved", "reserved", "native-review", False))
        self.assertEqual(self.store.state["nativeReviewWorkers"]["9/plan"], first["action"])
        tip = self.store.tip
        self.assertEqual(self.consume(worker=self.worker), dict(id=first["id"], status="reserved", action=first["action"]))
        self.assertEqual(self.store.tip, tip)
        with self.assertRaisesRegex(Refused, "prior native reviewer needs reconciliation"):
            self.consume(worker=dict(self.worker, evidence="e" * 64))
        self.check_launch_exception_reports_the_active_worker()

    def check_launch_exception_reports_the_active_worker(self):
        self.store = MemoryStore()
        self.store.state.update(project="r", owner={"machine": "m"})
        self.permit("launch")
        launched = self.consume("launch", worker=self.worker)
        self.assertEqual(self.store.state["actions"][launched["action"]]["exception"], True)
        for phase, expected in (("inspect", "eligible"), ("hook", "checked")):
            self.assertEqual(self.consume(phase), dict(id=launched["id"], status=expected, action=launched["action"]))

    def test_unregistered_workers_and_unknown_boundaries_are_refused_before_any_journal_read(self):
        refusals = (
            ("registered actor", dict(phase="hook", worker=self.worker)),
            ("registered actor", dict(phase="inspect", worker=self.worker)),
            ("registered actor", dict(worker=dict(self.worker, harness="vim"))),
            ("registered actor", dict(worker=dict(self.worker, evidence="short"))),
            ("registered actor", dict(worker=dict(self.worker, extra=1))),
            ("registered actor", dict(worker=dict(harness="codex", evidence=self.evidence))),
            ("unknown review exception boundary", dict(phase="later")),
            ("unknown review exception boundary", dict(turns=-1)),
            ("unknown review exception boundary", dict(turns="1")),
        )
        for message, kwargs in refusals:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Refused, message):
                require_request(SUBJECT, kwargs.get("phase", "ordinary"), kwargs.get("turns", 0), kwargs.get("worker"))
        self.assertEqual(require_request(SUBJECT, "launch", 2, self.worker), identity(SUBJECT))

    def test_only_the_enabled_owning_project_with_unlanded_work_may_consume(self):
        state = dict(project="r", owner={"machine": "m"})
        require_owned_project(state, "m", "r", SUBJECT, lambda: True)
        for name, args in (("no state", (None, "m", "r")), ("disabled", (state, "m", "r")),
                           ("other project", (dict(state, project="x"), "m", "r")),
                           ("other machine", (state, "n", "r")), ("no owner", (dict(state, owner=None), "m", "r")),
                           ("landed", (dict(state, landedTasks={"9": {}}), "m", "r"))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "enabled owning project"):
                require_owned_project(*args, SUBJECT, (lambda: False) if name == "disabled" else (lambda: True))

    def test_a_conflicting_journal_stops_consumption_after_eight_attempts(self):
        with self.assertRaisesRegex(Conflict, "needs journal reconciliation"):
            self.consume(store=self.prepared(ConflictingStore(8)))
        self.assertEqual(self.consume(store=self.prepared(ConflictingStore(7)))["status"], "charged")

    def test_a_reservation_replays_for_its_exact_charge_and_blocks_a_different_reviewer_until_settled(self):
        state = self.store.state
        charge = identity(SUBJECT) + "/0"
        receipt = reserve_worker(state, SUBJECT, self.worker, None, "r", charge, 0, "plan", "9/plan", "ordinary", lambda: 10)
        action = state["actions"][receipt]
        self.assertEqual((action["status"], action["stage"], action["exception"], action["ordinal"], action["cause"]),
                         ("reserved", "native-review", False, 1, charge))
        self.assertEqual((state["nativeReviewWorkers"]["9/plan"], state["stages"]["native/9/plan"]), (receipt, [receipt]))
        self.assertTrue(reserve_worker(state, SUBJECT, self.worker, None, "r", charge, 0, "plan", "9/plan", "launch",
                                       lambda: 10) == receipt)
        self.assertTrue(state["actions"][receipt]["exception"])
        replay = lambda phase="ordinary", worker=self.worker, row=None, cause=charge: replay_reservation(
            state, identity(SUBJECT), phase, cause, worker, row or {}, "9/plan")
        self.assertEqual(replay(), dict(id=identity(SUBJECT), status="reserved", action=receipt))
        self.assertEqual(replay("inspect", None, dict(status="spent")),
                         dict(id=identity(SUBJECT), status="eligible", action=receipt))
        self.assertEqual(replay("hook", None, dict(status="spent")),
                         dict(id=identity(SUBJECT), status="checked", action=receipt))
        with self.assertRaisesRegex(Refused, "prior native reviewer needs reconciliation"):
            replay(worker=dict(self.worker, evidence="e" * 64))
        with self.assertRaisesRegex(Refused, "prior native reviewer needs reconciliation"):
            replay(cause="another/0")
        state["actions"][receipt]["status"] = "settled"
        self.assertIsNone(replay(worker=dict(self.worker, evidence="e" * 64)))
        self.assertIsNone(replay_reservation(state, "k", "ordinary", charge, self.worker, {}, "9/conformance"))

    def test_admission_needs_an_unstopped_uncharged_ordinary_review_or_an_unspent_current_exception(self):
        state = dict(epoch=1, actions={}, stages={}, tasks={})
        charge = identity(SUBJECT) + "/0"
        admit = lambda phase, row=None, st=state, clock=lambda: 10: require_admission(
            st, SUBJECT, phase, row if row is not None else {}, "plan", "9/plan", charge, clock)
        admit("ordinary")
        for name, change, text in (
                ("stopped task", dict(tasks={"9": dict(reviewStop=dict(stage="plan"))}), "review is stopped"),
                ("charged", dict(nativeReviewAttempts={charge: {}}), "already charged")):
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                admit("ordinary", st=dict(state, **change))
        admit("ordinary", st=dict(state, tasks={"9": dict(reviewStop=dict(stage="conformance"))}))
        row = dict(status="issued", subject=SUBJECT, expires=50, epoch=1)
        admit("hook", row)
        admit("launch", row)
        admit("launch", dict(row, status="checked"))
        for name, phase, change in (("checked at hook", "hook", dict(status="checked")),
                                    ("spent", "launch", dict(status="spent")),
                                    ("other subject", "launch", dict(subject=dict(SUBJECT, version=2))),
                                    ("expired", "launch", dict(expires=10))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "no unspent review exception"):
                admit(phase, dict(row, **change))
        with self.assertRaisesRegex(Refused, "no unspent review exception"):
            admit("launch")
        with self.assertRaisesRegex(Refused, "invalid owner epoch"):
            admit("launch", dict(row, epoch=2))

    def test_a_stage_position_counts_central_and_native_reviews_and_stops_at_the_limit(self):
        state = dict(stages={}, actions={}, tasks={}, migrationInventory={}, nativeReviewCharges={})
        position = lambda turns=0, st=state: stage_position(st, SUBJECT, "plan", "9/plan", turns)
        self.assertEqual(position(), (0, 0))
        self.assertEqual(position(3), (3, 0))
        state["stages"]["9/plan"] = ["a1"]
        state["actions"]["a1"] = dict(status="settled")
        state["nativeReviewCharges"]["9/plan"] = 2
        self.assertEqual(position(), (3, 1))
        state["tasks"]["9"] = dict(historyBaseline=dict(remaining=dict(plan=3)))
        state["nativeReviewCharges"]["9/plan"] = 1
        self.assertEqual(position(), (4, 3))
        state["migrationInventory"]["9"] = dict(minimumSpent=dict(plan=3))
        state["nativeReviewCharges"]["9/plan"] = 0
        self.assertEqual(position(), (4, 4))
        state["migrationInventory"]["9"] = dict(minimumSpent=dict(plan=4))
        with self.assertRaisesRegex(Refused, "stage limit reached"):
            position()
        state["tasks"] = {}
        state["migrationInventory"] = {}
        state["actions"]["a1"]["status"] = "reserved"
        with self.assertRaisesRegex(Refused, "prior delivery needs reconciliation"):
            position()
        state["actions"]["a1"]["status"] = "settled"
        with self.assertRaisesRegex(Refused, "stage limit reached"):
            position(5)

    def prepared(self, store):
        store.state.update(project="r", owner={"machine": "m"})
        return store
