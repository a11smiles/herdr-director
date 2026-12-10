"""Review exceptions and the native reviewer reservations that consume them."""
import hashlib
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.native_review_permits import consume, identity, issue_permit, stopped_native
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

    def test_unregistered_workers_unknown_boundaries_and_landed_work_are_refused(self):
        refusals = (
            ("registered actor", dict(phase="hook", worker=self.worker)),
            ("registered actor", dict(worker=dict(self.worker, harness="vim"))),
            ("registered actor", dict(worker=dict(self.worker, evidence="short"))),
            ("registered actor", dict(worker=dict(self.worker, extra=1))),
            ("unknown review exception boundary", dict(phase="later")),
            ("unknown review exception boundary", dict(turns=-1)),
            ("enabled owning project", dict(enabled=lambda: False)),
        )
        for message, kwargs in refusals:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Refused, message):
                self.consume(**kwargs)
        self.store.state["landedTasks"] = {"9": {}}
        with self.assertRaisesRegex(Refused, "enabled owning project"):
            self.consume()
        with self.assertRaisesRegex(Conflict, "needs journal reconciliation"):
            self.consume(store=self.prepared(ConflictingStore(8)))

    def prepared(self, store):
        store.state.update(project="r", owner={"machine": "m"})
        return store
