"""Only the same unreadable answer, three times running, is held; unreadable answers that differ are an outage.

The failure of a case carries its kind and boundary and never the provider's text, so three unreadable answers of any
content looked the same. The failure now carries a digest of what the provider answered (the text the kit keeps beside the
case), and the hold needs the same digest three times running. Answers that differ are asked again with the growing wait,
and the defect is named once after six."""
import runtime_loaded  # noqa: F401
import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from kit.runtime.governor import invocation_failure
from test_comment_rounds import BINDING
from test_governor_outage_bound import OutageFixture


def unreadable(*answers):
    try:
        json.loads("{")
    except json.JSONDecodeError as error:
        error.answers = list(answers)
        return error


class UnreadableAnswerDigestTests(unittest.TestCase):
    def test_answers_with_different_content_leave_different_failures_and_the_same_content_the_same_failure(self):
        self.assertNotEqual(invocation_failure(unreadable("one")), invocation_failure(unreadable("two")))
        self.assertEqual(invocation_failure(unreadable("one")), invocation_failure(unreadable("one")))

    def test_the_failure_keeps_a_digest_and_never_the_text_of_the_answer(self):
        failure = invocation_failure(unreadable("PRIVATE answer"))
        self.assertNotIn("PRIVATE", json.dumps(failure))
        self.assertEqual(failure["kind"], "invalid-response")


class UnreadableAnswerRunTests(OutageFixture):
    def run_answers(self, texts, passes):
        """The real case settles each ask; the provider's answer is unreadable, with the next of `texts` as its content."""
        self.start()
        asked, log = [], io.StringIO()

        def evaluate(packet):
            asked.append(1)
            raise unreadable(texts[(len(asked) - 1) % len(texts)])

        with patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), redirect_stderr(log):
            for turn in range(passes):
                _, state = self.store.read()
                if "gateDecision" not in state["tasks"]["1"] or state["tasks"]["1"]["stage"] != "adjudicate-delivery-gate":
                    break
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), evaluate, clock=lambda turn=turn: 10 ** 6 + 10 ** 5 * turn,
                                    binding=lambda cfg: BINDING)
        return len(asked), log.getvalue()

    def test_the_same_content_three_times_running_holds_the_gate(self):
        asked, _ = self.run_answers(["same"], 40)
        self.assertEqual(asked, 3)
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")

    def test_three_unreadable_answers_with_different_content_are_an_outage_asked_again_and_named_once_after_six(self):
        asked, log = self.run_answers(["one", "two", "three", "four", "five", "six", "seven", "eight"], 8)
        self.assertEqual(asked, 8)
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertEqual(log.count("process defect"), 1, log)


if __name__ == "__main__":
    unittest.main()
