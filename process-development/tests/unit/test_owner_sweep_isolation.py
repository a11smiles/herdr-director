import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import owner_stop


class OwnerSweepIsolationTests(unittest.TestCase):
    def test_a_failing_step_never_stops_the_steps_after_it(self):
        store = Mock()
        store.read.return_value = (None, {"project": "p", "owner": {"machine": "m"}})
        owners = owner_stop.OwnerStops({"machine": "m", "worktree": "w"}, store, lambda: True)
        called = []
        def fake(name, error=None):
            def run(*args, **options):
                called.append(name)
                if error:
                    raise error
            return run
        with patch("kit.runtime.config.project_binding", return_value={"slug": "p"}), \
                patch.object(owner_stop, "advance", fake("advance", AttributeError("get"))), \
                patch("kit.runtime.review_wait.sweep", fake("review_wait", KeyError("x"))), \
                patch("kit.runtime.refused_handoff.sweep", fake("refused")), \
                patch("kit.runtime.referral.reopen", fake("referral")), \
                patch("kit.runtime.scope_amendment.sweep", fake("drafts")), \
                patch("kit.runtime.operational.tell_verified", fake("tell")), redirect_stderr(io.StringIO()):
            owners.sweep()
        self.assertEqual(called, ["advance", "review_wait", "refused", "referral", "drafts", "tell"])

    def test_a_task_that_raises_an_attribute_error_never_strands_the_tasks_after_it(self):
        snapshot = {"tasks": {"1": None, "2": {"stage": "plan"}}}
        with redirect_stderr(io.StringIO()) as err:
            owner_stop.advance({}, Mock(), {}, snapshot, lambda: True)
        self.assertIn("Task #1 owner decision pending", err.getvalue())


if __name__ == "__main__":
    unittest.main()
