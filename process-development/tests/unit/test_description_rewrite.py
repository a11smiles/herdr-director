"""A Task description that needs judgment is rewritten by the business analyst before the Task is registered."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from contextlib import contextmanager
from functools import partial
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import description_rewrite as dr
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan
from kit.runtime.prior_work import planning_review
from test_effects import MemoryStore

REVISION = "a" * 40
PROBLEM = "scope registration needs each written criterion in numbered order"
GOOD = "Deliver the export.\n\n### Acceptance criteria\n\n- [ ] 1. The export lists every member.\n- [ ] 2. The export is a CSV file.\n"
ISSUES = {
    "repos/o/r/issues/480": dict(number=480, title="Export members", body="Do the export.", state="open", type=dict(name="Task")),
    "repos/o/r/issues/480/parent": dict(number=479, title="Member export", body="Members can be exported.", type=dict(name="Requirement")),
    "repos/o/r/issues/479/parent": dict(number=400, title="Membership", body="Manage members.", type=dict(name="Feature")),
}


def read(args):
    return ISSUES[args[1]]


class RewriteCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m", terminal="t1"))
        self.cfg = dict(project="o/r", machine="m", worktree="/wt", witness=scratch.name + "/head",
                        targets={"requirement-review": dict(harness="claude", role="business-analyst")})
        self.binding = dict(slug="o/r", branch="main", root="/r", project={})
        self.observe = partial(dr.context, read=read, head=lambda binding: REVISION)
        self.sent = []

    def launch(self, cfg, store, enabled, source, head, spec, command, files, row, *, writable):
        self.sent.append(dict(head=head, role=spec["role"], command=command, packet=json.loads(files["packet.json"]), row=dict(row), writable=writable))
        return "t9"

    def step(self, **options):
        @contextmanager
        def checkout(binding):
            yield dict(root="/src")
        review = partial(planning_review, checkout=checkout, send=self.launch)
        options.setdefault("waits", lambda *a, **k: False)
        with patch("kit.runtime.prior_work.git", return_value=REVISION), \
                patch("kit.runtime.harness.launch_argv", side_effect=lambda harness, role, brief, model: [harness, role, brief]):
            return dr.rewrite(self.cfg, self.store, self.binding, 480, PROBLEM, lambda: True, lambda: (3, set()), observe=self.observe,
                              review=review, head=lambda binding: REVISION, answer=lambda row: None, **options)

    def settle(self, report, disposition="approved"):
        """Record the analyst's settlement the way the broker does once verify_rewrite accepts the report."""
        state = self.store.state
        row = state["actions"][state["stages"]["480/requirement-review"][-1]]
        archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        packet = json.loads(read_plan(archive, row["evidence"]))
        if disposition == "approved":
            dr.verify_rewrite(packet, row, report, disposition)
            from kit.runtime.plans import save_bytes
            row["assessment"] = save_bytes(archive, canonical(report))
        row.update(status="settled", disposition=disposition)
        return row


