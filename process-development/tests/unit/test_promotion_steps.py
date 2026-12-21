import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import promotion
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.plans import save_bytes
from kit.runtime.principal_review import PrincipalUnavailable
from kit.runtime.pull_review import ReviewEvidenceChanged
from kit.runtime.promotion import PromotionService
from test_effects import MemoryStore

SLOT = "example/repo/train-promotion/2026-12-03T06:30:00+00:00"
HEAD = "a" * 40
BASE = "b" * 40


class StepCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore()
        self.train = dict(pr=17, head=HEAD, base=BASE, merge=None)
        self.observation = dict(branch="train/x", train=self.train)
        self.saved = dict(job="train-promotion", slot=SLOT, state="reserved", next="x")
        self.store.state.update(project="example/repo", owner=dict(machine="local"), jobs={SLOT: self.saved})
        self.enabled = Mock(return_value=True)
        self.cfg = dict(machine="local", witness=str(Path(self.tmp.name) / "witness"), workerImage="sha256:" + "a" * 64,
                        targets={"principal-review": "target"})
        self.service = PromotionService(self.cfg, self.store, self.enabled)
        self.addCleanup(self.service.close)
        self.storage = self.service.evidence_storage()

    def run_for(self, **seams):
        names = dict(observe=Mock(return_value=self.observation), screen=Mock(), prepare=Mock())
        names.update(seams)
        return SimpleNamespace(seam=SimpleNamespace(**names), binding=dict(slug="example/repo"), slot=SLOT,
                               lock=Mock(fileno=Mock(return_value=9)), state=dict(epoch=1, jobs={SLOT: self.saved}), saved=self.saved, current={},
                               observation=self.observation, train=self.train, report=None, preparation=None)


class GateTests(StepCase):
    def test_the_slot_is_only_confirmed_while_enabled_unchanged_and_owned(self):
        run = self.run_for()
        self.assertIsNotNone(self.service.confirm_unchanged(run))
        self.enabled.return_value = False
        self.assertIsNone(self.service.confirm_unchanged(run))
        self.enabled.return_value = True
        self.assertIsNone(self.service.confirm_unchanged(self.run_for(observe=Mock(return_value=dict(branch="other")))))
        self.store.state["owner"] = dict(machine="elsewhere")
        self.assertIsNone(self.service.confirm_unchanged(run))
        self.store.state["owner"] = dict(machine="local")
        self.store.state["jobs"][SLOT] = dict(self.saved, state="changed")
        self.assertIsNone(self.service.confirm_unchanged(run))

    def test_preparation_is_needed_unless_the_record_matches_or_a_published_edit_is_recovering(self):
        run = self.run_for()
        self.assertTrue(self.service.needs_preparation(run))
        run.saved = dict(self.saved, promotion=self.observation)
        run.current = dict(next="verify-train-matrix")
        self.assertFalse(self.service.needs_preparation(run))
        for current, saved in ((dict(next="reload-rebuilt-record"), {}), (dict(next="a"), dict(next="repair-included-metadata")),
                               (dict(next="screen-promotion-inventory"), {})):
            with self.subTest(current):
                run.current, run.saved = current, dict(self.saved, promotion=self.observation, **saved)
                self.assertTrue(self.service.needs_preparation(run))
        run.current, run.saved = dict(next="screen-promotion-inventory", included=[]), dict(self.saved, promotion=self.observation)
        self.assertFalse(self.service.needs_preparation(run))
        with patch.object(promotion.promotion_finish, "matching_source", return_value=True):
            run.current = dict(next="publish-final-description")
            run.saved = dict(self.saved, promotion=dict(self.observation, extra=1))
            self.assertFalse(self.service.needs_preparation(run))

    def test_every_preparation_step_has_one_handler_and_unknown_steps_have_none(self):
        service = self.service
        self.assertEqual(service.step_for("verify-train-matrix"), service.verify_train_matrix)
        # A train that found no independent principal looks again on every pass.
        self.assertEqual(service.step_for("select-independent-principal"), service.assess_principal)
        self.assertEqual(service.step_for("await-baseline-bugs"), service.verify_baseline_bugs)
        self.assertEqual(service.step_for("verify-promotion-exemptions"), service.screen_inventory)
        self.assertEqual(service.step_for("refresh-train-assembly"), service.publish_train)
        self.assertEqual(service.step_for("publish-final-description"), service.publish_train)
        self.assertIsNone(service.step_for("reconcile-merged-train"))


