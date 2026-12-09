import unittest

from kit.runtime.planning_questions import queued_routes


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
