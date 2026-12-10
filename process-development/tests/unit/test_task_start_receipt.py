import contextlib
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
            return subprocess.CompletedProcess(args,0,b"status applied",b"")
        with patch("kit.runtime.task_start.review_checkout",return_value=contextlib.nullcontext(self.binding)), \
             patch("kit.runtime.task_start.git"), patch("kit.runtime.task_start.registered_program",side_effect=lambda _,k:programs[k]), \
             patch("kit.runtime.task_start.subprocess.run",side_effect=run):
            result=self.start(status)
        self.assertEqual(calls,[[programs["startTask"],"--start-task","3"]])
        status.assert_called_once_with(self.binding,3)
        self.assertEqual((result["receipt"],result["status"]),("signed-history","In Progress"))
        self.assertEqual((self.logs/result["log"]).read_bytes(),b"status applied\n")
