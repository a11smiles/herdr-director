"""A pass over the stage keys that mixes Requirements and Tasks starts the Requirement's correction."""
import io
import unittest
from unittest import mock

from kit.runtime import requirement_drive as drive
from test_effects import MemoryStore

BINDING = dict(project=dict(tracker=dict(requirementCoverage=True)))


class MixedKeyTests(unittest.TestCase):
    """Live shape: Task numbers share the `requirement-review` stage name (their text turns), and their packets have no `context`."""
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(
            stages={"13/requirement-review": ["task-turn"], "140/requirement-review": ["req-review"]},
            actions={"task-turn": dict(stage="requirement-review", planningSubject="text", status="settled"),
                     "bad": dict(stage="requirement-review", status="settled"),
                     "req-review": dict(stage="requirement-review", status="settled")},
            requirementCorrections={})

    def standing(self, cfg, state, number):
        if number == 13:
            raise KeyError("context")
        if number == 15:
            raise ValueError("packet unreadable")
        return dict(tasks=[dict(number=7, state="open", criteria=["c"])]), dict(ready=False, next="correct-requirement")

    def run_pass(self, memory):
        out, started = io.StringIO(), []
        with mock.patch("kit.runtime.requirement_correction.standing", self.standing), \
                mock.patch("kit.runtime.requirement_correction.unstarted_tasks", lambda st, ctx: [7]), \
                mock.patch("kit.runtime.requirement_correction.unheld", lambda *a: False):
            done = drive.drive({}, self.store, BINDING, lambda: True, None, memory=memory, clock=lambda: 1000, out=out,
                               review=lambda *a: dict(issue=a[3], requirement=140, ready=False, next="correct-requirement"),
                               step=lambda cfg, store, binding, requirement, anchor, enabled, capacity: started.append((requirement, anchor)))
        return done, started, out.getvalue()

    def test_a_task_key_before_a_requirement_does_not_stop_its_correction_from_starting(self):
        done, started, said = self.run_pass({})
        self.assertEqual((started, done), ([(140, 7)], [140]))
        self.assertNotIn("not read", said)

    def test_one_unreadable_requirement_packet_is_named_and_the_others_still_start(self):
        self.store.state["stages"]["15/requirement-review"] = ["bad"]
        with mock.patch("sys.stderr", io.StringIO()) as err:
            done, started, _ = self.run_pass({})
        self.assertEqual((started, done), ([(140, 7)], [140]))
        self.assertIn("Requirement #15 review not read for its correction", err.getvalue())

    def test_a_requirement_run_once_is_not_run_again_until_its_review_turn_changes(self):
        memory = {}
        self.run_pass(memory)
        _, started, _ = self.run_pass({k: v for k, v in memory.items() if not isinstance(k, int)})
        self.assertEqual(started, [], "nothing it reads changed")
        self.store.state["stages"]["140/requirement-review"].append("next")
        _, started, _ = self.run_pass({k: v for k, v in memory.items() if not isinstance(k, int)})
        self.assertEqual(started, [(140, 7)])
