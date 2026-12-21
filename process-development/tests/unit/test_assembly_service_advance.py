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
        self.sleep = Mock()

    def start(self, job, **state):
        job = dict(dict(job="train-build", state="reserved", candidates=[dict(pr=2, head=HEAD)]), **job)
        self.store.state.update(project="o/r", owner=dict(machine="host"), jobs={SLOT: job}, **state)
        return job

    def advance(self, **injected):
        service = self.service = AssemblyService(self.cfg, self.store, self.enabled, sleep=self.sleep)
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
                             ("other job", dict(job="train-promotion"))):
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

    def turn(self, job, **injected):
        """A pending job as the step methods see it, with every collaborator replaced unless the case injects it."""
        job = self.start(job)
        _, state = self.store.read()
        lock = Mock()
        lock.fileno.return_value = 11
        fns = dict(capture=Mock(), assemble=Mock(), build=Mock(), screen=Mock(), publish=Mock(), metadata=Mock(),
                   provenance=Mock(), isolate=Mock(), empty=Mock(), member_checks=lambda *_: {})
        fns.update(injected)
        binding = dict(slug="o/r", root=str(self.root), project=self.project)
        service = AssemblyService(self.cfg, self.store, self.enabled, sleep=self.sleep)
        self.addCleanup(service.close)
        self.storage.mkdir(mode=0o700, exist_ok=True)
        return service, service_module._Turn(binding=binding, storage=self.storage, slot=SLOT, job=job, state=state,
                                             lock=lock, fns=fns)

    def step(self, name, job, **injected):
        service, turn = self.turn(dict(job, next=name), **injected)
        return service._handler(name)(turn)

    def write_assembly(self, **record):
        return save_bytes(self.storage, json.dumps(dict(record=dict(dict(head=HEAD, base=BASE, included=[dict(pr=2)]),
                                                                   **record))).encode())

    def test_a_build_that_cannot_advance_is_assembled_again_closed_or_ended_and_never_skipped(self):
        import contextlib, io
        from kit.runtime.assembly_publish import Stale
        said = io.StringIO()
        # A step nobody runs is refused, not passed over in silence.
        self.start(dict(next="mystery"))
        with self.assertRaisesRegex(Refused, "train build step mystery has no handler"):
            self.advance()
        # The default branch moved after assembly: the train is assembled again.
        self.start(dict(next="publish-train", assembly="x", build="y"))
        with contextlib.redirect_stderr(said):
            self.assertTrue(self.advance(capture=Mock(side_effect=Stale("default branch advanced before train publication"))))
        self.assertEqual(self.job["next"], "assemble-train")
        # The build fails before any member: the slot ends saying so.
        self.start(dict(next="reconcile-existing-build-failure", build="y", unattributedBuild="u"))
        with contextlib.redirect_stderr(said):
            self.assertTrue(self.advance())
        self.assertEqual((self.job["state"], self.job["result"], self.job["receipt"]), ("complete", "build-fails-before-members", "u"))
        # A build that fails while a later build follows it is closed, and the later build is advanced in the same pass.
        self.start(dict(next="publish-train", assembly="x", build="y"))
        later = SLOT.replace("01:17", "02:17")
        self.store.state["jobs"][later] = dict(job="train-build", state="reserved", candidates=[dict(pr=3, head=HEAD)])
        answers = [Refused("train is under promotion or belongs to a different slot"), self.packet(prs=[])]
        with contextlib.redirect_stderr(said):
            self.assertTrue(self.advance(capture=Mock(side_effect=answers)))
        self.assertEqual((self.job["state"], self.job["result"]), ("complete", "superseded-build"))
        self.assertIn("belongs to a different slot", self.job["failure"])
        self.assertEqual(self.store.state["jobs"][later]["result"], "empty-train")
        for words in ("assembled again: default branch advanced", "fails before any of its pull requests", "closed, a later build follows it"):
            self.assertIn(words, said.getvalue())

    def test_the_handler_table_routes_each_build_step_to_one_method_and_leaves_unknown_steps(self):
        service = AssemblyService(self.cfg, self.store, self.enabled)
        self.addCleanup(service.close)
        expected = {"screen-train": "_step_select", "assemble-train": "_step_select", "verify-build": "_step_verify_build",
                    "reconcile-train-provenance-limit": "_step_reject", "correct-train-description": "_step_reject",
                    "review-train-provenance": "_step_provenance", "verify-reported-train": "_step_provenance",
                    "assess-train-provenance": "_step_provenance", "report-train-provenance": "_step_provenance",
                    "reconcile-promotion-provenance-limit": "_step_provenance",
                    "report-member-failures": "_step_report_members", "publish-train": "_step_publish",
                    "identify-build-failure": "_step_identify", "report-empty-assembly": "_step_report_empty",
                    "verify-train-metadata": "_step_verify_metadata",
                    "reconcile-existing-build-failure": "_step_base_fails"}
        self.assertEqual(set(expected), set(service_module.STEP_METHODS))
        for step, method in expected.items():
            with self.subTest(step):
                self.assertEqual(service._handler(step), getattr(service, method))
        self.assertIsNone(service._handler("mystery"))

    def test_selection_records_an_existing_train_an_empty_hour_or_the_next_report(self):
        prior = dict(draft=False, number=5)
        update = self.step("screen-train", {}, capture=Mock(return_value=self.packet(prior=prior)))
        self.assertEqual((update["state"], update["result"]), ("complete", "train-under-test"))
        self.assertEqual(json.loads(read_plan(self.storage, update["receipt"])), prior)
        update = self.step("screen-train", {}, capture=Mock(return_value=self.packet(prs=[])))
        self.assertEqual((update["state"], update["result"]), ("complete", "empty-train"))
        # a draft whose only member left the Ready inventory is closed with a reason and the slot ends
        close = Mock()
        update = self.step("screen-train", {}, capture=Mock(return_value=self.packet(prs=[], prior=dict(draft=True, number=671))),
                           close=close)
        self.assertEqual((update["state"], update["result"], update["closedTrain"]), ("complete", "empty-train", 671))
        self.assertEqual(close.call_args.args[1], 671)
        update = self.step("assemble-train", dict(buildDrops={"2": dict(head=HEAD)}),
                           capture=Mock(return_value=self.packet(prs=[])))
        self.assertEqual(update, dict(next="report-empty-assembly"))
        update = self.step("assemble-train", dict(reportedMemberDrops=[dict(pr=2)]),
                           capture=Mock(return_value=self.packet(prs=[])))
        self.assertEqual(update, dict(next="report-empty-assembly"))

    def test_the_screened_inventory_keeps_only_the_heads_the_saved_screening_allows(self):
        screened = save_bytes(self.storage, json.dumps(dict(joined=[dict(pr=2, head=HEAD)])).encode())
        pages = [dict(data=dict(prs=dict(nodes=[dict(number=2, headRefOid=HEAD), dict(number=3, headRefOid="c" * 40)])))]
        capture = Mock(return_value=self.packet(prs=[dict(pr=2, head=HEAD), dict(pr=3, head="c" * 40)], pages=pages))
        service, turn = self.turn(dict(screened=screened, candidates=[dict(pr=2), dict(pr=3), dict(pr=4), dict(pr=5)]),
                                  capture=capture)
        packet = service._screened_packet(turn, {"4": dict()}, {5})
        self.assertEqual([r["pr"] for r in capture.call_args.args[2]], [2, 3])
        self.assertEqual([r["pr"] for r in packet["prs"]], [2])
        self.assertEqual([n["number"] for n in packet["pages"][0]["data"]["prs"]["nodes"]], [2])
        unscreened = Mock(return_value=self.packet())
        service, turn = self.turn({}, capture=unscreened)
        self.assertEqual(service._screened_packet(turn, {}, set()), unscreened.return_value)

    def test_assembly_stores_the_bundle_and_routes_to_a_build_an_empty_report_or_member_failures(self):
        def made(included):
            return Mock(side_effect=lambda binding, packet, at, image, bundle: (
                bundle.write_bytes(b"bundle"), dict(record=dict(head=HEAD, base=BASE, included=included, dropped=[])))[1])
        assemble = made([dict(pr=2)])
        service, turn = self.turn(dict(reportedMemberDrops=[dict(pr=9, head="d" * 40)]), assemble=assemble)
        update = service._assemble(turn, self.packet(), {9})
        self.assertEqual(assemble.call_args.args[2:4], ("2026-12-09T01:17:00+00:00", "image"))
        self.assertEqual((update["next"], update["base"], update["head"]), ("verify-build", BASE, HEAD))
        self.assertTrue((self.storage / update["bundle"]).exists())
        saved = json.loads(read_plan(self.storage, update["assembly"]))
        self.assertEqual(saved["record"]["dropped"], [dict(pr=9, head="d" * 40)])
        service, turn = self.turn({}, assemble=made([]))
        self.assertEqual(service._assemble(turn, self.packet(), set())["next"], "report-empty-assembly")
        service, turn = self.turn({}, assemble=made([dict(pr=2)]), member_checks=lambda *_: {"2": dict(pr=2)})
        update = service._assemble(turn, self.packet(), set())
        self.assertEqual((update["next"], update["failedMembers"]), ("report-member-failures", {"2": dict(pr=2)}))

    def test_exemption_screening_precedes_assembly_and_yields_when_ownership_moves(self):
        self.project = dict(train=dict(exemptionCheck="tools/check"))
        screen = Mock(return_value=dict(joined=[dict(pr=2, head=HEAD)]))
        checkout = Mock()
        checkout.return_value.__enter__ = Mock(return_value="trusted")
        checkout.return_value.__exit__ = Mock(return_value=False)
        with patch.object(service_module, "review_checkout", checkout):
            update = self.step("screen-train", {}, capture=Mock(return_value=self.packet()), screen=screen)
            self.assertEqual(update["next"], "assemble-train")
            self.assertEqual(json.loads(read_plan(self.storage, update["screened"])), screen.return_value)
            self.assertEqual(screen.call_args.args, ("trusted", "train/x", [dict(pr=2, head=HEAD)], 11))
            screen.reset_mock()
            self.enabled.side_effect = [False]
            self.assertIs(self.step("screen-train", {}, capture=Mock(return_value=self.packet()), screen=screen),
                          service_module._STOP)
            screen.assert_not_called()

    def test_build_publication_and_provenance_steps_each_return_their_result(self):
        assembly = self.write_assembly()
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
                update = self.step(step, dict(assembly=assembly, **fields), **injected)
                for key, value in expected.items():
                    self.assertEqual(update[key], value)
        with self.assertRaisesRegex(Refused, "different source or image"):
            self.step("verify-build", dict(base=BASE, head=HEAD), build=Mock(return_value=dict(good, head="0" * 40)))

    def test_ownership_checks_stop_a_step_before_it_writes_any_receipt(self):
        publication = dict(pr=9, head=HEAD)
        empty, publish, metadata = Mock(), Mock(), Mock()
        for name, step, fields, injected in (
                ("empty", "report-empty-assembly", {}, dict(empty=empty)),
                ("publish", "publish-train", {}, dict(capture=Mock(return_value=self.packet()), publish=publish)),
                ("members", "report-member-failures", dict(assembly=self.write_assembly(), failedMembers={}), {})):
            for change in (dict(owner=dict(machine="other")), dict(epoch=1, jobs={SLOT: dict(state="complete")})):
                with self.subTest(name, change=tuple(change)):
                    service, turn = self.turn(dict(next=step, **fields), **injected)
                    self.store.state.update(change)
                    with patch("kit.runtime.promotion_rebuild.publish_drops") as drops:
                        self.assertIs(service._handler(step)(turn), service_module._STOP)
                        drops.assert_not_called()
        empty.assert_not_called()
        publish.assert_not_called()
        self.enabled.side_effect = [False]
        self.assertIs(self.step("verify-train-metadata", dict(publication=publication), metadata=metadata),
                      service_module._STOP)
        metadata.assert_not_called()
        self.store.state["epoch"] = 2
        self.enabled.side_effect = None
        service, turn = self.turn(dict(next="report-empty-assembly"))
        self.store.state["epoch"] = 1
        with self.assertRaisesRegex(Refused, "invalid owner epoch"):
            service._still_owned(turn)

    def test_a_conflicting_journal_is_retried_but_lost_ownership_discards_the_update(self):
        update = dict(state="complete", result="empty-train", receipt="e" * 64)
        service, turn = self.turn(dict(next="report-empty-assembly"))
        real = self.store.append
        attempts = []
        def flaky(base, state):
            attempts.append(base)
            if len(attempts) < 3:
                raise Conflict()
            return real(base, state)
        self.store.append = flaky
        self.assertTrue(service._commit(turn, update))
        self.assertEqual((len(attempts), self.job["result"]), (3, "empty-train"))
        self.store.append = Mock(side_effect=Conflict())
        service, turn = self.turn(dict(next="report-empty-assembly"))
        with self.assertRaisesRegex(Conflict, "needs reconciliation"):
            service._commit(turn, update)
        self.assertEqual(self.store.append.call_count, service_module.COMMIT_TRIES)
        self.store.append = real
        service, turn = self.turn(dict(next="report-empty-assembly"))
        self.enabled.side_effect = [False]
        self.assertIsNone(service._commit(turn, update))
        self.assertNotIn("result", self.job)

    def test_a_busy_journal_is_waited_for_with_growing_pauses_and_the_step_runs_once(self):
        update = dict(state="complete", result="empty-train", receipt="e" * 64)
        service, turn = self.turn(dict(next="report-empty-assembly"))
        real = self.store.append
        lost = []
        def busy(base, state):
            lost.append(base)
            if len(lost) <= 9:
                raise Conflict()
            return real(base, state)
        self.store.append = busy
        self.assertTrue(service._commit(turn, update))
        pauses = [call.args[0] for call in self.sleep.call_args_list]
        self.assertEqual(len(pauses), 9)
        self.assertGreater(sum(pauses), 30)
        self.assertGreater(pauses[3], pauses[0])
        self.assertEqual(self.job["result"], "empty-train")

    def verify_job(self, **fields):
        return self.start(dict(next="verify-build", base=BASE, head=HEAD, **fields))

    def build_result(self):
        return dict(project="o/r", base=BASE, head=HEAD, image="image", passed=True)

    def test_a_passed_build_check_whose_receipt_write_lost_is_written_next_pass_without_building_again(self):
        self.verify_job()
        build = Mock(return_value=self.build_result())
        real = self.store.append
        self.store.append = Mock(side_effect=Conflict())
        service = AssemblyService(self.cfg, self.store, self.enabled, sleep=self.sleep)
        self.addCleanup(service.close)
        binding = dict(slug="o/r", root=str(self.root), project=self.project)
        with patch.object(service_module, "project_binding", return_value=binding):
            with self.assertRaisesRegex(Conflict, "needs reconciliation"):
                service.advance(build=build, member_checks=lambda *_: {})
            self.store.append = real
            self.assertTrue(service.advance(build=build, member_checks=lambda *_: {}))
        self.assertEqual(build.call_count, 1)
        self.assertEqual(self.job["next"], "publish-train")
        self.assertEqual(service.kept, {})

    def test_a_kept_build_result_is_dropped_when_the_job_it_was_computed_for_changed(self):
        self.verify_job()
        build = Mock(return_value=self.build_result())
        real = self.store.append
        self.store.append = Mock(side_effect=Conflict())
        service = AssemblyService(self.cfg, self.store, self.enabled, sleep=self.sleep)
        self.addCleanup(service.close)
        binding = dict(slug="o/r", root=str(self.root), project=self.project)
        with patch.object(service_module, "project_binding", return_value=binding):
            with self.assertRaises(Conflict):
                service.advance(build=build, member_checks=lambda *_: {})
            self.store.append = real
            self.job["head"] = "c" * 40
            build.return_value = dict(self.build_result(), head="c" * 40)
            self.assertTrue(service.advance(build=build, member_checks=lambda *_: {}))
        self.assertEqual(build.call_count, 2)
        self.assertEqual(self.job["next"], "publish-train")


class PollTests(unittest.TestCase):
    def test_a_receipt_conflict_is_retried_within_seconds_and_is_not_counted_as_a_repeated_defect(self):
        service = AssemblyService({}, None, lambda: True)
        self.addCleanup(service.close)
        done = Future()
        done.set_exception(Conflict("train build receipt needs reconciliation"))
        service.future, service.next_at = done, 0
        with patch.object(service.pool, "submit"), patch("sys.stderr"):
            service.poll()
        self.assertLess(service.next_at, time.monotonic() + 10)
        self.assertFalse(hasattr(service, "repeated") and service.repeated.count)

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
            # A failure that lasts is counted and raised as a process defect, as a failing promotion is.
            import io, contextlib
            folder = tempfile.TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            service.cfg.update(witness=str(Path(folder.name) / "journal"))
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                for _ in range(10):
                    done = Future()
                    done.set_exception(Refused("stored build bundle changed"))
                    service.future, service.next_at = done, 0
                    service.poll()
            self.assertEqual(said.getvalue().count("Train build pending"), 1)
            self.assertIn("Process defect: train build has failed 1", said.getvalue())
            self.assertTrue((Path(folder.name) / "journal.defects" / "train-build.json").exists())
