"""Replay migrated review budgets through the broker's native reviewer delivery path."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused, new_state
from kit.runtime.journal import Journal
from kit.runtime.migration import legacy_plan
from kit.runtime.native_review_worker import review
from kit.runtime.worker_receipts import action_area, issue_grant


class GovernanceTests(unittest.TestCase):
    def test_1962_exhausted_plan_cannot_send_but_conformance_still_has_its_own_budget(self):
        repo = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        head = "3080e9df5a8a884809bccf546a71262215c46203"
        path = ".process-records/plans/issue-1962-heavy-lock-first-signal-code.json"
        history = json.loads(subprocess.check_output(["git","-C",repo,"show",head+":"+path]))
        observed = legacy_plan(history,1962,history["branch"])
        self.assertEqual(observed["minimumSpent"],{"plan":22,"conformance":1})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root/"fixture.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            state = new_state("vetting/project")
            state.update(epoch=1,owner={"machine":"fixture"},migrationInventory={"1962":observed})
            Journal(root/"seed",str(remote)).append(None,state)
            actor = dict(harness="codex",role="reviewer")
            cfg = dict(machine="fixture",project=state["project"],witness=str(root/"head"),worktree=tmp,
                       checkoutRoot=str(root/"workers"),workerImage="local-fixture",targets={"plan":actor,"conformance":actor})
            version = history["approved"]["version"]
            subject = dict(issue=1962,version=version,candidate=history["approved"]["sha256"],head=head)
            queue = root/"queue"
            queue.mkdir()
            (queue/"1").write_text("CONFORMANCE: CONFORMS")
            log = root/"reviewer-starts"
            reviewer = Path(__file__).resolve().parents[1]/"carried/scripts/tests/fake-codex/codex"

            def send(cfg,store,enabled,source,revision,spec,command,files,action,*,writable):
                packet = json.loads(files["packet.json"])
                self.assertFalse(writable)
                area = action_area(cfg,action["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,action,[cfg["workerImage"],*command])
                worker_env = dict(PATH=os.environ["PATH"],HOME=tmp,HC_TERMINAL_ID="t1",
                                  PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
                subprocess.run([area/"grant/process-worker","ack"],env=worker_env,capture_output=True,check=True)
                subprocess.run([reviewer,"exec","-o",root/"answer","-"],input=packet["prompt"],text=True,check=True,
                               env=dict(PATH=os.defpath,HOME=tmp,FAKE_CODEX_LOG=str(log),FAKE_CODEX_QUEUE=str(queue)))
                return "t1"

            def submit(operation,cache):
                packet = dict(subject=dict(subject,operation=operation),prompt="Review "+operation)
                # Even a freshly connected caller reporting zero cannot subtract the migrated usage.
                return review(cfg,Journal(root/cache,str(remote)),packet,lambda:True,None,
                              measure=lambda *_:(packet,0,"ordinary"))

            with patch("kit.runtime.reviewer_launch.send_reviewer",side_effect=send):
                for operation in ("revise","submit"):
                    with self.assertRaisesRegex(Refused,"stage limit reached"):
                        submit(operation,"restart-"+operation)
                self.assertFalse(log.exists())
                first = submit("conform","conformance")
                retry = submit("conform","restart-conformance")
                self.assertEqual(first["state"],"acknowledged")
                self.assertEqual(first["receipt"],retry["receipt"])
            self.assertEqual([json.loads(line)["prompt"] for line in log.read_text().splitlines()],["Review conform"])
            _, final = Journal(root/"audit",str(remote)).read()
            self.assertEqual(final["actions"][first["receipt"]]["ordinal"],2)
            self.assertEqual(list(final["actions"]),[first["receipt"]])
