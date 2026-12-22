"""An answer of the Governor with no content in it is what a provider outage looks like: it is asked again with the growing
wait, whatever its count, and never held as a deterministic fault. Only the same non-empty unreadable text three times
running is held. Driven through the real case (decide_case) with an evaluate that fails the way a provider does."""
import runtime_loaded  # noqa: F401
import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from test_comment_rounds import BINDING
from test_governor_outage_bound import OutageFixture


class EmptyAnswerTests(OutageFixture):
    def ask(self, answers, passes=40):
        self.start()
        asked = []

        def evaluate(packet):
            asked.append(1)
            error = json.JSONDecodeError("not json", "", 0)
            error.answers = answers
            raise error

        log = io.StringIO()
        with patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), redirect_stderr(log):
            for turn in range(passes):
                _, state = self.store.read()
                if "gateDecision" not in state["tasks"]["1"] or state["tasks"]["1"]["stage"] != "adjudicate-delivery-gate":
                    break
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), evaluate, clock=lambda turn=turn: 10 ** 6 + 10 ** 5 * turn,
                                    binding=lambda cfg: BINDING)
        return len(asked), self.task["stage"], log.getvalue()

    def test_an_answer_with_no_content_is_an_outage_asked_again_and_never_held(self):
        for name, answers in (("empty", [""]), ("blank", ["  \n\t"]), ("none", None), ("no answers kept", [])):
            with self.subTest(name):
                self.setUp()   # a fresh Task for each shape of answer
                asked, stage, _ = self.ask(answers)
                self.assertEqual(asked, 40)
                self.assertEqual(stage, "adjudicate-delivery-gate")

    def test_the_same_non_empty_unreadable_text_three_times_running_is_still_held(self):
        asked, stage, _ = self.ask(["the provider said something no one can read"])
        self.assertEqual(asked, 3)
        self.assertNotEqual(stage, "adjudicate-delivery-gate")
