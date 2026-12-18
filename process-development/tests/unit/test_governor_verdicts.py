"""Reading a Governor provider transcript into exactly one measured, tool-free decision."""
import json
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.governor import (decision_fields, governor_target, provider_answer, provider_verdict, read_verdict,
                                  record_session_hint)

DECISION = dict(choice="a", criterion="AC1", nextActor="developer", closure="done", indeterminate=False,
                decidingEvidence="facts")
IMPACT = dict(DECISION, impact="low", impactEvidence="facts")


def lines(*events):
    return "\n".join(json.dumps(event) for event in events)


def codex(*items, tokens=5, **extra):
    events = [dict(type="thread.started"), dict(type="turn.started")]
    events += [dict(type="item.completed", item=item) for item in items]
    events.append(dict(type="turn.completed", usage=dict(output_tokens=tokens)))
    return lines(*events, *([extra] if extra else []))


def answer(decision=DECISION):
    return dict(type="agent_message", text=json.dumps(decision))


class ReadVerdictTests(unittest.TestCase):
    def test_a_codex_transcript_yields_its_single_decision_and_nothing_else(self):
        self.assertEqual(read_verdict(codex(answer())), DECISION)
        self.assertEqual(read_verdict(codex(dict(type="reasoning"), answer(IMPACT)), classify=True), IMPACT)
        self.assertEqual(read_verdict(codex(answer(dict(free="form"))), native=True), dict(free="form"))
        started = lines(dict(type="item.started", item=dict(type="reasoning")),
                        dict(type="item.completed", item=answer()),
                        dict(type="turn.completed", usage=dict(output_tokens=1)))
        self.assertEqual(read_verdict(started), DECISION)

    def test_tool_use_empty_inference_extra_answers_or_unknown_events_are_refused(self):
        refusals = (
            ("outside the supplied evidence", codex(dict(type="command_execution"), answer())),
            ("no governor inference", codex(answer(), tokens=0)),
            ("did not complete cleanly", codex(answer(), type="error")),
            ("one measured decision", codex()),
            ("one measured decision", codex(answer(), answer())),
            ("one measured decision", codex(answer()) + "\n" + lines(dict(type="turn.completed",
                                                                         usage=dict(output_tokens=1)))),
        )
        for message, transcript in refusals:
            with self.subTest(message=message), self.assertRaisesRegex(Refused, message):
                read_verdict(transcript)

    def test_answers_must_have_exactly_the_decision_fields_for_their_classification(self):
        self.assertEqual(decision_fields(json.dumps(IMPACT), True), IMPACT)
        for text, classify in ((json.dumps(DECISION), True), (json.dumps(IMPACT), False), ("[]", False),
                               (json.dumps(dict(DECISION, extra=1)), False)):
            with self.subTest(text=text, classify=classify), self.assertRaisesRegex(Refused, "answer shape"):
                decision_fields(text, classify)


class ProviderVerdictTests(unittest.TestCase):
    def claude(self, **changes):
        message = dict(model="m", content=[dict(type="text", text=json.dumps(DECISION))])
        result = dict(type="result", is_error=False, num_turns=1, usage=dict(output_tokens=3))
        return [dict(type="system"), dict(type="assistant", message=dict(message, **changes.pop("message", {}))),
                dict(result, **changes)]

    def copilot(self, **message):
        turn = dict(model="m", content=json.dumps(DECISION), phase="final_answer", toolRequests=[])
        return [dict(type="assistant.turn_start"), dict(type="assistant.message", data=dict(turn, **message)),
                dict(type="assistant.turn_end"), dict(type="result", exitCode=0, usage=dict(totalApiDurationMs=2))]

    def verdict(self, harness, events, **kwargs):
        return provider_verdict(lines(*events), dict(harness=harness, model="m"), False, **kwargs)

    def test_each_provider_must_report_one_completed_assigned_model_turn(self):
        self.assertEqual(self.verdict("claude", self.claude()), DECISION)
        self.assertEqual(self.verdict("copilot", self.copilot()), DECISION)
        self.assertEqual(self.verdict("copilot", self.copilot(content='{"free":1}'), native=True), dict(free=1))
        thinking = self.claude()
        thinking[1]["message"]["content"].insert(0, dict(type="thinking"))
        self.assertEqual(self.verdict("claude", thinking), DECISION)
        fenced = self.claude(message=dict(content=[dict(type="text", text="```json\n" + json.dumps(DECISION, indent=1) + "\n```\n")]))
        self.assertEqual(self.verdict("claude", fenced), DECISION)
        refusals = (
            ("Invalid Governor provider event".lower(), "claude", ["x"]),
            ("invalid governor provider event", "claude", [dict(type=1)]),
            ("missing completed", "claude", self.claude()[:2]),
            ("missing completed", "claude", self.claude() + [dict(type="result")]),
            ("lacks one measured", "claude", self.claude(is_error=True)),
            ("lacks one measured", "claude", self.claude(message=dict(model="other"))),
            ("lacks one measured", "claude", self.claude(message=dict(content="text"))),
            ("used a tool", "claude", self.claude(message=dict(content=[dict(type="tool_use")]))),
            ("single answer", "claude", self.claude(message=dict(content=[dict(type="thinking")]))),
            ("tool-free", "copilot", self.copilot(model="other")),
            ("single answer", "copilot", self.copilot(phase="commentary")),
        )
        for message, harness, events in refusals:
            with self.subTest(message=message, events=events), self.assertRaisesRegex(Refused, "(?i)" + message):
                self.verdict(harness, events)


class ProviderAnswerTests(unittest.TestCase):
    def test_the_assigned_harness_runs_read_only_and_unregistered_harnesses_never_run(self):
        self.assertEqual(governor_target({}), dict(harness="codex", model="gpt-6.2-astra"))
        self.assertEqual(governor_target(dict(targets=dict(governor=dict(harness="claude", model="x")))),
                         dict(harness="claude", model="x"))
        run = Mock(return_value=Mock(stdout=codex(answer(dict(free="form")))))
        with tempfile.TemporaryDirectory() as cwd:
            observed = provider_answer(cwd, dict(harness="codex", model="m"), "prompt", dict(type="object"),
                                       run=run, native=True)
            with self.assertRaisesRegex(Refused, "unregistered Governor harness"):
                provider_answer(cwd, dict(harness="vim", model="m"), "prompt", {}, run=run)
        self.assertEqual(observed, dict(free="form"))
        argv = run.call_args.args[0]
        self.assertEqual((argv[:3], argv[argv.index("--sandbox") + 1], run.call_args.kwargs["input"]),
                         (["codex", "--no-daemon", "exec"], "read-only", "prompt"))
        run.assert_called_once()

    def test_session_hints_ignore_unparseable_lines_and_non_object_events(self):
        for transcript in (None, b"\xff not json\n[1]\n7", "", lines(dict(type="thread.started", thread_id=3))):
            with self.subTest(transcript=transcript):
                self.assertIsNone(record_session_hint(transcript, "codex"))
