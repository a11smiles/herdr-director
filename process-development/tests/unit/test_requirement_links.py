import contextlib
import io
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kit.runtime.director import retire
from kit.runtime.dispatch import Refused
from kit.runtime.task_links import attach, link_task
from test_effects import MemoryStore


class ProjectLinkTests(unittest.TestCase):
    def test_new_requirement_with_eleven_planned_tasks_is_refused_before_tracker_access(self):
        script = Path(__file__).resolve().parents[2] / "kit/scripts/new_issue.py"
        status = SimpleNamespace(QUESTION_LABEL="question", REPOSITORY="o/r", OWNER_FIELD="organization", REFUSALS={},
                                 Failure=ValueError, PROJECT_FILE="/unused/project.json")
        reader = SimpleNamespace(read_source=lambda _: "body", UsageError=ValueError)
        with patch.dict(sys.modules, dict(set_status=status, state=reader, edit_issue=SimpleNamespace())), \
                patch.object(sys, "path", sys.path.copy()):
            main = runpy.run_path(str(script))["main"]
        with patch.dict(main.__globals__, kinds=lambda: ("Requirement",), task_cap=lambda *_: 50), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            code = main(["work", "body.md", "Todo", "--kind", "Requirement", "--label", "tools",
                         "--milestone", "MVP", "--parent", "7", "--tasks", "11"])
        self.assertEqual(code, 2)
        self.assertIn("split", errors.getvalue())

    def test_reparent_moves_the_existing_task_in_one_host_write(self):
        tracker = Mock(side_effect=[dict(number=9, id=91, type=dict(name="Task")), {}])
        attach(dict(slug="o/r"), 8, 9, read=tracker)
        writes = [call.args[0] for call in tracker.call_args_list if "POST" in call.args[0]]
        self.assertEqual(writes, [["api", "--method", "POST", "repos/o/r/issues/8/sub_issues",
                                   "-F", "sub_issue_id=91", "-F", "replace_parent=true"]])

    def test_interrupted_attachment_is_reconciled_before_a_competing_eleventh_task(self):
        store = MemoryStore()
        store.state["owner"] = dict(machine="m", terminal="director")
        members = set(range(1, 10))
        def measure(_binding, _parent, *, adding):
            return dict(tasks=sorted(members), otherIteration=[], overLimit=len(members | {adding}) > 10)
        def accepted_without_response(_binding, _parent, child):
            members.add(child)
            raise OSError("lost response")
        write = Mock(side_effect=accepted_without_response)
        with tempfile.TemporaryDirectory() as tmp:
            def submit(child):
                return link_task(dict(witness=tmp+"/head", machine="m"), store, dict(slug="r"), 30,
                                 child, lambda:True, measure=measure, write=write)
            with self.assertRaises(OSError):
                submit(10)
            with self.assertRaisesRegex(Refused, "outstanding Requirement"):
                retire(store.state, "m", "director", "other")
            with self.assertRaisesRegex(Refused, "splitting"):
                submit(11)
            self.assertTrue(submit(10)["linked"])
            self.assertEqual(store.state["pendingTaskLinks"], {})
            write.assert_called_once()
