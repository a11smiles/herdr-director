"""Question sweep: evidence inventory refusals, publication claims, status writes and per-question recovery."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_question_sweep as base
from kit.runtime import question_sweep as sweep
from kit.runtime.authority import canonical
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from kit.runtime.question_sweep import advance_sweep, claim_comment, publish_answer, question_evidence


class EvidenceTests(unittest.TestCase):
    setUp = base.QuestionPublicationTests.setUp

    def comment(self, ident, body, login="owner", issue=2, updated="2026-12-03T00:00:01Z"):
        return dict(id=ident, body=body, user=dict(login=login), updated_at=updated,
                    issue_url=f"https://api.github.com/repos/r/issues/{issue}")

    def evidence(self, issue=None, parent=None, pages=None):
        issue = issue or dict(number=2, state="open", type=dict(name="Question"), title="T", body="B")
        parent = parent or dict(number=1, repository_url="https://api.github.com/repos/R")
        replies = iter([issue, parent, pages if pages is not None else [[self.comment(1, "Use A")]]])
        return question_evidence(self.binding, 2, read=lambda args: next(replies))

    def test_only_an_open_question_with_a_verified_parent_and_an_owner_answer_yields_evidence(self):
        self.assertEqual(self.evidence()["answer"]["id"], 1)
        with self.assertRaisesRegex(Refused, "belongs to another issue"):
            self.evidence(issue=dict(number=3))
        self.assertIsNone(self.evidence(issue=dict(number=2, state="closed")))
        self.assertIsNone(self.evidence(issue=dict(number=2, state="open", type=dict(name="Task"))))
        for label, parent in (("self", dict(number=2, repository_url="https://api.github.com/repos/r")),
                              ("number", dict(number="1", repository_url="https://api.github.com/repos/r")),
                              ("repository", dict(number=1, repository_url="https://api.github.com/repos/other"))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "needs a verified parent"):
                self.evidence(parent=parent)
        for label, pages in (("duplicate", [[self.comment(1, "a"), self.comment(1, "b")]]),
                             ("foreign", [[self.comment(1, "a", issue=9)]])):
            with self.subTest(label), self.assertRaisesRegex(Refused, "inventory is inconsistent"):
                self.evidence(pages=pages)
        self.assertIsNone(self.evidence(pages=[[self.comment(1, "Suggestion", login="agent"), self.comment(2, "  ")]]))


class ClaimTests(unittest.TestCase):
    setUp = base.QuestionPublicationTests.setUp

    def claim(self, body="note", action=None, **kwargs):
        return claim_comment({"machine": "m"}, self.store, self.binding, lambda: True, action or self.action, 2, body, **kwargs)

    def test_a_publication_intent_is_recorded_once_and_only_by_the_current_epoch_and_assessment(self):
        self.assertTrue(self.claim())
        self.assertFalse(self.claim())
        with self.assertRaisesRegex(Refused, "intent changed"):
            self.claim("different")
        with self.assertRaisesRegex(Refused, "requires its settled assessment"):
            self.claim(action=dict(self.action, assessment="other"))
        self.store.state["actions"]["act"]["status"] = "reserved"
        with self.assertRaisesRegex(Refused, "requires its settled assessment"):
            self.claim("another")
        self.store.state["actions"]["act"]["status"] = "settled"
        with self.assertRaisesRegex(Refused, "ownership changed"):
            self.claim("another", epoch=5)
        self.store.state["retirement"] = True
        with self.assertRaisesRegex(Refused, "ownership changed"):
            self.claim("another")
        del self.store.state["retirement"]
        self.store.state["actions"]["act"].pop("commentIntents")
        calls = []
        append = self.store.append
        def busy(tip, state):
            calls.append(tip)
            if len(calls) == 1:
                raise Conflict()
            return append(tip, state)
        with patch.object(self.store, "append", side_effect=busy):
            self.assertTrue(self.claim("retried"))
        self.store.state["actions"]["act"].pop("commentIntents")
        with patch.object(self.store, "append", side_effect=Conflict()), self.assertRaisesRegex(Conflict, "journal busy"):
            self.claim("never")


class PublishTests(base.QuestionPublicationTests):
    def test_a_conflicting_prior_receipt_or_unconfirmed_status_stops_publication(self):
        self.notes["repos/r/issues/1/comments"] = [dict(user=dict(login="writer"), id=1,
                                                       body="<!-- process-question-review:act -->\nsomething else")]
        with self.assertRaisesRegex(Refused, "differs from its original receipt"):
            self.publish()
        self.notes.clear()
        self.interrupt = False
        with self.assertRaisesRegex(Refused, "Question status awaits readback"):
            publish_answer(self.binding, self.packet, self.report, self.action, lambda: None,
                           lambda i, b: claim_comment({"machine": "m"}, self.store, self.binding, lambda: True, self.action, i, b),
                           read=self.read, write_status=lambda *a: None, queue=lambda *a, **k: {"items": []})

    def test_the_registered_status_writer_is_run_in_the_project_checkout_when_no_writer_is_injected(self):
        self.interrupt = False
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "set-status"
            marker = Path(tmp) / "marker"
            program.write_text(f"#!/bin/sh\necho \"$1 $2\" > {marker}\n")
            program.chmod(program.stat().st_mode | stat.S_IXUSR)
            def queue(binding, destination, **kwargs):
                return {"items": [{"issue": 2}] if marker.exists() else []}
            with patch.object(sweep, "review_checkout", return_value=nullcontext(dict(root=tmp))), \
                    patch("kit.runtime.config.registered_program", return_value=str(program)):
                result = publish_answer(self.binding, self.packet, self.report, self.action, lambda: None,
                                        lambda i, b: claim_comment({"machine": "m"}, self.store, self.binding, lambda: True,
                                                                   self.action, i, b), read=self.read, queue=queue)
            self.assertEqual((result, marker.read_text().strip()), ("Resolved", "2 Resolved"))


class SweepRecoveryTests(unittest.TestCase):
    setUp = base.QuestionPublicationTests.setUp

    def prepare(self, **job):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cfg = dict(project="r", machine="m", witness=str(root / "head"), checkoutRoot=str(root / "workers"),
                        workerImage="fixture",
                        targets={"question-sweep": dict(harness="codex", role="business-analyst", model="m")})
        self.archive = Path(self.cfg["witness"]).with_suffix(".question-evidence")
        self.store.state.update(actions={}, epoch=1, jobs={"first": dict(dict(issues=[2], decisions={}, state="reserved"), **job)})

    def tick(self, observe, queue, publish=None, capacity=None):
        advance_sweep(self.cfg, self.store, self.binding, "first", lambda: True, capacity, observe=observe, queue=queue,
                      publish=publish or Mock(return_value="Resolved"))

    def test_finished_or_unreadable_questions_are_skipped_or_reported_without_losing_the_others(self):
        self.prepare()
        observe = Mock()
        self.store.state["jobs"]["first"]["state"] = "complete"
        self.tick(observe, lambda *a: dict(items=[]))
        self.store.state["jobs"]["first"].pop("issues")
        self.store.state["jobs"]["first"]["state"] = "reserved"
        self.tick(observe, lambda *a: dict(items=[]))
        observe.assert_not_called()
        self.store.state["jobs"]["first"].update(issues=[2, 3])
        def queue(binding, status, **kwargs):
            raise OSError("tracker unavailable")
        with self.assertRaisesRegex(Refused, "needs reconciliation for 2,3"):
            self.tick(observe, queue)
        self.store.state["jobs"]["first"]["issues"] = [2]
        self.tick(observe, lambda *a: dict(items=[]))
        self.assertEqual((self.store.state["jobs"]["first"]["state"], self.store.state["jobs"]["first"]["decisions"]),
                         ("complete", {"2": "no-current-owner-answer"}))

    def test_a_sweep_left_for_the_next_pass_says_why_for_each_of_its_questions(self):
        """The broker's log printed this refusal as the bare word Refused: nobody could tell what it waited on."""
        self.prepare(issues=[2, 3, 4])
        def observe(binding, number):
            if number == 2:
                raise Refused("Question needs a verified parent")
            if number == 3:
                raise OSError("text a remote wrote")
            raise Conflict("Question publication journal busy")
        with self.assertRaises(Refused) as caught:
            self.tick(observe, lambda *a, **k: dict(items=[dict(issue=2), dict(issue=3), dict(issue=4)]))
        self.assertRegex(str(caught.exception), r"^Question sweep needs reconciliation for 2,3,4: #2 Question needs a verified "
                                               r"parent; #3 OSError at question_sweep\.py:\d+ in advance_question; #4 Question publication journal busy$")
        self.assertEqual(sweep.waits_on(Refused()), "Refused")

    def test_an_answered_question_gets_its_analyst_while_every_team_slot_is_in_use(self):
        """The live case: three Tasks held the project's three slots, so the analyst of two answered Questions was
        refused a slot on every pass and the owner's answers were never applied."""
        from kit.runtime.director import occupied_issues
        self.prepare()
        answered = lambda *a, **k: dict(items=[dict(issue=2)])
        self.store.state["tasks"] = {str(n): dict(slotEpoch=1, stage="qa") for n in (350, 352, 433)}
        seats = lambda: (3, ())
        self.assertEqual(len(occupied_issues(self.store.state, ())), seats()[0])  # the board is full
        made = dict(id="n" * 64, issue=2, stage="question-sweep", status="launched", epoch=1, cause="question/x")
        with patch.object(sweep, "review_checkout", return_value=nullcontext(dict(root=self.tmp.name))), \
                patch.object(sweep, "git", return_value="a" * 40), patch.object(sweep, "deliver") as deliver, \
                patch.object(sweep, "reserve", side_effect=lambda live, *a, **k: dict(made)):
            self.tick(lambda *a: self.packet, answered, capacity=seats)
            self.assertEqual((deliver.call_count, deliver.call_args.args[1:3]), (1, (2, "question-sweep")))
            deliver.call_args.kwargs["admit"](self.store.state, 2, "question-sweep", "question/x", 1)
            # A paused project or a changed registration still starts nobody, and the line says so.
            paused = Mock(side_effect=Refused("project dispatch is paused"))
            with self.assertRaisesRegex(Refused, "needs reconciliation for 2: #2 project dispatch is paused$"):
                self.tick(lambda *a: self.packet, answered, capacity=paused)
            self.assertEqual(deliver.call_count, 1)
        # The analyst at work holds no team slot either.
        self.store.state["actions"] = {made["id"]: made}
        self.assertEqual(sorted(occupied_issues(self.store.state, ())), [350, 352, 433])

    def test_in_flight_assessments_a_spent_budget_and_lost_status_responses_are_recovered_once(self):
        self.prepare()
        answered = lambda *a, **k: dict(items=[dict(issue=2)])
        evidence = save_bytes(self.archive, canonical(self.packet))
        cause = "question/" + evidence
        self.store.state["actions"] = {"other": dict(id="other", cause="question/old", status="reserved", issue=2),
                                       "mine": dict(id="mine", cause=cause, status="reserved", issue=2)}
        self.store.state["stages"]["2/question-sweep"] = ["other"]
        self.tick(lambda *a: self.packet, answered)
        self.assertEqual(self.store.state["jobs"]["first"]["decisions"], {})
        self.store.state["stages"]["2/question-sweep"] = ["other", "mine"]
        self.tick(lambda *a: self.packet, answered)
        self.assertEqual(self.store.state["jobs"]["first"]["decisions"], {})
        del self.store.state["actions"]["mine"]
        self.store.state["stages"]["2/question-sweep"] = []
        with patch.object(sweep, "review_checkout", return_value=nullcontext(dict(root=self.tmp.name))), \
                patch.object(sweep, "git", return_value="a" * 40), \
                patch.object(sweep, "deliver", side_effect=BudgetExhausted("spent")), \
                patch.object(sweep, "reserve", side_effect=lambda live, *a, **k: dict(id="n" * 64)):
            self.tick(lambda *a: self.packet, answered)
        self.assertEqual(self.store.state["jobs"]["first"]["decisions"], {"2": "analyst-stage-limit"})
        self.prepare()
        report = dict(self.report)
        original = dict(self.packet)
        digest = save_bytes(self.archive, canonical(original))
        self.store.state["actions"] = {"done": dict(id="done", cause="question/" + digest, slot="first", issue=2,
                                                   status="settled", commentIntents={"2": "d"}, disposition="approved",
                                                   assessment=save_bytes(self.archive, canonical(report)), evidence=digest)}
        self.store.state["stages"]["2/question-sweep"] = ["done"]
        queue = lambda binding, status, **k: dict(items=[dict(issue=2)] if status == "Resolved" else [])
        self.tick(lambda *a: original, queue)
        self.assertEqual(self.store.state["jobs"]["first"]["decisions"], {"2": "Resolved"})
        self.assertEqual(self.store.state["jobs"]["first"]["state"], "complete")

    def test_ownership_loss_a_busy_journal_and_a_changed_answer_all_leave_the_question_for_reconciliation(self):
        self.prepare()
        answered = lambda *a, **k: dict(items=[dict(issue=2)])
        calls = []
        def losing():
            calls.append(1)
            if len(calls) == 2:
                self.store.state["epoch"] = 9
            return True
        with self.assertRaisesRegex(Refused, "needs reconciliation for 2"):
            advance_sweep(self.cfg, self.store, self.binding, "first", losing, None, observe=lambda *a: None,
                          queue=answered, publish=Mock())
        self.store.state["epoch"] = 1
        def bump(*a, **k):
            self.store.state["epoch"] = 5
            return dict(items=[])
        with self.assertRaisesRegex(Refused, "needs reconciliation for 2"):
            self.tick(Mock(), bump)
        self.store.state["epoch"] = 1
        with patch.object(self.store, "append", side_effect=Conflict()), \
                self.assertRaisesRegex(Refused, "needs reconciliation for 2"):
            self.tick(Mock(), lambda *a, **k: dict(items=[]))
        evidence = save_bytes(self.archive, canonical(self.packet))
        self.store.state["actions"] = {"s": dict(id="s", cause="question/" + evidence, status="settled", issue=2,
                                                 disposition="approved", evidence=evidence,
                                                 assessment=save_bytes(self.archive, canonical(self.report)))}
        self.store.state["stages"]["2/question-sweep"] = ["s"]
        observed = iter([self.packet, dict(self.packet, parent=7)])
        publish = lambda binding, packet, report, action, fence, claim: fence()
        with self.assertRaisesRegex(Refused, "needs reconciliation for 2"):
            self.tick(lambda *a: next(observed), answered, publish=publish)
        self.assertEqual(self.store.state["jobs"]["first"]["decisions"], {})


