import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import debt_filing
from kit.runtime.debt_filing import (DebtService, advance_filing, check_proposal, confirm_reservation, criterion_of, debt_children, file_native, filing_child,
                                     match_requirement, reserve_requirement, requirement_children, sibling_criteria)
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


def body(text, extra=""):
    return f"### Acceptance criteria\n- [ ] 1. {text}\n{extra}"


def child(number, text, *, kind="Requirement", labels=("debt",), prefix="", user=5):
    return dict(number=number, body=prefix + body(text), type=dict(name=kind), labels=[dict(name=n) for n in labels],
                user=dict(id=user))


class ReserveRequirementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="m", witness=self.tmp.name + "/head")
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r")
        self.binding = dict(slug="o/r")
        self.requirement = dict(title="Debt", body=body("The debt is visible."))
        self.spec = dict(feature=2, milestone="Later", labels=["debt"], requirement=self.requirement, tasks=[1, 2])
        self.proposal = dict(feature=2, title="Debt", body=self.requirement["body"], labels=["debt"], milestone="Later",
                             tasks=2, iteration=None)
        self.prepare = Mock(return_value=(5, dict(fields=1)))
        self.send = Mock()

    def reserve(self, observed=(), identity="f1", proposal=None, **kw):
        return reserve_requirement(self.cfg, self.store, self.binding, identity, proposal or self.proposal,
                                   lambda: True, self.spec, Mock(return_value=list(observed)), self.prepare, self.send, **kw)

    def test_creation_is_reserved_before_it_is_sent_and_only_recognised_by_its_token_and_author(self):
        with self.assertRaisesRegex(Refused, "awaits hosted readback"):
            self.reserve()
        ledger = self.store.state["debtRequirements"]
        (entry,) = ledger.values()
        self.assertEqual((entry["finding"], entry["author"]), ("f1", 5))
        sent = self.send.call_args
        self.assertTrue(sent.args[3].startswith("<!-- process-debt:" + entry["token"] + " -->\n\n"))
        self.assertEqual(sent.kwargs, dict(kind="Requirement"))
        self.prepare.assert_called_once_with(self.binding, 2, self.proposal, kind="Requirement", parent_kind="Feature")
        marker = "<!-- process-debt:" + entry["token"] + " -->\n\n"
        stranger = child(8, "The debt is visible.", prefix=marker, user=99)
        with self.assertRaisesRegex(Refused, "awaits hosted readback"):
            self.reserve([stranger])
        created = child(9, "The debt is visible.", prefix=marker)
        recorded = self.reserve([created])
        self.assertEqual((recorded["number"], recorded["reuse"]), (9, False))
        self.assertEqual(self.reserve([created])["number"], 9)
        self.assertTrue(self.reserve([created], identity="another finding")["reuse"])
        with self.assertRaisesRegex(Refused, "original debt Requirement"):
            self.reserve([child(9, "A different outcome.")])
        self.assertEqual(self.send.call_count, 1)

    def test_a_specification_that_differs_from_the_handoff_or_has_no_criterion_is_refused(self):
        self.assertEqual(check_proposal(self.spec, self.proposal, criterion_of), "The debt is visible.")
        for change, message in ((dict(feature=3), "differs from the architect"), (dict(title="x"), "differs"),
                                (dict(body="x"), "differs"), (dict(labels=["a"]), "differs"),
                                (dict(milestone="Now"), "differs"), (dict(tasks="2"), "differs"),
                                (dict(tasks=3), "differs"), (dict(iteration=4), "differs")):
            with self.subTest(change), self.assertRaisesRegex(Refused, message):
                check_proposal(self.spec, dict(self.proposal, **change), criterion_of)
        self.spec["requirement"] = dict(self.requirement, body="no criterion here")
        with self.assertRaisesRegex(Refused, "one written criterion"):
            check_proposal(self.spec, dict(self.proposal, body="no criterion here"), criterion_of)

    def test_an_existing_matching_requirement_is_adopted_and_ambiguity_is_refused(self):
        existing = child(4, "The debt is visible.")
        crit = "The debt is visible."
        action, record = match_requirement(None, [existing], crit, criterion_of, "f1", "<!-- process-debt:")
        self.assertEqual((action, record["number"], record["adopted"]), ("adopt", 4, True))
        self.assertEqual(match_requirement(None, [], crit, criterion_of, "f1", "p"), ("create", None))
        with self.assertRaisesRegex(Refused, "multiple existing"):
            match_requirement(None, [existing, child(5, "The debt is visible.")], crit, criterion_of, "f1", "p")
        # a reserved creation waits for its marker to show, and once overdue is matched as if never reserved
        pending = dict(finding="f1", author=5, token="t" * 48, sentAt=1000)
        with self.assertRaisesRegex(Refused, "awaits hosted readback"):
            match_requirement(pending, [], crit, criterion_of, "f1", "p", now=1299)
        self.assertEqual(match_requirement(pending, [], crit, criterion_of, "f1", "p", now=1300), ("create", None))
        self.assertEqual(match_requirement(pending, [existing], crit, criterion_of, "f1", "p", now=1300)[0], "adopt")

    def test_a_recorded_requirement_is_reused_until_it_or_its_criterion_changes(self):
        crit = "The debt is visible."
        entry = dict(finding="f1", number=4)
        action, record = match_requirement(entry, [child(4, crit)], crit, criterion_of, "f1", "p")
        self.assertEqual((action, record["reuse"]), ("reuse", False))
        self.assertTrue(match_requirement(entry, [child(4, crit)], crit, criterion_of, "other", "p")[1]["reuse"])
        for observed in ([], [child(4, "A different outcome.")]):
            with self.assertRaisesRegex(Refused, "original debt Requirement"):
                match_requirement(entry, observed, crit, criterion_of, "f1", "p")

    def test_planned_requirements_use_their_own_ledger_and_require_the_debt_classification_to_match(self):
        unlabeled = child(6, "The debt is visible.", labels=())
        with self.assertRaisesRegex(Refused, "lacks the debt classification"):
            self.reserve([unlabeled], planning=True)
        guard = Mock()
        record = self.reserve([child(7, "The debt is visible.")], planning=True, guard=guard)
        self.assertEqual(record["number"], 7)
        self.assertEqual(list(self.store.state["plannedRequirements"].values())[0]["number"], 7)
        self.assertNotIn("debtRequirements", self.store.state)
        guard.assert_called()

    def test_a_journal_that_keeps_changing_never_sends(self):
        class Busy(MemoryStore):
            def append(self, base, state):
                raise Conflict()
        busy = Busy()
        busy.state.update(owner=dict(machine="m"), project="o/r")
        self.store = busy
        with self.assertRaisesRegex(Conflict, "reconciliation"):
            self.reserve()
        self.send.assert_not_called()

    def test_a_journal_that_moves_during_every_hosted_read_still_records_the_created_requirement(self):
        # The broker writes its journal while the writer reads the tracker: every read of the Feature's children and of
        # the creation inputs finds the journal moved when it returns. The create is sent once, and the Requirement it
        # made is read back by its token and recorded in the same run, with no reconciliation left for anybody.
        store, hosted = self.store, []

        def moved(*_, **__):
            tip, state = store.read()
            state["others"] = state.get("others", 0) + 1
            store.append(tip, state)

        def children(binding, feature):
            moved()
            return list(hosted)

        def send(binding, feature, fields, text, *, kind):
            hosted.append(dict(child(9, "The debt is visible."), body=text))
        self.prepare.side_effect = lambda *args, **kw: (moved(), (5, dict(fields=1)))[1]
        self.send.side_effect = send
        recorded = reserve_requirement(self.cfg, store, self.binding, "f1", self.proposal, lambda: True, self.spec, children,
                                       self.prepare, self.send)
        (entry,) = store.state["debtRequirements"].values()
        self.assertEqual((recorded["number"], recorded["reuse"], entry["number"], self.send.call_count, self.prepare.call_count),
                         (9, False, 9, 1, 1))
        # A run that died after its create (the record of the number never written) is reconciled by the next run the
        # same way: the token finds the one issue, and nothing is created again.
        del store.state["debtRequirements"][next(iter(store.state["debtRequirements"]))]["number"]
        again = reserve_requirement(self.cfg, store, self.binding, "f1", self.proposal, lambda: True, self.spec, children,
                                    self.prepare, self.send)
        self.assertEqual((again["number"], self.send.call_count), (9, 1))

    def test_a_reservation_that_changed_or_vanished_before_creation_is_refused(self):
        entry = dict(finding="f1", author=5)
        confirm_reservation(dict(epoch=1, debtRequirements=dict(k=entry)), dict(epoch=1), "debtRequirements", "k", entry)
        for live in (dict(epoch=2, debtRequirements=dict(k=entry)), dict(epoch=1, debtRequirements=dict(k=dict(entry, author=99))),
                     dict(epoch=1, debtRequirements={}), dict(epoch=1)):
            with self.subTest(live), self.assertRaisesRegex(Refused, "reservation changed before creation"):
                confirm_reservation(live, dict(epoch=1), "debtRequirements", "k", entry)