class LaunchTests(RewriteCase):
    def test_the_registered_business_analyst_is_sent_the_task_its_requirement_and_feature(self):
        with self.assertRaisesRegex(Refused, "numbered order; the business analyst is rewriting its description"):
            self.step()
        sent, = self.sent
        self.assertEqual((sent["role"], sent["head"], sent["writable"], sent["command"][:2]), ("business-analyst", REVISION, False, ["claude", "business-analyst"]))
        self.assertIn("Rewrite the Task description", sent["command"][2])
        packet = sent["packet"]
        self.assertEqual((packet["description"], packet["problem"], packet["task"]["body"], packet["requirement"]["number"], packet["feature"]["number"]),
                         (480, PROBLEM, "Do the export.", 479, 400))
        row = self.store.state["actions"][self.store.state["stages"]["480/requirement-review"][-1]]
        self.assertEqual((row["issue"], row["stage"], row["planningSubject"], row["contextDigest"], row["inputHead"]),
                         (480, "requirement-review", "description", packet["digest"], REVISION))
        # the same description is never sent twice while its analyst works
        with self.assertRaisesRegex(Refused, "is rewriting its description"):
            self.step()
        self.assertEqual(len(self.sent), 1)

    def test_the_rewritten_body_is_written_through_the_issue_editor_and_the_task_is_read_again(self):
        with self.assertRaises(Refused):
            self.step()
        self.settle(dict(task=480, body=GOOD))
        write = Mock()
        with patch.object(dr, "query", read):
            self.assertIs(self.step(write=write), True)
            (binding, issue, body, head, fence), _ = write.call_args
            self.assertEqual((binding, issue, body, head), (self.binding, 480, GOOD, REVISION))
            fence()
            with patch.dict(ISSUES, {"repos/o/r/issues/480": dict(ISSUES["repos/o/r/issues/480"], body="Edited meanwhile.")}), \
                    self.assertRaisesRegex(Refused, "body changed before its description was rewritten"):
                fence()
        self.assertEqual(len(self.sent), 1)

    def test_two_rewrites_that_leave_the_condition_failing_ask_the_owner_once_and_send_no_third(self):
        ask = Mock()
        bodies = ["Still no criteria.", "Again no criteria."]
        for number, body in enumerate(bodies, 1):
            with self.assertRaises(Refused):
                self.step(ask=ask)
            self.settle(dict(task=480, body=GOOD))
            # the editor wrote, but the Task that comes back still fails the same condition
            ISSUES["repos/o/r/issues/480"] = dict(ISSUES["repos/o/r/issues/480"], body=body)
            self.addCleanup(ISSUES.__setitem__, "repos/o/r/issues/480", dict(ISSUES["repos/o/r/issues/480"], body="Do the export."))
            self.assertEqual(len(self.sent), number)
        for _ in range(2):
            with self.assertRaisesRegex(Refused, "numbered order; 2 analyst rewrites did not correct it and its owner was asked"):
                self.step(ask=ask)
        self.assertEqual((len(self.sent), ask.call_count), (2, 2))
        self.assertEqual(ask.call_args.args[3:], (480, PROBLEM))
        # the Alert itself is one per Task however often it is queued
        with patch("kit.runtime.alerts.queue_question", side_effect=lambda cfg, store, epoch, packet, ruling: (packet["action"], packet["measurement"], ruling["reason"])) as queue:
            first = dr.ask_owner(self.cfg, self.store, self.store.state, 480, PROBLEM)
            self.assertEqual(first, dr.ask_owner(self.cfg, self.store, self.store.state, 480, "another condition")[:2] + (first[2],))
        self.assertEqual((first[0], first[2]), ("task-description/480", f"Task #480 cannot start: {PROBLEM}"))
        self.assertIn(PROBLEM, queue.call_args_list[0].args[3]["evidence"])


class QuestionTests(RewriteCase):
    def test_a_product_decision_becomes_a_question_under_the_requirement_and_the_task_waits(self):
        with self.assertRaises(Refused):
            self.step()
        self.settle(dict(task=480, question=dict(title="Which members are exported?", body="All members or only active ones.")))
        with self.assertRaisesRegex(Refused, "waits on the product Question raised for its description"):
            self.step(write=Mock(side_effect=AssertionError))
        (identity, row), = self.store.state["productQuestions"].items()
        report = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".incidental-evidence"), row["digest"]))
        self.assertEqual((row["issue"], row["status"], report), (480, "pending", dict(parent=479, title="Which members are exported?",
                                                                                      body="All members or only active ones.")))
        with self.assertRaisesRegex(Refused, "waits on the product Question"):
            self.step(waits=dr.waits_on_question)
        self.assertEqual((len(self.store.state["productQuestions"]), len(self.sent)), (1, 1))

    def test_a_filed_question_is_recorded_as_the_blocker_and_a_closed_one_releases_the_task(self):
        state = self.store.state
        state["productQuestions"] = {"q1": dict(issue=480, status="filed", number=900, digest="d"), "q2": dict(issue=481, status="pending", digest="e")}
        link = Mock()
        answer = lambda status: lambda args: dict(state=status)
        self.assertTrue(dr.waits_on_question(self.store, self.binding, lambda: True, state, 480, read=answer("open"), link=link))
        self.assertEqual(link.call_args.args[3:], (self.binding, "q1", state["productQuestions"]["q1"]))
        self.assertFalse(dr.waits_on_question(self.store, self.binding, lambda: True, state, 480, read=answer("closed"), link=link))
        self.assertEqual((self.store.state["productQuestions"]["q1"].get("applied"), link.call_count), (True, 1))
        self.assertTrue(dr.waits_on_question(self.store, self.binding, lambda: True, state, 481, read=answer("open"), link=link))
        self.assertFalse(dr.waits_on_question(self.store, self.binding, lambda: True, state, 482, read=answer("open"), link=link))
        # a Question whose ruling is published waits on nobody, though its issue is still open
        state = self.store.state
        state["productQuestions"]["q3"] = dict(issue=483, status="filed", number=901, digest="f")
        state["questionPublications"] = {"901": dict(destination="Resolved", parent=479, action="a")}
        self.assertFalse(dr.waits_on_question(self.store, self.binding, lambda: True, state, 483, read=answer("open"), link=link))
        self.assertEqual((self.store.state["productQuestions"]["q3"].get("applied"), link.call_count), (True, 1))


