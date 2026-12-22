"""A Task the process returned to development after its delivery review passed still shows Ready on the board. Its
start may leave Ready (to In Progress) only when the journal shows it returned; a finished Task, Done and Merged are
never started or written, and an issue the journal does not return is refused as before."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import json
import os
import runpy
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime.task_start import start_task

SCRIPTS = Path(__file__).resolve().parents[2] / "kit/scripts"
URL = "https://api.github.com/repos/example/project"
APPROVED = '{"issue":1,"result":"approved","criteria":[{"number":1,"text":"Keep the value"}]}'


class StartFromReadyTests(unittest.TestCase):
    def start(self, status, returned="1"):
        """main(--start-task 1) with the board answering `status`; the exit code and the board writes made."""
        adapter = runpy.run_path(str(SCRIPTS / "set_status.py"))
        env = adapter["main"].__globals__
        record = dict(number=1, state="open", type={"name": "Task"}, repository_url=URL,
                      body="### Acceptance criteria\n- [ ] 1. Keep the value")
        board, writes = {"status": status}, []
        def write(number, new):
            writes.append((number, new))
            board["status"] = new
            return 0
        gate = lambda args, **kwargs: subprocess.CompletedProcess(args, 0, APPROVED)
        with patch.dict(env, REPOSITORY="example/project", IN_PROGRESS="In Progress", PROJECT_ERROR=None, SKIPPED=None,
                        SETTABLE=("In Progress",), ISSUES={}, issue=lambda n: dict(record), cap_refusal=lambda n: None,
                        project_item=lambda *a: dict(board), coverage_refusal=lambda *a: None, set_status=write,
                        read_back=lambda n, s: None), \
                patch.dict(os.environ, PROCESS_RETURNED_TASKS=returned), patch("subprocess.run", gate), \
                contextlib.redirect_stderr(io.StringIO()):
            code = adapter["main"](["--start-task", "1"])
        return code, writes

    def test_a_task_the_journal_returned_leaves_ready_for_in_progress_with_one_write(self):
        self.assertEqual(self.start("Ready"), (0, [(1, "In Progress")]))

    def test_a_ready_task_the_journal_did_not_return_is_still_refused_and_never_written(self):
        self.assertEqual(self.start("Ready", returned=""), (3, []))
        self.assertEqual(self.start("Ready", returned="2,7"), (3, []))

    def test_done_and_merged_are_never_started_or_written_even_for_a_returned_task(self):
        for status in ("Done", "Merged"):
            with self.subTest(status=status):
                self.assertEqual(self.start(status), (3, []))


class ReturnedNamedTests(unittest.TestCase):
    """start_task names the Tasks the journal returned to the project's start (PROCESS_RETURNED_TASKS)."""
    def named(self, task):
        digest = "d" * 64
        state = dict(tasks={"3": dict(stage="development", approvedPlan=digest, criteria=["c"], **task)}, actions={}, stages={"3/plan": ["p"]})
        state["actions"]["p"] = dict(stage="plan", issue=3, status="settled", disposition="approved", plan=digest, id="r")
        binding = dict(root="/r", project=dict(scripts=dict(startTask="@process"), tracker=dict(openStatuses=["In Progress"])))
        seen = []
        def run(args, **kwargs):
            if "input" in kwargs:
                return subprocess.CompletedProcess(args, 0, json.dumps(dict(branch="b")), "")
            seen.append(kwargs["env"].get("PROCESS_RETURNED_TASKS"))
            return subprocess.CompletedProcess(args, 0, b"", b"")
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
                patch("kit.runtime.task_start.read_plan", return_value=b"plan"), \
                patch("kit.runtime.task_start.review_checkout", return_value=contextlib.nullcontext(binding)), \
                patch("kit.runtime.task_start.git"), patch("kit.runtime.task_start.registered_program", return_value=Path("/k/s.sh")), \
                patch("kit.runtime.task_start.subprocess.run", side_effect=run), contextlib.redirect_stderr(io.StringIO()):
            start_task(binding, state, 3, dict(revision="a" * 40, repository="/r"), Path(tmp), Path(tmp), Mock(),
                       current_status=lambda *a: "In Progress")
        return seen

    def test_a_task_with_a_published_pull_request_or_a_correction_is_named_and_a_fresh_one_is_not(self):
        self.assertEqual(self.named(dict(publication=dict(pr=9))), ["3"])
        self.assertEqual(self.named(dict(gateCorrection=dict(head="h", digest="d"))), ["3"])
        self.assertEqual(self.named({}), [""])