class PublicationTests(StepCase):
    def test_rebuilding_or_finishing_publishes_under_a_fence_that_notices_a_lost_slot(self):
        rebuilt = (self.observation, dict(next="reload-rebuilt-record"))
        run = self.run_for()
        with patch.object(promotion.promotion_rebuild, "rebuild", return_value=rebuilt) as rebuild:
            self.assertTrue(self.service.publish_train(run, dict(next="refresh-train-assembly")))
        self.assertEqual((run.observation, run.preparation), rebuilt)
        fence = rebuild.call_args.args[9]
        fence()
        self.enabled.return_value = False
        with self.assertRaisesRegex(Refused, "lost its source or owner"):
            fence()
        self.enabled.return_value = True
        run = self.run_for()
        finished = (self.observation, dict(next="verify-promotion-exemptions"), "report")
        with patch.object(promotion.promotion_finish, "finish", return_value=finished) as finish:
            self.assertTrue(self.service.publish_train(run, dict(next="publish-final-description")))
        self.assertEqual((run.preparation, run.report), (finished[1], "report"))
        self.assertEqual(finish.call_args.args[:3], (run.binding, self.observation, SLOT))

    def test_the_merge_step_holds_the_slot_while_a_review_thread_is_open_or_unreadable_and_says_so_once(self):
        candidate = dict(next="merge-verified-train")
        finished = (self.observation, None, "report")
        for name, read, held in (("open", Mock(return_value=[dict(path="a.ts"), dict(path="b.ts")]), True),
                                 ("unreadable", Mock(side_effect=Refused("GitHub returned incomplete review threads")), True),
                                 ("none open", Mock(return_value=[]), False)):
            run = self.run_for()
            with self.subTest(name), patch.object(promotion.promotion_finish, "finish", return_value=finished) as finish, \
                    patch("kit.runtime.train_threads.open_threads", read), patch("sys.stderr") as err:
                self.assertTrue(self.service.publish_train(run, candidate))
                if held:
                    finish.assert_not_called()
                    self.assertIs(run.preparation, candidate)
                    self.assertIsNone(run.report)
                    self.assertTrue(self.service.publish_train(self.run_for(), candidate))
                    said = "".join(str(call.args[0]) for call in err.write.call_args_list if call.args)
                    self.assertEqual(said.count("is held at its slot"), 1)
                else:
                    finish.assert_called_once()
                    self.assertEqual(run.report, "report")
        with patch.object(promotion.promotion_finish, "finish", return_value=finished), \
                patch("kit.runtime.train_threads.open_threads") as read:
            self.assertTrue(self.service.publish_train(self.run_for(), dict(next="publish-final-description")))
            read.assert_not_called()

    def test_changed_review_evidence_restarts_preparation_unless_the_train_has_merged(self):
        changed = dict(branch="train/x", train=dict(self.train, head="c" * 40))
        run = self.run_for(observe=Mock(return_value=changed), prepare=Mock(return_value=dict(next="refresh-train-assembly")))
        with patch.object(promotion.promotion_finish, "finish", side_effect=ReviewEvidenceChanged("new")):
            self.assertTrue(self.service.publish_train(run, dict(next="publish-final-description")))
        self.assertEqual((run.observation, run.preparation), (changed, dict(next="refresh-train-assembly")))
        for observed in (dict(branch="x", train=None), dict(branch="x", train=dict(self.train, merge="m" * 40))):
            run = self.run_for(observe=Mock(return_value=observed))
            with patch.object(promotion.promotion_finish, "finish", side_effect=ReviewEvidenceChanged("new")):
                self.assertFalse(self.service.publish_train(run, dict(next="publish-final-description")))
            run.seam.prepare = Mock()


