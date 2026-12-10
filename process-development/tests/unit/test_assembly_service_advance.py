"""AssemblyService.advance and poll: each durable hourly-build step records exactly one receipt update."""
from concurrent.futures import Future
import fcntl
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime import assembly_service as service_module
from kit.runtime.assembly_service import AssemblyService
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import read_plan, save_bytes
from test_effects import MemoryStore

SLOT = "o/r/train-build/2026-12-09T01:17:00+00:00"
BASE, HEAD = "b" * 40, "a" * 40


class AdvanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg = dict(machine="host", worktree=str(self.root), witness=str(self.root / "journal"), workerImage="image")
        self.storage = self.root / "journal.build-evidence"
        self.store = MemoryStore()
        self.enabled = Mock(return_value=True)
        self.project = dict(train={})

    def start(self, job, **state):
        job = dict(dict(job="train-build", state="reserved", candidates=[dict(pr=2, head=HEAD)]), **job)
        self.store.state.update(project="o/r", owner=dict(machine="host"), jobs={SLOT: job}, **state)
        return job

    def advance(self, **injected):
        service = AssemblyService(self.cfg, self.store, self.enabled)
        self.addCleanup(service.close)
        injected.setdefault("member_checks", lambda *_: {})
        binding = dict(slug="o/r", root=str(self.root), project=self.project)
        with patch.object(service_module, "project_binding", return_value=binding):
            return service.advance(**injected)

    @property
    def job(self):
        return self.store.state["jobs"][SLOT]

    def packet(self, **fields):
        return dict(dict(branch="train/x", prior=None, prs=[dict(pr=2, head=HEAD)], pages=[]), **fields)

    def test_only_the_owning_enabled_director_with_a_pending_build_and_free_lock_advances(self):
        self.start({})
        self.enabled.return_value = False
        capture = Mock()
        self.assertIsNone(self.advance(capture=capture))
        self.assertFalse(self.storage.exists())
        self.enabled.return_value = True
        self.store.state["owner"] = dict(machine="other")
        self.assertIsNone(self.advance(capture=capture))
        self.store.state["owner"] = dict(machine="host")
        for name, change in (("complete", dict(state="complete")), ("no candidates", dict(candidates=[])),
                             ("other job", dict(job="train-promotion")), ("unknown step", dict(next="mystery"))):
            with self.subTest(name):
                self.start(change)
                self.assertIsNone(self.advance(capture=capture))
        capture.assert_not_called()
        self.start({})
        with (self.storage / "lock").open("a+b") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            self.assertIsNone(self.advance(capture=capture))
        capture.assert_not_called()
        self.store.state["project"] = "x/y"
        with self.assertRaisesRegex(Refused, "belongs to another project"):
            self.advance(capture=capture)

    def test_selection_records_an_existing_train_an_empty_hour_or_the_screened_inventory(self):
        self.start({})
        prior = dict(draft=False, number=5)
        self.assertTrue(self.advance(capture=Mock(return_value=self.packet(prior=prior))))
        self.assertEqual((self.job["state"], self.job["result"]), ("complete", "train-under-test"))
        self.assertEqual(json.loads(read_plan(self.storage, self.job["receipt"])), prior)
        self.start({})
        self.advance(capture=Mock(return_value=self.packet(prs=[])))
        self.assertEqual((self.job["state"], self.job["result"]), ("complete", "empty-train"))
        self.start(dict(buildDrops={"2": dict(head=HEAD)}))
        self.advance(capture=Mock(return_value=self.packet(prs=[])))
        self.assertEqual((self.job["state"], self.job["next"]), ("reserved", "report-empty-assembly"))
        screened = save_bytes(self.storage, json.dumps(dict(joined=[dict(pr=2, head=HEAD)])).encode())
        pages = [dict(data=dict(prs=dict(nodes=[dict(number=2, headRefOid=HEAD), dict(number=3, headRefOid="c" * 40)])))]
        capture = Mock(return_value=self.packet(prs=[dict(pr=2, head=HEAD), dict(pr=3, head="c" * 40)], pages=pages))
        assemble = Mock(side_effect=lambda binding, packet, at, image, bundle: (
            bundle.write_bytes(b"b"), dict(record=dict(head=HEAD, base=BASE, included=[dict(pr=2)], dropped=[])))[1])
        self.start(dict(screened=screened, reportedMemberDrops=[dict(pr=9, head="d" * 40)]))
        self.advance(capture=capture, assemble=assemble)
        self.assertEqual([r["pr"] for r in assemble.call_args.args[1]["prs"]], [2])
        self.assertEqual(assemble.call_args.args[2], "2026-12-09T01:17:00+00:00")
        self.assertEqual((self.job["next"], self.job["base"], self.job["head"]), ("verify-build", BASE, HEAD))
        saved = json.loads(read_plan(self.storage, self.job["assembly"]))
        self.assertEqual(saved["record"]["dropped"], [dict(pr=9, head="d" * 40)])
        self.assertEqual(len(assemble.call_args.args[1]["pages"][0]["data"]["prs"]["nodes"]), 1)
        # a PR with failing hosted member checks is reported before another build
        self.start({})
        self.advance(capture=Mock(return_value=self.packet()), assemble=assemble,
                     member_checks=lambda *_: {"2": dict(pr=2)})
        self.assertEqual((self.job["next"], self.job["failedMembers"]), ("report-member-failures", {"2": dict(pr=2)}))
        self.start(dict(job="train-build"))
        assemble.side_effect = lambda binding, packet, at, image, bundle: (
            bundle.write_bytes(b"c"), dict(record=dict(head=HEAD, base=BASE, included=[], dropped=[])))[1]
        self.advance(capture=Mock(return_value=self.packet()), assemble=assemble)
        self.assertEqual(self.job["next"], "report-empty-assembly")

    def test_exemption_screening_precedes_assembly_and_yields_when_ownership_moves(self):
        self.project = dict(train=dict(exemptionCheck="tools/check"))
        self.start({})
        screen = Mock(return_value=dict(joined=[dict(pr=2, head=HEAD)]))
        checkout = Mock()
        checkout.return_value.__enter__ = Mock(return_value="trusted")
        checkout.return_value.__exit__ = Mock(return_value=False)
        with patch.object(service_module, "review_checkout", checkout):
            self.advance(capture=Mock(return_value=self.packet()), screen=screen)
            self.assertEqual(self.job["next"], "assemble-train")
            self.assertEqual(json.loads(read_plan(self.storage, self.job["screened"])), screen.return_value)
            self.assertEqual(screen.call_args.args[:3], ("trusted", "train/x", [dict(pr=2, head=HEAD)]))
            self.start({})
            screen.reset_mock()
            self.enabled.side_effect = [True, False]
            self.assertIsNone(self.advance(capture=Mock(return_value=self.packet()), screen=screen))
            screen.assert_not_called()

    def test_build_publication_and_provenance_steps_each_record_their_result(self):
        record = dict(head=HEAD, base=BASE, included=[dict(pr=2)])
        assembly = save_bytes(self.storage, json.dumps(dict(record=record)).encode())
        good = dict(project="o/r", base=BASE, head=HEAD, image="image", passed=True)
        publication = dict(pr=9, head=HEAD)
        cases = (
            ("verify-build", dict(base=BASE, head=HEAD), dict(build=Mock(return_value=dict(good, passed=False))),
             dict(next="identify-build-failure")),
            ("verify-build", dict(base=BASE, head=HEAD), dict(build=Mock(return_value=good)), dict(next="publish-train")),
            ("publish-train", dict(), dict(capture=Mock(return_value=self.packet()), publish=Mock(return_value=publication)),
             dict(next="verify-train-metadata", publication=publication)),
            ("identify-build-failure", dict(), dict(isolate=Mock(return_value=dict(next="assemble-train"))),
             dict(next="assemble-train")),
            ("report-empty-assembly", dict(), dict(empty=Mock(return_value="e" * 64)),
             dict(state="complete", result="empty-train", receipt="e" * 64)),
            ("verify-train-metadata", dict(publication=publication), dict(metadata=Mock(return_value="m")),
             dict(next="review-train-provenance", metadata="m")),
            ("reconcile-train-provenance-limit", dict(provenance="p" * 64), {},
             dict(state="complete", next="reject-train", result="rejected-train", receipt="p" * 64)),
            ("correct-train-description", dict(provenance="p" * 64, assessment="a" * 64), {},
             dict(result="rejected-train", receipt="a" * 64)),
            ("review-train-provenance", dict(publication=publication, metadata="m"),
             dict(provenance=Mock(return_value=dict(report=dict(exit=0, manual=[])))),
             dict(state="complete", next="verified-draft", result="verified-draft")),
            ("assess-train-provenance", dict(publication=publication, metadata="m"),
             dict(provenance=Mock(return_value=dict(report=dict(exit=2, manual=[])))),
             dict(next="reject-train", result="rejected-train")),
        )
        for step, fields, injected, expected in cases:
            with self.subTest(step=step, expected=expected):
                self.start(dict(next=step, assembly=assembly, **fields))
                self.assertTrue(self.advance(**injected))
                for key, value in expected.items():
                    self.assertEqual(self.job[key], value)
        self.start(dict(next="verify-build", base=BASE, head=HEAD))
        with self.assertRaisesRegex(Refused, "different source or image"):
            self.advance(build=Mock(return_value=dict(good, head="0" * 40)))
        self.enabled.side_effect = [True, True, False]
        self.start(dict(next="verify-train-metadata", publication=publication))
        self.assertIsNone(self.advance(metadata=Mock()))

    def test_a_conflicting_journal_is_retried_but_lost_ownership_discards_the_update(self):
        self.start(dict(next="report-empty-assembly"))
        real = self.store.append
        attempts = []
        def flaky(base, state):
            attempts.append(base)
            if len(attempts) < 3:
                raise Conflict()
            return real(base, state)
        self.store.append = flaky
        self.assertTrue(self.advance(empty=Mock(return_value="e" * 64)))
        self.assertEqual((len(attempts), self.job["result"]), (3, "empty-train"))
        self.store.append = Mock(side_effect=Conflict())
        self.start(dict(next="report-empty-assembly"))
        with self.assertRaisesRegex(Conflict, "needs reconciliation"):
            self.advance(empty=Mock(return_value="e" * 64))
        self.assertEqual(self.store.append.call_count, 8)
        self.store.append = real
        self.start(dict(next="report-empty-assembly"))
        self.enabled.side_effect = [True, True, False]
        self.assertIsNone(self.advance(empty=Mock(return_value="e" * 64)))
        self.assertNotIn("result", self.job)


class PollTests(unittest.TestCase):
    def test_a_finished_step_schedules_the_next_while_failure_or_idleness_backs_off_a_minute(self):
        service = AssemblyService({}, None, lambda: True)
        self.addCleanup(service.close)
        with patch.object(service.pool, "submit") as submit:
            service.next_at = time.monotonic() + 100
            service.poll()
            submit.assert_not_called()
            service.next_at = 0
            running = Future()
            service.future = running
            service.poll()
            submit.assert_not_called()
            running.set_result(True)
            service.poll()
            self.assertEqual(submit.call_count, 1)
            self.assertIsNot(service.future, running)
            for outcome in (False, RuntimeError("x")):
                done = Future()
                done.set_result(outcome) if outcome is False else done.set_exception(outcome)
                service.future, service.next_at = done, 0
                with patch("sys.stderr"):
                    service.poll()
                self.assertIsNone(service.future)
                self.assertGreater(service.next_at, time.monotonic() + 30)
            self.assertEqual(submit.call_count, 1)