class ReportTests(RewriteCase):
    def test_a_report_is_the_complete_numbered_description_or_one_question(self):
        packet = self.observe(self.binding, 480, PROBLEM)
        assigned = dict(issue=480, contextDigest=packet["digest"], inputHead=REVISION)
        dr.verify_rewrite(packet, assigned, dict(task=480, body=GOOD), "approved")
        dr.verify_rewrite(packet, assigned, dict(task=480, question=dict(title="T", body="B")), "approved")
        for message, report, row, disposition in (
                ("measured Task or assignment", dict(task=480, body=GOOD), assigned, "revision-required"),
                ("measured Task or assignment", dict(task=480, body=GOOD), dict(assigned, contextDigest="x"), "approved"),
                ("names another Task", dict(task=481, body=GOOD), assigned, "approved"),
                ("not both", dict(task=480, body=GOOD, question=dict(title="T", body="B")), assigned, "approved"),
                ("title and body", dict(task=480, question=dict(title="T", body=" ")), assigned, "approved"),
                ('needs a "### Acceptance criteria" section', dict(task=480, body="Deliver the export."), assigned, "approved"),
                ("numbered from 1 in order", dict(task=480, body=GOOD.replace("2. The", "3. The")), assigned, "approved"),
                ("numbered from 1 in order", dict(task=480, body=GOOD.replace("- [ ] 1.", "- [x] 1.")), assigned, "approved"),
                ("at least one acceptance criterion", dict(task=480, body="X\n\n### Acceptance criteria\n\nNone yet.\n"), assigned, "approved"),
                ("the description that failed", dict(task=480, body=GOOD), dict(assigned, contextDigest="same"), "approved")):
            source = packet if "that failed" not in message else dict(packet, digest="same", task=dict(packet["task"], body=GOOD))
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                dr.verify_rewrite(source, row, report, disposition)

    def test_only_an_open_task_under_a_requirement_is_rewritten_and_its_digest_follows_its_text(self):
        first = self.observe(self.binding, 480, PROBLEM)
        self.assertEqual(first["digest"], self.observe(self.binding, 480, PROBLEM)["digest"])
        state = dict(productQuestions=dict(q=dict(issue=480, status="filed", number=900)))
        asked = self.observe(self.binding, 480, PROBLEM, state, answer=lambda row: dict(text="Only active members."))
        self.assertEqual(asked["questions"], [dict(number=900, answer=dict(text="Only active members."))])
        self.assertNotEqual(asked["digest"], first["digest"])
        for change in (dict(state="closed"), dict(type=dict(name="Requirement"))):
            with self.subTest(change), patch.dict(ISSUES, {"repos/o/r/issues/480": dict(ISSUES["repos/o/r/issues/480"], **change)}), \
                    self.assertRaisesRegex(Refused, "only for the current open Task"):
                self.observe(self.binding, 480, PROBLEM)
        with patch.dict(ISSUES, {"repos/o/r/issues/480/parent": dict(number=400, title="F", body="", type=dict(name="Feature"))}), \
                self.assertRaisesRegex(Refused, "parent Requirement"):
            self.observe(self.binding, 480, PROBLEM)

    def test_selection_numbers_the_criteria_itself_and_calls_the_analyst_only_for_the_rest(self):
        advance = Mock(return_value=True)
        repair = dr.repairer(self.cfg, self.store, "enabled", "capacity", number=Mock(return_value=True), advance=advance)
        self.assertIs(repair(self.binding, 480, PROBLEM), True)
        advance.assert_not_called()
        repair = dr.repairer(self.cfg, self.store, "enabled", "capacity", number=Mock(return_value=False), advance=advance)
        self.assertIs(repair(self.binding, 480, PROBLEM), True)
        advance.assert_called_once_with(self.cfg, self.store, self.binding, 480, PROBLEM, "enabled", "capacity")
        from kit.runtime import worker_receipts
        env = Mock(action=dict(planningSubject="description"))
        worker_receipts.assess_requirement(env)
        env.receive.assert_called_once_with(".requirement-evidence", dr.verify_rewrite)


if __name__ == "__main__":
    unittest.main()
