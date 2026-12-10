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