class ScreeningTests(StepCase):
    def test_screening_routes_by_stage_and_whether_the_inventory_matched(self):
        candidate = dict(next="screen-promotion-inventory", included=[1])
        for stage, matched, following in (("screen-promotion-inventory", True, "verify-train-matrix"),
                                          ("verify-promotion-exemptions", True, "verify-promotion-provenance"),
                                          ("verify-promotion-exemptions", False, "refresh-train-assembly")):
            run = self.run_for(screen=Mock(return_value=dict(evidence="e", matched=matched)))
            with self.subTest(str((stage, matched))):
                self.assertTrue(self.service.screen_inventory(run, dict(candidate, next=stage)))
                self.assertEqual((run.preparation["next"], run.preparation["screening"]), (following, "e"))
        self.enabled.return_value = False
        self.assertFalse(self.service.screen_inventory(self.run_for(), candidate))


class PrincipalTests(StepCase):
    def test_principal_evidence_is_assessed_then_reviewed_and_a_missing_principal_waits(self):
        candidate = dict(next="assess-principal-security", principal=[dict(pr=1)])
        packet = Mock(return_value=dict(packet=1))
        run = self.run_for(principal_source=packet)
        self.assertTrue(self.service.assess_principal(run, candidate))
        self.assertEqual(run.preparation["next"], "review-principal-evidence")
        self.assertEqual(packet.call_args.args[3], "target")
        run = self.run_for(principal_source=Mock(side_effect=PrincipalUnavailable("no reviewer")))
        self.service.assess_principal(run, candidate)
        self.assertEqual((run.preparation["next"], run.preparation["reason"]), ("select-independent-principal", "no reviewer"))
        run = self.run_for()
        self.assertTrue(self.service.review_principal(run, candidate))
        self.assertIsNone(run.preparation)

    def test_principal_review_settles_into_publication_or_waits_on_its_budget_or_its_action(self):
        candidate = dict(next="review-principal-evidence")
        for outcome, following in ((dict(status="settled", id="act"), "publish-principal-findings"),
                                   (BudgetExhausted("limit"), "reconcile-principal-review-limit"),
                                   (dict(status="open", id="act"), None), (None, None)):
            self.service.principal = Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=outcome)
            run = self.run_for()
            with self.subTest(str((following, outcome))):
                self.assertTrue(self.service.review_principal(run, candidate))
                self.assertEqual((run.preparation or {}).get("next"), following)

    def test_findings_are_published_once_the_slot_is_confirmed_and_the_train_is_unchanged(self):
        candidate = dict(next="publish-principal-findings", principalAction="act")
        self.store.state["actions"] = {"act": dict(id="act")}
        for result, following in ((dict(drops=["x"]), "drop-principal-findings"),
                                  (dict(drops=[], aggregate=dict(passed=False)), "resolve-train-security-findings"),
                                  (dict(drops=[], aggregate=dict(passed=True)), "verify-promotion-exemptions")):
            run = self.run_for(principal_write=Mock(return_value=result))
            with self.subTest(following):
                self.assertTrue(self.service.publish_principal_findings(run, candidate))
                self.assertEqual((run.preparation["next"], run.preparation["principalReport"]), (following, result))
        moved = dict(branch="train/x", train=dict(self.train, head="c" * 40))
        run = self.run_for(principal_write=Mock(return_value=dict(drops=[])))
        run.seam.observe = Mock(side_effect=[self.observation, moved])
        with self.assertRaisesRegex(Refused, "changed during principal findings"):
            self.service.publish_principal_findings(run, candidate)
        self.enabled.return_value = False
        self.assertFalse(self.service.publish_principal_findings(self.run_for(), candidate))