class SweepConvergenceTests(SweepRecoveryTests):
    """The three states a sweep was left in by a busy journal, a loose analyst and a restart."""

    def settled(self):
        return save_bytes(self.archive, canonical(self.packet))

    def test_a_refused_assessment_names_the_one_thing_to_correct(self):
        self.packet = dict(issue=2, parent=1, answer=dict(id=9, body="Choose option A."))
        action = dict(issue=2)
        good = dict(issue=2, answer=9, route="follow-up", text="Which?", evidence="option A")
        sweep.verify_answer(self.packet, action, good, "approved")
        for label, change, words in (
                ("framed quote", dict(evidence='Owner said, verbatim: "Choose option A."'), "verbatim excerpt"),
                ("blank quote", dict(evidence=" "), "quote the owner's exact answer"),
                ("comment", dict(answer=8), "latest comment ID 9"),
                ("route", dict(route="skip"), "resolve or follow-up"),
                ("text", dict(text=""), "1 to 4000"),
                ("issue", dict(issue=3), "issue must be 2")):
            with self.subTest(label), self.assertRaisesRegex(Refused, words):
                sweep.verify_answer(self.packet, action, dict(good, **change), "approved")
        with self.assertRaisesRegex(Refused, "exactly issue, answer"):
            sweep.verify_answer(self.packet, action, dict(good, extra=1), "approved")
        with self.assertRaisesRegex(Refused, "settled approved"):
            sweep.verify_answer(self.packet, action, good, "rejected")

    def test_a_launch_whose_receipt_was_lost_is_recorded_from_the_worker_terminal(self):
        """The live case: the send succeeded, eight receipt writes lost to a busy journal, the analyst acknowledged
        and was refused for lacking a launch receipt, and nothing ever recorded its terminal."""
        self.prepare()
        self.cfg["worktree"] = "w"
        self.store.state["owner"] = dict(machine="m", terminal="d1")
        cause = "question/" + self.settled()
        self.store.state["actions"] = {"lost": dict(id="lost", cause=cause, status="reserved", transport="send-claimed",
                                                    issue=2, epoch=1, stage="question-sweep")}
        self.store.state["stages"]["2/question-sweep"] = ["lost"]
        answered = lambda *a, **k: dict(items=[dict(issue=2)])
        absent = Mock(return_value=None)
        advance_sweep(self.cfg, self.store, self.binding, "first", lambda: True, None, observe=lambda *a: self.packet,
                      queue=answered, publish=Mock(), locate=absent)
        self.assertEqual(self.store.state["actions"]["lost"]["status"], "reserved")
        found = Mock(return_value="t7")
        advance_sweep(self.cfg, self.store, self.binding, "first", lambda: True, None, observe=lambda *a: self.packet,
                      queue=answered, publish=Mock(), locate=found)
        self.assertEqual((self.store.state["actions"]["lost"]["status"], self.store.state["actions"]["lost"]["terminal"]),
                         ("launched", "t7"))
        self.assertEqual(found.call_args.args, ("lost", "d1", "w"))

    def test_older_slots_holding_an_undecided_question_close_behind_the_newest(self):
        self.prepare()
        jobs = self.store.state["jobs"]
        jobs["third"] = dict(job="question-sweep", issues=[2], decisions={}, state="reserved")
        jobs["second"] = dict(job="question-sweep", issues=[2], decisions={}, state="reserved")
        jobs["first"]["job"] = "question-sweep"
        answered = lambda *a, **k: dict(items=[dict(issue=2)])
        observe = Mock(return_value=None)
        for slot in ("first", "second"):
            advance_sweep(self.cfg, self.store, self.binding, slot, lambda: True, None, observe=observe, queue=answered,
                          publish=Mock())
        jobs = self.store.state["jobs"]
        self.assertEqual([(jobs[s]["state"], jobs[s]["decisions"]) for s in ("first", "second")],
                         [("complete", {"2": "superseded"})] * 2)
        observe.assert_not_called()
        self.assertEqual((jobs["third"]["state"], jobs["third"]["decisions"]), ("reserved", {}))
        advance_sweep(self.cfg, self.store, self.binding, "third", lambda: True, None, observe=observe, queue=answered,
                      publish=Mock())
        observe.assert_called_once()
