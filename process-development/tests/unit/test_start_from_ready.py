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
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime.task_start import start_task

SCRIPTS = Path(__file__).resolve().parents[2] / "kit/scripts"
URL = "https://api.github.com/repos/example/project"
APPROVED = '{"issue":1,"result":"approved","criteria":[{"number":1,"text":"Keep the value"}]}'


class StartFromReadyTests(unittest.TestCase):
    def start(self, status, returned=True, environment="", asked=None):
        """main(--start-task 1) with the board answering `status`; the exit code and the board writes made. `returned`
        is what the readiness broker's task-ready --for-start receipt says; `environment` is what the caller's own
        environment claims (PROCESS_RETURNED_TASKS), which nothing trusts."""
        adapter = runpy.run_path(str(SCRIPTS / "set_status.py"))
        env = adapter["main"].__globals__
        record = dict(number=1, state="open", type={"name": "Task"}, repository_url=URL,
                      body="### Acceptance criteria\n- [ ] 1. Keep the value")
        board, writes = {"status": status}, []
        def write(number, new):
            writes.append((number, new))
            board["status"] = new
            return 0
        ready = json.dumps(dict(issue=1, ready=True, returned=returned))
        def gate(args, **kwargs):
            if asked is not None and "--for-start" in args and "--project" in args:
                asked.append(args)
            return subprocess.CompletedProcess(args, 0, ready if "task-ready" in args else APPROVED)
        with patch.dict(env, REPOSITORY="example/project", IN_PROGRESS="In Progress", PROJECT_ERROR=None, SKIPPED=None,
                        SETTABLE=("In Progress",), PROJECT_FILE="/p/.process/project.json", ISSUES={}, issue=lambda n: dict(record), cap_refusal=lambda n: None,
                        project_item=lambda *a: dict(board), coverage_refusal=lambda *a: None, set_status=write,
                        read_back=lambda n, s: None), \
                patch.dict(os.environ, PROCESS_RETURNED_TASKS=environment), patch("subprocess.run", gate), \
                contextlib.redirect_stderr(io.StringIO()):
            code = adapter["main"](["--start-task", "1"])
        return code, writes

    def test_a_task_the_journal_returned_leaves_ready_for_in_progress_with_one_write(self):
        self.assertEqual(self.start("Ready"), (0, [(1, "In Progress")]))

    def test_a_ready_start_asks_the_broker_once_however_many_times_the_status_is_checked(self):
        asked = []
        self.start("Ready", asked=asked)
        self.assertEqual(len(asked), 1)

    def test_a_ready_task_the_journal_did_not_return_is_still_refused_and_never_written(self):
        self.assertEqual(self.start("Ready", returned=False), (3, []))
        self.assertEqual(self.start("Ready", returned=None), (3, []))

    def test_an_environment_variable_naming_the_task_is_not_a_returned_fact_and_nothing_is_written(self):
        self.assertEqual(self.start("Ready", returned=False, environment="1"), (3, []))

    def test_done_and_merged_are_never_started_or_written_even_for_a_returned_task(self):
        for status in ("Done", "Merged"):
            with self.subTest(status=status):
                self.assertEqual(self.start(status), (3, []))


class BrokerReceiptTests(unittest.TestCase):
    """task-ready --for-start carries `returned`, the journal's own fact, in the receipt the broker prints."""
    def receipt(self, task, landed=()):
        from kit.runtime import broker_cli
        rt = SimpleNamespace(cfg=dict(worktree="/w"), store="s", dispatch_on=None, capacity=None)
        state = dict(tasks={"3": task} if task is not None else {}, landedTasks={"3": "m"} if landed else {})
        with patch.object(broker_cli, "project_binding", return_value={}), patch.object(broker_cli, "check_iteration"), \
                patch("kit.runtime.analyst.task_review", return_value=dict(issue=3, ready=True)), \
                patch("kit.runtime.journal.look", return_value=(None, state)):
            return broker_cli._assess_task(rt, SimpleNamespace(operation="task-ready", for_start=True, issue=3))

    def test_a_task_with_a_published_pull_request_or_a_correction_is_returned_and_a_fresh_one_is_not(self):
        self.assertIs(self.receipt(dict(stage="development", publication=dict(pr=9)))["returned"], True)
        self.assertIs(self.receipt(dict(stage="development", gateCorrection=dict(head="h", digest="d")))["returned"], True)
        self.assertIs(self.receipt({})["returned"], False)
        self.assertIs(self.receipt(None)["returned"], False)

    def test_a_delivered_or_decision_stage_task_with_a_published_pull_request_is_not_returned(self):
        for stage in ("complete", "owner-decision"):
            with self.subTest(stage=stage):
                self.assertIs(self.receipt(dict(stage=stage, publication=dict(pr=9)))["returned"], False)

    def test_a_landed_task_is_not_returned_even_at_development_with_a_pull_request(self):
        self.assertIs(self.receipt(dict(stage="development", publication=dict(pr=9)), landed=True)["returned"], False)


class ReturnedNamedTests(unittest.TestCase):
    """start_task no longer hands the project's start a returned-Tasks environment variable."""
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

    def test_the_start_environment_carries_no_returned_claim(self):
        self.assertEqual(self.named(dict(publication=dict(pr=9))), [None])