class BaselineTests(StepCase):
    def stored(self, payload):
        return save_bytes(self.storage, json.dumps(payload).encode())

    def test_a_baseline_is_compared_once_from_the_matching_source_and_routes_by_its_verdict(self):
        matrix = dict(input="in")
        candidate = dict(next="compare-matrix-baseline", matrix=matrix, source="src", principal=[])
        cache = Path(self.tmp.name) / "src"
        for verdict, principal, following in (("blocked", [], "resolve-matrix-failures"),
                                              ("verify-bugs", [], "verify-baseline-bugs"),
                                              ("passed", [], "verify-promotion-exemptions"),
                                              ("passed", [1], "assess-principal-security")):
            compare = Mock(return_value=dict(verdict=verdict))
            run = self.run_for(source=Mock(return_value=cache), compare=compare)
            with self.subTest(str((verdict, principal))):
                self.assertTrue(self.service.compare_matrix_baseline(run, dict(candidate, principal=principal)))
                self.assertEqual(run.preparation["next"], following)
                self.assertEqual(run.preparation["baseline"]["verdict"], verdict)
        run = self.run_for(source=Mock(return_value=cache), compare=Mock(side_effect=AssertionError("already measured")))
        run.saved = dict(self.saved, baselines={"in": dict(verdict="passed", evidence="e")})
        self.service.compare_matrix_baseline(run, candidate)
        self.assertEqual(run.preparation["baseline"]["evidence"], "e")
        run = self.run_for(source=Mock(return_value=Path("elsewhere")))
        with self.assertRaisesRegex(Refused, "baseline source differs"):
            self.service.compare_matrix_baseline(run, candidate)

    def test_matrix_failures_are_isolated_from_the_recorded_source(self):
        isolate = Mock(return_value=dict(next="done"))
        run = self.run_for(source=Mock(return_value=Path("p")), measure="measure")
        with patch.object(promotion, "isolate_matrix_failure", isolate):
            self.assertTrue(self.service.resolve_matrix_failures(run, dict(next="resolve-matrix-failures")))
        self.assertEqual(run.preparation, dict(next="done"))
        self.assertEqual(isolate.call_args.args[-1], "measure")

    def test_baseline_bugs_route_to_filing_waiting_or_the_next_gate_by_what_was_verified(self):
        for comparison, verified, filing, principal, following in (
                ({}, True, None, [], "verify-promotion-exemptions"), ({}, True, None, [1], "assess-principal-security"),
                (dict(trainFailures=[1]), True, None, [], "resolve-matrix-failures"),
                ({}, False, None, [], "file-baseline-bugs"), ({}, False, "receipt", [], "await-baseline-bugs")):
            candidate = dict(next="verify-baseline-bugs", baseline=dict(evidence=self.stored(comparison)), principal=principal)
            if filing:
                candidate["filing"] = filing
            run = self.run_for(bugs=Mock(return_value=dict(verified=verified)))
            with self.subTest(following):
                self.assertTrue(self.service.verify_baseline_bugs(run, candidate))
                self.assertEqual(run.preparation["next"], following)

    def test_filing_is_only_attempted_while_the_slot_is_confirmed(self):
        candidate = dict(next="file-baseline-bugs", baseline=dict(evidence=self.stored({"c": 1})),
                         bugs=self.stored({"verified": False}), matrix=dict(input="in"))
        file = Mock(return_value="receipt")
        run = self.run_for(file_bugs=file)
        self.assertTrue(self.service.file_baseline_bugs(run, candidate))
        self.assertEqual((run.preparation["filing"], run.preparation["next"]), ("receipt", "await-baseline-bugs"))
        self.assertEqual(file.call_args.args[5].name, "in")
        self.enabled.return_value = False
        self.assertFalse(self.service.file_baseline_bugs(self.run_for(file_bugs=file), candidate))
        file.assert_called_once()


