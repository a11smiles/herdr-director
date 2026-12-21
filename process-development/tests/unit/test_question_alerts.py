"""Every open product Question that waits for the owner reaches him as exactly one Alert, and his answer is recorded on it."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import alerts, owner_stop, question_alerts
from kit.runtime.authority import canonical
from kit.runtime.plans import read_plan
from test_effects import MemoryStore

SLUG = "o/r"
BODY = ("### Question\nShould the pricing page show timed sets?\n\n### Why it matters\nIt changes the site.\n\n"
        "### Options\n1. Keep timed sets.\n2. Remove timed sets.\n\nRecommended default: none.\n")


class Tracker:
    """A tracker with Questions in a status and comments, answering the process's reads and writes."""

    def __init__(self):
        self.status = {}
        self.issues = {}
        self.comments = {}
        self.posts = []

    def add(self, number, title="Timed sets?", body=BODY, status="Asked", state="open", thread=()):
        self.issues[number] = dict(number=number, title=title, body=body, state=state, type=dict(name="Question"))
        self.status[number] = status
        self.comments[number] = [dict(id=100 + i, user=dict(login=login), body=text, created_at="2026-12-01", updated_at="2026-12-01",
                                      issue_url=f"https://api.github.com/repos/{SLUG}/issues/{number}")
                                 for i, (login, text) in enumerate(thread)]

    def read(self, argv, **kw):
        path = argv[-1]
        if "--method" in argv:
            path = argv[argv.index("--method") + 2]
            number = int(path.split("/")[4])
            body = argv[-1][len("body="):]
            self.comments[number].append(dict(id=900 + len(self.posts), user=dict(login="po"), body=body, created_at="2026-12-02",
                                              updated_at="2026-12-02", issue_url=f"https://api.github.com/repos/{SLUG}/issues/{number}"))
            self.posts.append((number, body))
            return {}
        if "--slurp" in argv:
            return [self.comments[int(path.split("/")[4])]]
        if path.endswith("/user"):
            return dict(login="po")
        return self.issues[int(path.rsplit("/", 1)[1])]

    def queue(self, binding, status, read=None):
        return dict(items=[dict(issue=n) for n, s in sorted(self.status.items()) if s == status])

    def write(self, binding, number, status):
        self.status[number] = status


class QuestionAlertTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.witness = Path(temp.name) / "head"
        self.cfg = dict(project="r", machine="m", witness=str(self.witness), worktree="/project", installedHerdr="/herdr")
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="director"))
        self.binding = dict(slug=SLUG, project=dict(productOwnerLogin="po"))
        self.tracker = Tracker()

    def sweep(self):
        _, state = self.store.read()
        return question_alerts.sweep_once(self.cfg, self.store, state, self.binding, lambda: True, read=self.tracker.read,
                                          queue=self.tracker.queue, write=self.tracker.write)

    def rows(self):
        return self.store.state["questions"]

    def test_each_asked_question_gets_one_alert_with_its_title_text_and_options(self):
        self.tracker.add(123)
        self.tracker.add(456, title="Oxford comma?")
        self.tracker.add(789, status="Todo")
        self.sweep()
        self.sweep()
        self.assertEqual(sorted(row["issue"] for row in self.rows().values()), [123, 456])
        row = next(row for row in self.rows().values() if row["issue"] == 123)
        details = json.loads(read_plan(self.witness.with_suffix(".alerts"), row["details"]))
        self.assertEqual(details["options"], ["Keep timed sets.", "Remove timed sets."])
        key = next(key for key, found in self.rows().items() if found is row)
        run = Mock(return_value=Mock(stdout=json.dumps(dict(address="a1")), returncode=0))
        with patch.object(alerts, "ask", return_value=["hc"]) as ask, patch.object(alerts, "launched"), \
                patch.object(alerts, "find_launch", return_value=None):
            alerts.advance_question(self.cfg, self.store, key, run)
        title, text = ask.call_args.args[3:5]
        self.assertEqual(title, "Timed sets?")
        self.assertIn("Should the pricing page show timed sets?", text)
        self.assertIn("Remove timed sets.", text)
        self.assertEqual(ask.call_args.args[5], ["Keep timed sets.", "Remove timed sets."])

    def test_an_answered_closed_or_moved_question_has_its_alert_withdrawn_and_a_follow_up_asks_again(self):
        self.tracker.add(123)
        self.tracker.add(456)
        self.sweep()
        first = {row["issue"]: key for key, row in self.rows().items()}
        self.tracker.comments[123].append(dict(id=300, user=dict(login="po"), body="Keep them.", created_at="x", updated_at="x",
                                               issue_url=f"https://api.github.com/repos/{SLUG}/issues/123"))
        self.tracker.status[456] = "Answered"
        self.sweep()
        self.assertTrue(self.rows()[first[123]]["withdrawn"] and self.rows()[first[456]]["withdrawn"])
        run = Mock(return_value=Mock(stdout="", returncode=0))
        self.assertEqual(alerts.advance_question(self.cfg, self.store, first[123], run)["state"], "superseded")
        run.assert_not_called()
        # the process asked a follow-up and the Question is Asked again: it is a new asking, with a new Alert
        self.tracker.status[456] = "Asked"
        self.tracker.comments[456].append(dict(id=400, user=dict(login="po"), body="<!-- process-question-review:a -->\nWhich?",
                                               created_at="x", updated_at="x", issue_url=f"https://api.github.com/repos/{SLUG}/issues/456"))
        self.sweep()
        self.assertEqual(sorted(row["issue"] for row in self.rows().values()), [123, 456, 456])

    def test_the_owners_answer_is_written_on_the_question_once_and_it_is_the_questions_answer_whatever_the_board_says(self):
        self.tracker.add(123)
        self.sweep()
        key, row = next(iter(self.rows().items()))
        row.update(state="answered", answer=alerts.save_bytes(self.witness.with_suffix(".alerts"), b"Remove timed sets."))
        self.sweep()
        self.sweep()
        self.assertEqual(len(self.tracker.posts), 1)
        self.assertTrue(self.tracker.posts[0][1].startswith("Remove timed sets."))
        self.assertEqual(self.tracker.status[123], "Asked")           # the status program never sets Answered: none is written
        self.assertTrue(self.rows()[key]["recorded"])
        from kit.runtime.question_sweep import answered_board
        board = answered_board(self.binding, "Answered", read=self.tracker.read, queue=self.tracker.queue)
        self.assertEqual([item["issue"] for item in board["items"]], [123])
        # a follow-up the process asked after it is a new asking: the Question is no longer answered
        self.tracker.comments[123].append(dict(id=950, user=dict(login="po"), body="<!-- process-question-review:a -->\nWhich?",
                                               created_at="x", updated_at="x", issue_url=f"https://api.github.com/repos/{SLUG}/issues/123"))
        self.assertEqual(answered_board(self.binding, "Answered", read=self.tracker.read, queue=self.tracker.queue)["items"], [])
        # a binding that cannot read the thread falls back to the board's own Answered Questions and raises nothing
        self.tracker.comments[123].pop()
        bare = dict(slug=SLUG, project=dict())
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(answered_board(bare, "Answered", read=self.tracker.read, queue=self.tracker.queue)["items"], [])
        self.assertIn("Owner Alert answers not read this pass", said.getvalue())

    def test_an_answer_the_owner_writes_on_the_question_himself_is_assessed_like_one_from_an_alert(self):
        from kit.runtime.question_sweep import answered_board
        self.tracker.add(123)
        self.tracker.comments[123].append(dict(id=300, user=dict(login="po"), body="Keep them.", created_at="x", updated_at="x",
                                               issue_url=f"https://api.github.com/repos/{SLUG}/issues/123"))
        board = answered_board(self.binding, "Answered", read=self.tracker.read, queue=self.tracker.queue)
        self.assertEqual([(row["issue"], row["ownerAnswer"]) for row in board["items"]], [(123, 300)])

    def test_an_answer_that_cannot_be_written_never_stops_the_other_questions_or_the_withdrawals_and_is_tried_again_later(self):
        self.tracker.add(123)
        self.tracker.add(456)
        self.tracker.add(789)
        self.sweep()
        keys = {row["issue"]: key for key, row in self.rows().items()}
        for number in (123, 456):
            self.rows()[keys[number]].update(state="answered", answer=alerts.save_bytes(self.witness.with_suffix(".alerts"), b"Yes."))
        self.tracker.issues[789]["state"] = "closed"             # closed as a duplicate: asked of nobody now
        failing = {123}
        def read(argv, **kw):
            if "--method" in argv and int(argv[argv.index("--method") + 2].split("/")[4]) in failing:
                raise OSError("GitHub did not answer")
            return self.tracker.read(argv, **kw)
        said, memory, now = io.StringIO(), {}, [1000]
        _, state = self.store.read()
        with contextlib.redirect_stderr(said):
            for moment in (1000, 1010, 1100):
                now[0] = moment
                question_alerts.sweep_once(self.cfg, self.store, self.store.read()[1], self.binding, lambda: True, read=read,
                                           queue=self.tracker.queue, memory=memory)
        self.assertTrue(self.rows()[keys[456]]["recorded"] and not self.rows()[keys[123]].get("recorded"))
        self.assertTrue(self.rows()[keys[789]]["withdrawn"])
        self.assertEqual(said.getvalue().count("Question #123 Alert answer pending"), 1)
        failing.clear()
        memory[keys[123]] = (1, 0, memory[keys[123]][2])
        question_alerts.sweep_once(self.cfg, self.store, self.store.read()[1], self.binding, lambda: True, read=read,
                                   queue=self.tracker.queue, memory=memory)
        self.assertTrue(self.rows()[keys[123]]["recorded"])

    def test_a_task_parked_on_a_question_points_at_its_alert_and_raises_none_of_its_own(self):
        self.tracker.add(123)
        self.sweep()
        _, state = self.store.read()
        with patch.object(question_alerts, "query", self.tracker.read), patch.object(question_alerts, "status_queue", self.tracker.queue), \
                patch("kit.runtime.config.project_binding", return_value=self.binding):
            key = owner_stop.question(self.cfg, self.store, state, 456, dict(criteria=[]), dict(waitsOn=[123], receipt="r1", reason="x"))
        self.assertEqual(key, next(iter(self.rows())))
        self.assertEqual(len(self.rows()), 1)

    def test_a_pointer_alert_of_a_parked_task_is_withdrawn_when_its_question_has_its_own(self):
        self.tracker.add(123)
        details = dict(issue=456, action="owner-stop/r1", criteria=[], options=["noted"], evidence='Task #456 waits on Question #123 "x" u.',
                       reason="held")
        pointer = "p" * 64
        self.store.state.setdefault("questions", {})[pointer] = dict(
            issue=456, state="pending", action="owner-stop/r1",
            details=alerts.save_bytes(self.witness.with_suffix(".alerts"), canonical(details)))
        self.sweep()
        self.assertTrue(self.rows()[pointer]["withdrawn"])
        self.assertEqual(len([r for r in self.rows().values() if not r.get("withdrawn")]), 1)


class AssessmentShapeTests(unittest.TestCase):
    def test_a_route_that_is_not_a_string_is_refused_not_raised(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.question_sweep import verify_answer
        packet = dict(issue=5, answer=dict(id=9, body="yes"))
        for route in (["resolve"], {"a": 1}, 3, None):
            with self.subTest(route=route), self.assertRaisesRegex(Refused, "route must be resolve or follow-up"):
                verify_answer(packet, dict(issue=5), dict(issue=5, answer=9, route=route, text="t", evidence="yes"), "approved")
