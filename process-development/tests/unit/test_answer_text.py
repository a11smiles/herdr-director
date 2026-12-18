"""An owner's answer is always read with the Question it answers, and a park caused by the missing text is undone."""
import unittest
from unittest.mock import patch

from kit.runtime import question_hold
from test_question_hold import asking

BODY = ("<!-- process-question:t -->\n\n### Question\n\nShould the build fail or warn?\n\n### Why it matters\n\nSymbols.\n\n"
        "### Options\n\n1. **Warn and skip**: the build finishes.\n   Consequence: local builds work.\n"
        "2. **Fail the build**: it stops.\n\nRecommended default: Warn and skip, because there is no pipeline.\n\n"
        "### Synthetic example\n\nSam.\n\n### What it blocks\n\n#7\n")
REPORT = dict(title="Fail or  warn?", body=BODY, parent=3)


class AnswerTextTests(unittest.TestCase):
    def test_the_answer_carries_the_question_its_options_the_named_option_and_the_owners_words(self):
        text = question_hold.full_answer("Lead in. ", 550, REPORT, "Option 1")
        for part in ("Lead in.\n\nQuestion #550 as filed: Fail or warn?", "Question:\nShould the build fail or warn?", "Why it matters:\nSymbols.",
                     "1. **Warn and skip**: the build finishes.", "2. **Fail the build**: it stops.",
                     "Recommended default (not chosen unless the owner's words below say so): Warn and skip",
                     "The owner's words name option 1. As filed, option 1 is: **Warn and skip**: the build finishes. Consequence: local builds work.",
                     "The owner's words, verbatim: Option 1"):
            self.assertIn(part, text)
        self.assertNotIn("Synthetic example", text)
        options = dict(question_hold.question_sections(BODY))["Options"]
        self.assertEqual(question_hold.named_option(options, "2. Because every build needs symbols")[0], 2)
        for words in ("Warn, but log it loudly", "Option 7", "Take the second one"):
            self.assertIsNone(question_hold.named_option(options, words))
        self.assertNotIn("names option", question_hold.full_answer("L", 550, REPORT, "Warn, but log it loudly"))

    def test_only_an_answer_instruction_of_a_recorded_question_gains_its_question(self):
        state = asking()
        state["productQuestions"]["q"].update(applied=True, answer="d" * 64)
        stored = dict(id="d" * 64, scope=dict(issue=7, action="question-answer"), instruction="Lead in. The owner's words: Option 2")
        with patch("kit.runtime.product_questions.report_for", lambda cfg, row: REPORT):
            told = question_hold.with_question({}, state, stored)
            self.assertTrue(told["instruction"].endswith("The owner's words, verbatim: Option 2"))
            self.assertIn("As filed, option 2 is: **Fail the build**: it stops.", told["instruction"])
            for other in (dict(stored, id="e" * 64), dict(stored, scope="project"), dict(id="x", instruction="no scope"),
                          dict(stored, scope=dict(issue=7, action="qa"))):
                self.assertIs(question_hold.with_question({}, state, other), other)
        with patch("kit.runtime.product_questions.report_for", side_effect=OSError("gone")):
            self.assertIs(question_hold.with_question({}, state, stored), stored)

    def test_a_park_caused_by_the_missing_text_is_undone_once_and_the_turn_is_not_counted(self):
        state = asking(stage="owner-decision")
        task = state["tasks"]["7"]
        task.update(active=None, ownerDecision=dict(stage="qa", resume="qa", receipt="q1", reason="x", ask=True, at=40, question="k"))
        state["productQuestions"]["q"].update(applied=True, answer="d" * 64, appliedAt=20)
        state["actions"]["c1"].update(status="settled", disposition="approved", settledAt=25)
        state["actions"]["q1"] = dict(id="q1", issue=7, stage="qa", ordinal=1, status="settled", epoch=1, disposition="referred-to-owner",
                                      reservedAt=30, settledAt=40)
        state["stages"]["7/qa"] = ["q1"]
        state["actions"]["lead"].update(status="settled", disposition="owner-decision")
        self.assertEqual(list(question_hold.untold(state)), ["q"])
        self.assertTrue(question_hold.retell(state, "q", 50))
        self.assertEqual((task["stage"], task["ownerReopened"], task["ownerTurns"], "ownerDecision" in task, "slotWait" in task),
                         ("qa", ["q1"], dict(qa=1), False, False))
        self.assertEqual((state["actions"]["lead"]["disposition"], state["actions"]["q1"]["retold"], state["productQuestions"]["q"]["fullTextAt"]),
                         ("interrupted", True, 50))
        state["actions"]["q2"] = dict(id="q2", issue=7, stage="qa", ordinal=2, status="acknowledged", epoch=1, reservedAt=60)
        state["stages"]["7/qa"].append("q2")
        self.assertTrue(question_hold.retell(state, "q", 70))
        self.assertEqual((question_hold.untold(state), task["stage"]), ({}, "qa"))
        later = asking(stage="owner-decision")
        later["tasks"]["7"].update(active=None, ownerDecision=dict(stage="qa", resume="qa", receipt="c1", reason="x", ask=True, at=40))
        later["productQuestions"]["q"].update(applied=True, answer="d" * 64, appliedAt=20, fullTextAt=30)
        later["actions"]["c1"].update(status="settled", disposition="referred-to-owner", reservedAt=35, settledAt=40)
        question_hold.retell(later, "q", 50)
        self.assertEqual((later["tasks"]["7"]["stage"], list(question_hold.untold(later))), ("owner-decision", []))
        racing = asking(stage="qa")
        racing["tasks"]["7"]["active"] = None
        racing["productQuestions"]["q"].update(applied=True, answer="d" * 64, appliedAt=20, fullTextAt=30)
        racing["actions"]["c1"].update(status="settled", disposition="referred-to-owner", reservedAt=25, settledAt=40)
        question_hold.retell(racing, "q", 50)
        self.assertEqual(list(question_hold.untold(racing)), ["q"])


if __name__ == "__main__":
    unittest.main()