class AdvanceSlotTests(StepCase):
    def test_a_step_nobody_runs_is_refused_and_a_train_with_no_step_left_is_rejected(self):
        import io
        from contextlib import redirect_stderr
        with self.assertRaisesRegex(Refused, "promotion step invented-step has no handler"):
            self.service.prepare_train(self.run_for(prepare=Mock(return_value=dict(next="invented-step"))))
        for step, why in PromotionService.UNRESOLVED.items():
            candidate = dict(next=step, unsettled=[dict(id="r1")])
            said = io.StringIO()
            # a step that can fail for a passing reason is run again twice first; a spent review budget is not
            for attempt in range(PromotionService.RETRIES if step in PromotionService.AGAIN else 0):
                run = self.run_for(prepare=Mock(return_value=candidate))
                with redirect_stderr(said):
                    self.assertTrue(self.service.reject_unresolved(run, candidate))
                self.assertEqual(run.preparation["next"], PromotionService.AGAIN[step])
                self.assertNotIn("unsettled", run.preparation)
                self.assertIn("is run again (%d of 2)" % (attempt + 1), said.getvalue())
                candidate = dict(run.preparation, next=step, unsettled=[dict(id="r1")])
            run = self.run_for(prepare=Mock(return_value=candidate))
            with redirect_stderr(said):
                self.assertTrue(self.service.prepare_train(run))
            self.assertEqual(run.preparation["next"], "reject-train")
            receipt = json.loads((self.storage / run.preparation["rejection"]).read_bytes())
            self.assertEqual((receipt["step"], receipt["reason"], receipt["pr"]), (step, why, 17))
            self.assertIn("train PR #17 rejected at " + step, said.getvalue())

    def test_what_the_rebuild_left_out_stays_recorded_when_the_rebuilt_record_is_prepared_again(self):
        left = [dict(pr=621, head="6" * 40, issue=432, reason="hosted-validator-cannot-verify")]
        run = self.run_for(prepare=Mock(return_value=dict(next="reload-rebuilt-record")))
        self.saved["preparation"] = dict(next="reload-rebuilt-record", excluded=left)
        self.assertTrue(self.service.prepare_train(run))
        self.assertEqual(run.preparation, dict(next="reload-rebuilt-record", excluded=left))

    def test_a_slot_that_cannot_advance_does_not_keep_a_later_slot_from_its_train(self):
        later = SLOT.replace("06:30", "18:30")
        self.store.state["jobs"][later] = dict(self.saved, slot=later)
        self.store.state["epoch"] = 1
        seen = []
        self.service.cfg["worktree"] = "checkout"
        def advance_slot(run):
            seen.append(run.slot)
            if run.slot == SLOT:
                raise Refused("merged train reconciliation incomplete (exit 3)")
            return True
        with patch.object(self.service, "advance_slot", advance_slot), patch.object(self.service, "sweep_drafts"), \
                patch.object(promotion, "project_binding", return_value=dict(slug="example/repo")):
            with self.assertRaisesRegex(Refused, "reconciliation incomplete"):
                self.service.advance()
        self.assertEqual(seen, [SLOT, later])

    def test_a_slot_whose_train_changes_while_preparing_is_refused_and_a_disabled_service_stops(self):
        prepared = dict(next="reload-rebuilt-record")
        run = self.run_for(observe=Mock(side_effect=[self.observation, dict(branch="train/x", train=dict(self.train, head="c" * 40))]),
                           prepare=Mock(return_value=prepared))
        with self.assertRaisesRegex(Refused, "changed while preparing"):
            self.service.advance_slot(run)
        self.enabled.return_value = False
        run = self.run_for(prepare=Mock(return_value=prepared))
        self.assertFalse(self.service.advance_slot(run))


if __name__ == "__main__":
    unittest.main()


class PollTests(unittest.TestCase):
    def test_a_refused_train_step_is_logged_with_the_process_s_own_reason(self):
        import io
        from contextlib import redirect_stderr
        service = PromotionService(dict(machine="m"), MemoryStore(), lambda: True)
        self.addCleanup(service.close)
        for error, shown in ((Refused("project issue cap reached"), "Refused project issue cap reached"),
                             (OSError("private detail"), r"OSError at promotion\.py:\d+ in poll\n")):
            service.future = Mock(done=lambda: True, result=Mock(side_effect=error))
            service.next_at = 0
            out = io.StringIO()
            with redirect_stderr(out), patch("kit.runtime.build_checks.run_train_step"):
                service.poll()
            self.assertRegex(out.getvalue(), "Train reconciliation pending " + shown)
            self.assertNotIn("private", out.getvalue())
