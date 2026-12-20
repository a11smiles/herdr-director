import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.task_start import start_task


class TaskStartReceiptTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        self.plans = root / "plans"
        self.logs = root / "logs"
        self.digest = save_bytes(self.plans, b"Approved plan text")
        self.binding = dict(root=str(root), project=dict(scripts=dict(startTask="@process"),
                                                        tracker=dict(openStatuses=["In Progress"])))
        self.source = dict(revision="a"*40, repository=str(root))
        self.task = dict(stage="development", approvedPlan=self.digest, criteria=["Record the status."])
        self.state = dict(tasks={"3": self.task}, actions={}, stages={})
        self.fence = Mock()

    def start(self, status):
        return start_task(self.binding,self.state,3,self.source,self.plans,self.logs,self.fence,current_status=status)

    def test_changed_scope_invalidates_an_adopted_plan_before_any_native_side_effect(self):
        self.task["adoptedPlan"]="old-plan"
        self.state["planHistoryDecisions"]={"old-plan":dict(issue=3,retain=self.digest,criteria=["Different scope."])}
        with patch("kit.runtime.task_start.review_checkout") as checkout, self.assertRaisesRegex(Refused,"approval"):
            self.start(Mock())
        checkout.assert_not_called()
        self.fence.assert_not_called()

    def test_retained_approval_passes_its_history_receipt_to_the_native_writer_and_reads_back_status(self):
        self.task["adoptedPlan"]="old-plan"
        self.state["planHistoryDecisions"]={"old-plan":dict(issue=3,retain=self.digest,criteria=self.task["criteria"],
                                                          history="signed-history")}
        status=Mock(return_value="In Progress")
        programs=dict(startTask=Path("/kit/set-status.sh"),planRecord=Path("/kit/plan_review.py"))
        calls=[]
        def run(args,**kwargs):
            if "input" in kwargs:
                prepared=json.loads(kwargs["input"])
                self.assertEqual((prepared["receipt"],prepared["adoptedHistory"],prepared["head"],prepared["digest"]),
                                 ("signed-history","signed-history",self.source["revision"],self.digest))
                return subprocess.CompletedProcess(args,0,json.dumps(dict(branch="issue-3-record")),"")
            self.fence.assert_called_once()
            calls.append(args)
            named.append(kwargs["env"]["PROCESS_PARKED_TASKS"])
            return subprocess.CompletedProcess(args,0,b"status applied",b"")
        # 15:16Z: ten Tasks were In Progress on the board and four of them were parked for their owner or held; the
        # start of a new Task was refused by the cap although only six held or would take a seat.
        named=[]
        self.state["tasks"].update({"157":dict(stage="owner-decision",active=None,ownerDecision=dict(reason="Task #601 blocks it")),
                                    "341":dict(stage="owner-decision",active=None,ownerDecision=dict(waitsOn=[695])),
                                    "343":dict(stage="owner-decision",active="out",ownerDecision=dict(question="q")),
                                    "348":dict(stage="owner-decision",active=None,ownerDecision=dict(question="q")),
                                    "350":dict(stage="development",active=None)})
        self.state.setdefault("landedTasks",{})["348"]=dict(status="verified-by-owner")
        with patch("kit.runtime.task_start.review_checkout",return_value=contextlib.nullcontext(self.binding)), \
             patch("kit.runtime.task_start.git"), patch("kit.runtime.task_start.registered_program",side_effect=lambda _,k:programs[k]), \
             patch("kit.runtime.task_start.subprocess.run",side_effect=run), \
             contextlib.redirect_stderr(io.StringIO()) as said:
            result=self.start(status)
        self.assertEqual(calls,[[programs["startTask"],"--start-task","3"]])
        self.assertEqual(named,["157,341"],"a turn out, a landed Task and a Task at work are counted as before")
        self.assertIn("Task #3 started; the In Progress cap did not count #157, #341: each is parked", said.getvalue())
        status.assert_called_once_with(self.binding,3)
        self.assertEqual((result["receipt"],result["status"]),("signed-history","In Progress"))
        self.assertEqual((self.logs/result["log"]).read_bytes(),b"status applied\n")

    def test_every_refusal_reaches_director_before_tracker_status_changes_and_a_corrected_retry_starts(self):
        self.state["stages"]["3/plan"] = ["plan-review"]
        self.state["actions"]["plan-review"] = dict(id="plan-review", issue=3, stage="plan",
            status="settled", disposition="approved", plan=self.digest)
        reason = "Approved file list differs from the recorded scope"
        response = subprocess.CompletedProcess([], 2, json.dumps({"refusal": reason}), "")
        status = Mock()
        with patch("kit.runtime.task_start.review_checkout", return_value=contextlib.nullcontext(self.binding)), \
             patch("kit.runtime.task_start.git"), patch("kit.runtime.task_start.registered_program", return_value="/kit/test"), \
             patch("kit.runtime.task_start.subprocess.run", return_value=response) as native:
            with self.assertRaisesRegex(Refused, reason):
                self.start(status)
        native.assert_called_once()
        self.fence.assert_not_called()
        status.assert_not_called()

        # a record preparation without a readable refusal is saved for readback, and the Task's scope decision is passed on
        self.task.update(scopeDecision="d1", scopeDecisions=dict(d1=dict(ruling="keep")))
        sent = []
        for code, out in ((2, "not json"), (2, json.dumps({"other": 1})), (2, json.dumps({"refusal": ""})), (1, "oops")):
            failure = subprocess.CompletedProcess([], code, out, "trace")
            def record(args, **kwargs):
                sent.append(json.loads(kwargs["input"]))
                return failure
            with self.subTest(code=code, out=out), \
                 patch("kit.runtime.task_start.review_checkout", return_value=contextlib.nullcontext(self.binding)), \
                 patch("kit.runtime.task_start.git"), patch("kit.runtime.task_start.registered_program", return_value="/kit/test"), \
                 patch("kit.runtime.task_start.subprocess.run", side_effect=record):
                with self.assertRaisesRegex(Refused, rf"requires readback \(exit {code}, log [0-9a-f]{{64}}"):
                    self.start(status)
        self.assertEqual([row["scopeDecision"] for row in sent], [dict(ruling="keep")] * 4)
        self.fence.assert_not_called()
        del self.task["scopeDecision"]

        # Criteria 2783/1-3: a refused start leaves the status unchanged and names the Task; once corrected it starts.
        def attempt(exit_code, status):
            def run(args, **kwargs):
                if "input" in kwargs:
                    return subprocess.CompletedProcess(args, 0, json.dumps(dict(branch="issue-3-record")), "")
                return subprocess.CompletedProcess(args, exit_code, b"", b"correct-requirement")
            with patch("kit.runtime.task_start.review_checkout", return_value=contextlib.nullcontext(self.binding)), \
                 patch("kit.runtime.task_start.git"), patch("kit.runtime.task_start.registered_program", return_value="/kit/start"), \
                 patch("kit.runtime.task_start.subprocess.run", side_effect=run):
                return self.start(status)
        unread = Mock(return_value="Planned")
        with self.assertRaisesRegex(Refused, r"refused Task 3 \(exit 1"):
            attempt(1, unread)
        unread.assert_not_called()  # the tracker status is never read as success after a refusal
        with self.assertRaisesRegex(Refused, "does not permit development"):
            attempt(0, Mock(return_value="Planned"))
        started = attempt(0, Mock(return_value="In Progress"))
        self.assertEqual((started["status"], started["branch"], started["plan"]), ("In Progress", "issue-3-record", self.digest))

    def test_a_start_that_resumes_delivered_work_under_a_successor_plan_returns_the_files_it_owes(self):
        self.task["adoptedPlan"] = "old-plan"
        self.state["planHistoryDecisions"] = {"old-plan": dict(issue=3, retain=self.digest, criteria=self.task["criteria"],
                                                              history="signed-history")}
        sent = []
        def run(args, **kwargs):
            if "input" in kwargs:
                sent.append(json.loads(kwargs["input"]))
                return subprocess.CompletedProcess(args, 0, json.dumps(dict(branch="issue-3-record", remove=["src/old.ts"])), "")
            return subprocess.CompletedProcess(args, 0, b"", b"")
        def attempt():
            with patch("kit.runtime.task_start.review_checkout", return_value=contextlib.nullcontext(self.binding)), \
                 patch("kit.runtime.task_start.git"), patch("kit.runtime.task_start.registered_program", return_value="/kit/start"), \
                 patch("kit.runtime.task_start.subprocess.run", side_effect=run):
                return self.start(Mock(return_value="In Progress"))
        attempt()
        self.assertNotIn("resumed", sent[-1])
        self.task["artifact"] = "work"
        self.state["actions"]["work"] = dict(plan="older")
        self.assertEqual(attempt()["remove"], ["src/old.ts"])
        self.assertTrue(sent[-1]["resumed"])
        self.state["actions"]["work"] = dict(plan=self.digest)
        attempt()
        self.assertNotIn("resumed", sent[-1])
