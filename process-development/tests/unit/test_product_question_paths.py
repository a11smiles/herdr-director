"""Product Questions refuse changed placement and recover from partial filing receipts."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from kit.runtime import product_questions as pq
from test_effects import MemoryStore

# A complete body: the filing completes a shorter one, and these cases hold the fields it was given as they are.
REPORT = dict(parent=20, title="Which label?", body=pq.complete_body("### Question\nWhich?\n\n### Why it matters\nIt blocks.\n\n### Options\n1. A\n2. B", 20))
BINDING = {"slug": "r", "project": {"labels": {"area": ["a"], "stream": [], "question": "question"}}}


def parent_issue(**changes):
    issue = dict(number=20, state="open", type={"name": "Feature"}, milestone={"title": "M"}, labels=[{"name": "a"}, {"name": "z"}])
    return dict(issue, **changes)


class QuestionSpecTests(unittest.TestCase):
    def test_a_report_without_headings_or_with_missing_parts_is_completed_with_plain_placeholder_lines(self):
        prose = "Which text does the page show? Please decide.\n\nA (recommended). One.\n**B.** Two."
        done = pq.complete_body(prose, 20, 5, "What does the page show?")
        sections = [line for line in done.splitlines() if line.startswith("### ")]
        self.assertEqual(sections, ["### " + name for name in ("Question", "Why it matters", "Options", "Synthetic example",
                                                                "What it blocks", "Earlier product-owner words", "Context")])
        self.assertIn("### Question\n\n" + prose, done)
        self.assertIn("### Why it matters\n\nNone was given", done)
        self.assertIn("### What it blocks\n\n#5", done)
        only = pq.complete_body("### Notes\n\nSomething.", 20, None, "A title")
        self.assertIn("### Question\n\nA title", only)
        self.assertTrue(only.rstrip().endswith("### Notes\n\nSomething."))
        self.assertEqual(pq.complete_body("", 20, None, "") .count("### "), 7)

    def test_the_parent_must_be_an_open_planning_issue_with_a_milestone(self):
        kind, spec = pq.question_spec(BINDING, REPORT, lambda args: parent_issue())
        self.assertEqual((kind, spec["labels"], spec["milestone"]), ("Feature", ["a", "question"], "M"))
        nolabel = {"slug": "r", "project": {}}
        self.assertEqual(pq.question_spec(nolabel, REPORT, lambda args: parent_issue())[1]["labels"], [])
        for changes, message in ((dict(state="closed"), "open Feature"), (dict(number=9), "open Feature"),
                                 (dict(type={"name": "Task"}), "open Feature"), (dict(type=None), "open Feature"),
                                 (dict(milestone=None), "requires a milestone")):
            with self.subTest(changes=changes), self.assertRaisesRegex(Refused, message):
                pq.question_spec(BINDING, REPORT, lambda args, c=changes: parent_issue(**c))


class PlacementCheckTests(unittest.TestCase):
    def test_the_registered_issue_writer_checks_placement_in_a_review_checkout(self):
        calls = []
        with tempfile.TemporaryDirectory() as root:
            @contextmanager
            def checkout(binding):
                yield {"root": root}
            def run(command, **kw):
                calls.append((command, kw, Path(command[3]).read_text()))
            spec = dict(REPORT, labels=["a", "b"], milestone="M")
            with patch.object(pq, "review_checkout", checkout), patch.object(pq, "registered_program", return_value="/w/new-issue"), \
                    patch.object(pq.subprocess, "run", run):
                pq.check_placement(BINDING, spec)
        command, kw, body = calls[0]
        self.assertEqual(command[:2], ["/w/new-issue", "--check-question-placement"])
        self.assertEqual(command[command.index("--parent") + 1], "20")
        self.assertEqual([command[i + 1] for i, v in enumerate(command) if v == "--label"], ["a", "b"])
        self.assertEqual((kw["cwd"], kw["check"], body), (Path(root), True, REPORT["body"]))


class OpenQuestionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "m"}
        self.cfg = dict(machine="m", witness=folder.name + "/head")
        digest = save_bytes(Path(folder.name) / "head.incidental-evidence", json.dumps(REPORT).encode())
        self.store.state["productQuestions"] = {"key": dict(status="pending", digest=digest)}
        self.rows = []
        self.read = lambda args: [self.rows] if "--paginate" in args else parent_issue()
        self.spec = dict(REPORT, labels=["a", "question"], milestone="M")
        self.id = hashlib.sha256(canonical([20, REPORT["title"], REPORT["body"]])).hexdigest()

    def open(self, proposal=None, **kw):
        kw.setdefault("prepare", Mock(return_value=(7, {})))
        kw.setdefault("send", Mock())
        kw.setdefault("placement", Mock())
        return pq.open_question(self.cfg, self.store, BINDING, "key", proposal or self.spec, lambda: True, read=self.read, **kw)

    def test_unauthenticated_or_altered_questions_and_unsettled_receipts_are_refused(self):
        with self.assertRaisesRegex(Refused, "authenticated report"):
            pq.open_question(self.cfg, self.store, BINDING, "other", self.spec, lambda: True, read=self.read)
        with self.assertRaisesRegex(Refused, "fields differ"):
            self.open(dict(self.spec, title="Changed"))
        marker = "<!-- process-question:tok -->\n\n"
        self.store.state["filedProductQuestions"] = {self.id: dict(token="tok", author=7)}
        # No issue carries the token yet. (Two that do are settled on the first: see the liveness strand case.)
        self.rows[:] = []
        with self.assertRaisesRegex(Refused, "unique hosted receipt"):
            self.open()
        self.store.state["filedProductQuestions"][self.id]["number"] = 99
        self.rows[:] = [dict(number=31, body=marker + "x", type={"name": "Question"}, user={"id": 7})]
        with self.assertRaisesRegex(Refused, "unique hosted receipt"):
            self.open()

    def test_a_hosted_receipt_without_a_recorded_number_is_adopted_and_conflicts_are_retried(self):
        marker = "<!-- process-question:tok -->\n\n"
        self.store.state["filedProductQuestions"] = {self.id: dict(token="tok", author=7)}
        self.rows[:] = [dict(number=31, body=marker + "x", type={"name": "Question"}, user={"id": 7})]
        send = Mock()
        real = self.store.append
        outcomes = [Conflict(), None]
        def flaky(base, state):
            error = outcomes.pop(0)
            if error:
                raise error
            return real(base, state)
        self.store.append = flaky
        record = self.open(send=send)
        self.assertEqual(record["number"], 31)
        self.assertEqual(self.store.state["filedProductQuestions"][self.id]["number"], 31)
        send.assert_not_called()
        self.assertEqual(self.open(send=send)["number"], 31)

    def test_reservation_changes_and_unreconciled_journals_are_refused(self):
        prepare = Mock(return_value=(7, {}))
        def drift(base, state):
            self.store.state = dict(state, epoch=state["epoch"] + 1)
            self.store.tip += 1
        self.store.append = drift
        with self.assertRaisesRegex(Refused, "reservation changed"):
            self.open(prepare=prepare)
        self.store.state.pop("filedProductQuestions")
        self.store.append = Mock(side_effect=Conflict())
        with self.assertRaises(Conflict):
            self.open(prepare=prepare)
        self.assertEqual(self.store.append.call_count, 8)

    def test_a_journal_that_moves_on_during_the_placement_check_still_takes_the_reservation(self):
        # Another writer appends whenever the slow check runs: a reservation read before the check would never land.
        real = self.store.append

        def busy(*_):
            self.store.state["busy"] = self.store.state.get("busy", 0) + 1
            self.store.tip += 1
        placement = Mock(side_effect=busy)

        def create(binding, parent, fields, body, kind):
            self.rows.append(dict(number=31, type=dict(name="Question"), user=dict(id=7), body=body))
        self.assertEqual(self.open(placement=placement, send=create)["number"], 31)
        self.assertEqual((placement.call_count, self.store.state["busy"]), (1, 1))


class AdvanceFilingTests(unittest.TestCase):
    def test_filed_questions_return_and_foreign_or_conflicted_receipts_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            store = MemoryStore()
            store.state["owner"] = {"machine": "m"}
            cfg = dict(machine="m", witness=folder + "/head")
            digest = save_bytes(Path(folder) / "head.incidental-evidence", json.dumps(REPORT).encode())
            store.state["productQuestions"] = {"k": dict(status="filed", digest=digest)}
            read = lambda args: parent_issue()
            write = Mock(return_value=5)
            pq.advance_question_filing(cfg, store, BINDING, "k", lambda: True, write, read=read)
            write.assert_not_called()
            store.state["productQuestions"]["k"]["status"] = "pending"
            ident = hashlib.sha256(canonical([20, REPORT["title"], REPORT["body"]])).hexdigest()
            with self.assertRaisesRegex(Refused, "different issue"):
                pq.advance_question_filing(cfg, store, BINDING, "k", lambda: True, write, read=read)
            store.state["filedProductQuestions"] = {ident: {"number": 5}}
            store.append = Mock(side_effect=Conflict())
            with self.assertRaises(Conflict):
                pq.advance_question_filing(cfg, store, BINDING, "k", lambda: True, write, read=read)
            self.assertEqual(store.append.call_count, 8)
            store.append = Mock(side_effect=MemoryStore.append.__get__(store))
            tip = store.tip
            store.state["productQuestions"]["k"]["status"] = "pending"
            pq.advance_question_filing(cfg, store, BINDING, "k", lambda: True, write, read=read)
            self.assertEqual(store.state["productQuestions"]["k"]["number"], 5)


if __name__ == "__main__":
    unittest.main()