class NativeReadsTests(unittest.TestCase):
    def test_children_are_read_from_the_features_sub_issues_and_matched_by_their_single_criterion(self):
        pages = [[child(1, "A.", kind="Requirement"), child(2, "B.", kind="Task", labels=())],
                 [child(3, "C.", kind="Requirement", labels=("other",))]]
        read = Mock(return_value=pages)
        binding = dict(slug="o/r")
        self.assertEqual([r["number"] for r in requirement_children(binding, 2, read)], [1, 3])
        self.assertEqual([r["number"] for r in debt_children(binding, 2, read)], [1])
        self.assertIn("repos/o/r/issues/2/sub_issues", read.call_args.args[0][-1])
        self.assertEqual(filing_child(binding, 2, body("B."), read), 2)
        self.assertIsNone(filing_child(binding, 2, body("Zed."), read))
        self.assertIsNone(filing_child(binding, 2, "no criterion", read))
        with self.assertRaisesRegex(Refused, "multiple existing Tasks"):
            filing_child(binding, 2, body("B."), Mock(return_value=[[child(1, "B.", kind="Task"),
                                                                      child(2, "B.", kind="Task")]]))
        self.assertEqual(criterion_of(body("  Spaced   out. ")), "Spaced out.")
        self.assertIsNone(criterion_of("nothing"))
        two = "### Acceptance criteria\n- [ ] 1. One.\n- [ ] 2. Two.\n"
        self.assertEqual(sibling_criteria(two), ["One.", "Two."])
        self.assertEqual(sibling_criteria(body("Only.")), "Only.")


class FileNativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.binding = dict(root=self.tmp.name)
        self.spec = dict(milestone="Later", labels=["debt", "x"], tasks=[1, 2])
        self.row = dict(title="T", body="B")

    def write(self, kind, stdout="Created #12: T\n", code=0, **kw):
        env_seen = {}
        def run(args, **options):
            env_seen.update(options["env"])
            env_seen["args"] = [str(a) for a in args]
            return Mock(returncode=code, stdout=stdout)
        with patch.object(debt_filing, "registered_program", return_value="/bin/new-issue"), \
                patch.dict("os.environ", dict(PROCESS_DEBT_FINDING="leak", PROCESS_PLANNED_REQUIREMENT="leak",
                                              PROCESS_RESUME_PLANNED_TASK="leak")), \
                patch.object(debt_filing.subprocess, "run", run):
            result = file_native(self.binding, "id1", self.spec, kind, 2, self.row, **kw)
        return result, env_seen

    def test_a_task_body_is_closed_with_the_templates_ticking_paragraph_and_nothing_else_changes(self):
        from kit.runtime.debt_filing import with_ticking
        ticking = "The developer implements these criteria and does not tick them. QA ticks a box only after independently validating that criterion; an unticked box means not validated."
        head, tail = "### Outcome\n\nAs a user.\n\n### Acceptance criteria\n\n- [ ] 1. Given a, when b, then c.", "### Area\n\ncore\n"
        done = f"{head}\n\n{ticking}\n\n{tail}"
        self.assertEqual(with_ticking(f"{head}\n\n{tail}"), done)
        self.assertEqual(with_ticking(done), done)
        self.assertEqual(with_ticking(f"{head}\n\nTick them.\n\n{tail}"), done)
        self.assertEqual(with_ticking(f"{head}\n"), f"{head}\n\n{ticking}\n")
        self.assertEqual(with_ticking("B"), "B")

    def test_the_registered_writer_receives_the_item_and_only_the_environment_its_mode_needs(self):
        number, seen = self.write("Requirement")
        self.assertEqual(number, 12)
        args = seen["args"]
        self.assertEqual((args[0], args[1], args[3], args[4:6]), ("/bin/new-issue", "T", "Todo", ["--kind", "Requirement"]))
        self.assertEqual((args[args.index("--tasks") + 1], args[args.index("--parent") + 1]), ("2", "2"))
        self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == "--label"], ["debt", "x"])
        self.assertEqual((seen["PROCESS_DEBT_FINDING"], "PROCESS_PLANNED_REQUIREMENT" in seen,
                          "PROCESS_RESUME_PLANNED_TASK" in seen), ("id1", False, False))
        _, seen = self.write("Task", stdout="Reused debt Requirement #44 (x)\n")
        self.assertNotIn("--tasks", seen["args"])
        number, seen = self.write("Requirement", stdout="Reused planned Requirement #44 (x)\n", planning=True)
        self.assertEqual((number, seen["PROCESS_PLANNED_REQUIREMENT"], "PROCESS_DEBT_FINDING" in seen), (44, "id1", False))
        _, seen = self.write("Task", planning=True, recover=True)
        self.assertEqual(seen["PROCESS_RESUME_PLANNED_TASK"], "1")
        number, seen = self.write("Question")
        self.assertEqual(seen["args"][1:3], ["--product-question", "id1"])
        self.assertNotIn("PROCESS_DEBT_FINDING", seen)
        self.assertEqual(seen["args"][seen["args"].index("Asked") - 0], "Asked")
        none, seen = self.write("Task", stdout="", check_only=True)
        self.assertIsNone(none)
        self.assertEqual(seen["args"][1], "--check-only")

    def test_a_failed_or_ambiguous_writer_reply_never_names_a_filed_item(self):
        with self.assertRaisesRegex(Refused, r"Task writer needs readback \(exit 3\)"):
            self.write("Task", code=3)
        for stdout in ("nothing useful\n", "Created #1: a\nCreated #2: b\n"):
            with self.subTest(stdout), self.assertRaisesRegex(Refused, "did not identify one filed item"):
                self.write("Task", stdout=stdout)


class AdvanceFilingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="m", witness=self.tmp.name + "/head")
        self.storage = Path(self.tmp.name) / "head.incidental-evidence"
        self.store = MemoryStore()
        self.binding = dict(slug="r")
        self.spec = dict(finding="f", feature=2, milestone="Later", labels=["debt"],
                         requirement=dict(title="R", body=body("R is visible.")),
                         tasks=[dict(title="A", body=body("A.", "@requirement")), dict(title="B", body=body("B."))])
        self.assessment = save_bytes(self.storage, json.dumps(self.spec).encode())
        self.store.state.update(owner=dict(machine="m"), incidentalFindings={
            "f": dict(status="ready-to-file", assessment=self.assessment)})

    def advance(self, **kw):
        options = dict(write=Mock(return_value=10), validate=Mock(), child=Mock(return_value=None),
                       measure=lambda *_: dict(overLimit=False, otherIteration=[], tasks=[11, 12]))
        options.update(kw)
        advance_filing(self.cfg, self.store, self.binding, "f", lambda: True, **options)
        return options

    def test_a_filing_that_is_not_ready_or_whose_children_changed_is_never_advanced_blindly(self):
        self.store.state["incidentalFindings"]["f"]["status"] = "awaiting-architect"
        options = self.advance()
        options["write"].assert_not_called()
        item = self.store.state["incidentalFindings"]["f"]
        item.update(status="ready-to-file", requirement=10, tasks=[11])
        with self.assertRaisesRegex(Refused, "already filed child changed"):
            self.advance(child=Mock(return_value=99))
        item.pop("tasks")
        item["childIntent"] = dict(index=0, existing=21)
        with self.assertRaisesRegex(Refused, "existing matching child changed"):
            self.advance(child=Mock(return_value=22))
        item["childIntent"] = dict(index=0, existing=None)
        with self.assertRaisesRegex(Refused, "needs independent readback"):
            self.advance(write=Mock(return_value=11), child=Mock(side_effect=[None, 12]))
        item.pop("childIntent", None)
        for label, measured in (("over the parent's limit", dict(overLimit=True, otherIteration=[], tasks=[11, 12])),
                                ("placed in another iteration", dict(overLimit=False, otherIteration=[7], tasks=[11, 12])),
                                ("missing from the native parent", dict(overLimit=False, otherIteration=[], tasks=[11]))):
            with self.subTest(label):
                item["tasks"] = []
                with self.assertRaisesRegex(Refused, "fit their parent"):
                    self.advance(child=lambda b, p, text: 11 if "A." in text else 12, measure=lambda *_, m=measured: m)

    def test_the_requirement_is_checked_before_creation_and_each_child_is_checked_against_its_parent(self):
        calls = []
        def child(binding, parent, text):
            calls.append((parent, "A." in text))
            return {True: 11, False: 12}["A." in text] if len(calls) % 2 == 0 else None
        options = self.advance(child=child, write=Mock(side_effect=[10, 11, 12]))
        validated = [c.args[3] for c in options["validate"].call_args_list]
        self.assertEqual(validated, ["Requirement", "Task", "Task"])
        self.assertEqual(options["validate"].call_args_list[1].args[5]["body"].count("#1"), 1)
        self.assertEqual(options["write"].call_args_list[1].args[5]["body"].count("#10"), 1)
        item = self.store.state["incidentalFindings"]["f"]
        self.assertEqual((item["status"], item["requirement"], item["tasks"]), ("filed", 10, [11, 12]))


class DebtServiceTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r")
        self.cfg = dict(machine="m", worktree="/wt", witness="/w")

    @contextmanager
    def environment(self, *, project=None, binding_slug="o/r"):
        binding = dict(slug=binding_slug, project=project or dict(scripts=dict(newIssue="x")))
        @contextmanager
        def checkout(_binding):
            yield dict(root="/src")
        with patch("kit.runtime.config.project_binding", return_value=binding), \
                patch("kit.runtime.pull_review.review_checkout", checkout), \
                patch.object(debt_filing, "board_action_enabled", return_value=True) as enabled, \
                patch.object(debt_filing, "advance_filing") as advance, \
                patch.object(debt_filing, "assign_filing") as assign, \
                patch.object(debt_filing, "advance_question_filing") as question, \
                patch("kit.runtime.question_sweep.advance_sweep") as sweep:
            yield dict(enabled=enabled, advance=advance, assign=assign, question=question, sweep=sweep)

    def test_a_sweep_that_waits_is_logged_with_its_reason_once_until_the_reason_changes(self):
        self.store.state["jobs"] = {"s1": dict(job="question-sweep", state="open")}
        service = DebtService(self.cfg, self.store, lambda: True, "cap", session_enabled=lambda: True)
        full = Refused("Question sweep needs reconciliation for 695: #695 project issue cap reached")
        error = io.StringIO()
        with self.environment() as seen, contextlib.redirect_stderr(error):
            seen["sweep"].side_effect = [full, full, KeyError("slot"), None, full]
            for _ in range(5):
                service.__dict__.get("sweepRetries", {}).clear()
                service.advance()
        lines = error.getvalue().splitlines()
        self.assertEqual(lines[0], "Question sweep pending s1: Question sweep needs reconciliation for 695: #695 project issue "
                                   "cap reached")
        self.assertRegex(lines[1], r"^Question sweep pending s1: KeyError 'slot' at \S+\.py:\d+ in \w+$")
        self.assertEqual(lines[2:], lines[:1])

    def test_a_sweep_the_tracker_could_not_answer_is_tried_again_after_a_growing_wait(self):
        self.store.state["jobs"] = {"s1": dict(job="question-sweep", state="open")}
        service = DebtService(self.cfg, self.store, lambda: True, "cap", session_enabled=lambda: True)
        now = [1000.0]
        with self.environment() as seen, patch.object(debt_filing.time, "time", lambda: now[0]), \
                contextlib.redirect_stderr(io.StringIO()):
            seen["sweep"].side_effect = [OSError("tracker timed out"), OSError("tracker timed out"), None]
            service.advance()
            service.advance()                       # inside the wait: the tracker is not asked again
            self.assertEqual(seen["sweep"].call_count, 1)
            now[0] += 31
            service.advance()
            self.assertEqual(seen["sweep"].call_count, 2)
            now[0] += 61
            service.advance()                       # the second wait is longer, and a success clears it
            self.assertEqual(seen["sweep"].call_count, 3)
            now[0] += 5
            self.assertEqual(service.sweepRetries, {})

    def test_each_open_item_is_routed_to_its_own_writer_and_failures_do_not_block_the_next(self):
        state = self.store.state
        state["jobs"] = {"s1": dict(job="question-sweep", state="open"), "s2": dict(job="question-sweep", state="complete"),
                         "c": dict(job="coaching", state="open")}
        state["productQuestions"] = {"q1": dict(status="open"), "q2": dict(status="filed")}
        state["incidentalFindings"] = {"i1": dict(status="ready-to-file"), "i2": dict(status="awaiting-architect"),
                                       "i3": dict(status="filed"), "i4": dict(status="ready-to-file"),
                                       "i5": dict(status="awaiting-architect", answerScope=True)}
        service = DebtService(self.cfg, self.store, lambda: True, "cap", session_enabled=lambda: True)
        with self.environment() as seen:
            seen["advance"].side_effect = [OSError("tracker"), None]
            service.advance()
        self.assertEqual([c.args[3] for c in seen["sweep"].call_args_list], ["s1"])
        self.assertEqual([c.args[3] for c in seen["question"].call_args_list], ["q1"])
        self.assertEqual([c.args[3] for c in seen["advance"].call_args_list], ["i1", "i4"])
        # work an owner's answer needs is assigned ahead of debt
        self.assertEqual([c.args[3] for c in seen["assign"].call_args_list], ["i5", "i2"])
        self.assertEqual(seen["assign"].call_args.args[5], "cap")
        with self.environment() as seen:
            DebtService(self.cfg, self.store, lambda: False, None).advance()
            DebtService(dict(self.cfg, machine="other"), self.store, lambda: True, None).advance()
        for name in ("sweep", "question", "advance", "assign"):
            seen[name].assert_not_called()
        state["productQuestions"] = {}
        with self.environment(binding_slug="x/y"), self.assertRaisesRegex(Refused, "another project"):
            service.advance()
        with self.environment() as seen:
            seen["enabled"].return_value = False
            service.advance()
        seen["advance"].assert_not_called()

    def test_polling_runs_one_pass_at_a_time_and_reports_a_failed_pass_once(self):
        service = DebtService(self.cfg, self.store, lambda: True, None)
        service.advance = Mock(side_effect=[RuntimeError("boom"), None])
        try:
            service.poll()
            with self.assertRaisesRegex(RuntimeError, "boom"):
                service.future.result(timeout=5)
            service.poll()
            self.assertEqual(service.advance.call_count, 1)
            service.next_at = 0
            with patch("sys.stderr") as stderr:
                service.poll()
                service.future.result(timeout=5)
            self.assertEqual(service.advance.call_count, 2)
            self.assertTrue(any("Backlog service pending" in str(c) for c in stderr.write.call_args_list))
        finally:
            service.close()


if __name__ == "__main__":
    unittest.main()
