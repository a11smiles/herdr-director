"""The plan-limit handoff writes status through the registered writer and reads native review text."""
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import plan_limit
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes


class NativeStatusTests(unittest.TestCase):
    def test_status_is_written_by_the_registered_writer_after_the_fence_and_failures_refuse(self):
        events = []
        with tempfile.TemporaryDirectory() as root:
            @contextmanager
            def checkout(binding):
                yield {"root": root}
            def run(command, **kw):
                events.append(("run", command, kw))
                return type("R", (), {"returncode": events[-1][2].get("rc", 0)})()
            with patch.object(plan_limit, "review_checkout", checkout), \
                    patch("kit.runtime.config.registered_program", return_value="/w/set-status"), \
                    patch.object(plan_limit.subprocess, "run", run):
                plan_limit.native_status({}, 5, "Needs Review", lambda: events.append(("fence",)))
                self.assertEqual([e[0] for e in events], ["fence", "run"])
                self.assertEqual(events[1][1], ["/w/set-status", "5", "Needs Review"])
                self.assertEqual(events[1][2]["env"]["PROCESS_PROJECT_ROOT"], str(Path(root).resolve()))
                with patch.object(plan_limit.subprocess, "run", return_value=type("R", (), {"returncode": 1})()), \
                        self.assertRaisesRegex(Refused, "native status readback"):
                    plan_limit.native_status({}, 5, "Needs Review", lambda: None)


class NativeFeedbackTests(unittest.TestCase):
    def test_native_assessments_supply_the_feedback_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"witness": tmp + "/head"}
            digest = save_bytes(Path(tmp) / "head.native-reviews", json.dumps({"text": "Native finding"}).encode())
            self.assertEqual(plan_limit.feedback(cfg, {"nativeAssessment": digest}), "Native finding")


if __name__ == "__main__":
    unittest.main()


class StoppedPlanTests(unittest.TestCase):
    def test_only_an_unapproved_plan_stage_task_with_five_consumed_turns_and_a_rejection_has_stopped(self):
        def state(**changes):
            history=dict(initial="a"*64,completed=[c*64 for c in "abcde"],turns=5,
                         latest=dict(result="rejected",candidate="e"*64,feedback="Fix it."))
            history.update(changes.pop("history",{}))
            return dict(dict(planHistory={"5":history},tasks={"5":dict(stage="plan")},stages={},actions={}),**changes)
        self.assertEqual(plan_limit.stopped(state(),5)["turnsUsed"],5)
        self.assertEqual(plan_limit.stopped(state(tasks={}),5)["turnsUsed"],5)
        self.assertEqual(plan_limit.stopped(state(tasks={"5":dict(stage="owner-decision")}),5)["turnsUsed"],5)
        for label,candidate in (("landed",state(landedTasks={"5":True})),
                                ("too few turns",state(history=dict(turns=4,completed=[c*64 for c in "abcd"]))),
                                ("latest approved",state(history=dict(latest=dict(result="approved",candidate="e"*64)))),
                                ("approved plan",state(tasks={"5":dict(stage="plan",approvedPlan="p")})),
                                ("a turn of the Task is out",state(tasks={"5":dict(stage="plan",active="review")})),
                                ("its owner added a turn",state(tasks={"5":dict(stage="plan",ownerTurns=dict(plan=1))})),
                                ("later stage",state(tasks={"5":dict(stage="development")}))):
            with self.subTest(label):
                self.assertIsNone(plan_limit.stopped(candidate,5))
