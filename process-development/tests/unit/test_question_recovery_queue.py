import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.planning_questions import queued_routes, record_routes
from test_effects import MemoryStore


class QuestionRecoveryQueueTests(unittest.TestCase):
    def test_shared_backlog_question_names_one_owner_and_both_current_requirements(self):
        route = dict(issue=47, role="owner", next="answer-backlog-question", owner="project-owner")
        state = dict(stages={"20/requirement-review":["a"], "11/requirement-review":["b"]},
                     planningQuestions={"20":dict(receipt="a", routes=[route]), "11":dict(receipt="b", routes=[route])})
        self.assertEqual(queued_routes(state), [dict(route, subjects=[11, 20])])

    def test_restart_omits_question_superseded_by_a_new_requirement_assessment(self):
        state = dict(stages={"11/requirement-review":["old", "replacement"]},
                     planningQuestions={"11":dict(receipt="old", routes=[dict(issue=47, role="owner", next="answer")])})
        self.assertEqual(queued_routes(state), [])


class QuestionRouteAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "local"}
        self.store.state["stages"]["11/requirement-review"] = ["assessment"]
        self.action = dict(status="settled", disposition="approved", assessment="evidence")
        self.store.state["actions"]["assessment"] = self.action
        self.route = dict(issue=47, role="product-owner", next="record-answer-on-backlog-question")

    def record(self, route):
        record_routes({"machine": "local"}, self.store, {"slug": "r"}, lambda: True,
                      11, "assessment", [route])

    def test_undelivered_assessment_cannot_assign_a_backlog_question(self):
        self.action["status"] = "reserved"
        with self.assertRaisesRegex(Refused, "current signed coverage assessment"):
            self.record(self.route)
        self.assertEqual(self.store.tip, 0)

    def test_same_assessment_cannot_redirect_an_existing_owner_question(self):
        self.record(self.route)
        with self.assertRaisesRegex(Refused, "cannot change its recorded Question route"):
            self.record(dict(self.route, role="developer"))
        self.assertEqual(self.store.tip, 1)
        self.assertEqual(queued_routes(self.store.state), [dict(self.route, subjects=[11])])
