import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2]/"audit/reconcile.py"


class ReconcileTests(unittest.TestCase):
    def test_reconcile_observed_files_and_exact_written_criteria(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root/"reports"
            out.mkdir()
            project = root/"project"
            state = project/".git/multipli-review-permits/test"
            state.parent.mkdir(parents=True)
            state.write_bytes(b"fixture permit")
            (project/"AGENTS.md").write_text("preserve")
            (out/"worktrees.tsv").write_text("worktree\tstatus exit\n"+str(project)+"\t1\n")
            req = dict(number=2772,title="Requirement",state="OPEN",body="## Acceptance Criteria\n- deliver one",
                       subIssues={"nodes":[dict(number=7,title="Task",body="execute the step",state="CLOSED")]})
            command = [sys.executable,"-IB",SCRIPT,"--repo",project,"--output",out]
            missing = subprocess.run(command,capture_output=True,text=True)
            self.assertNotEqual(missing.returncode,0)
            self.assertIn("2719-tree.json",missing.stderr)
            (out/"2719-tree.json").write_text(json.dumps({"subIssues":{"nodes":[req]}}))
            subprocess.run(command,capture_output=True,check=True)
            def read(name):
                with (out/name).open() as file:
                    return list(csv.DictReader(file,delimiter="\t"))
            self.assertEqual([r["written criteria or original description"] for r in read("requirements-to-plan.tsv")],
                             ["- deliver one","execute the step"])
            self.assertEqual(read("common-git-state.tsv")[0]["sha256"],hashlib.sha256(b"fixture permit").hexdigest())
            self.assertEqual(read("unreadable-worktree-status.tsv")[0]["paths"],"AGENTS.md")
            self.assertEqual(state.read_bytes(),b"fixture permit")
