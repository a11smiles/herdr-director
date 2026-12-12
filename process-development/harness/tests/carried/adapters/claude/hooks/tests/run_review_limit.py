"""Run the registered shell hook with versioned records, fake tracker and isolated account."""
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import unittest


# The bytecode sweep runs this executable without -B to check its own import behavior.
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[5]
FIXTURE = runpy.run_path(str(ROOT / ".process/scripts/tests/run_plan_review.py"))
NATIVE = runpy.run_path(str(ROOT / ".process/scripts/plan_review.py"))


class ReviewLimit(unittest.TestCase):
    def setUp(self):
        self.history = FIXTURE["EscalationTests"]()
        self.addCleanup(self.history.doCleanups)
        self.repo = self.history.repository()
        self.work = Path(self.repo.main)
        self.home = Path(self.repo.root) / "home"
        self.home.mkdir()
        (self.home / ".process").symlink_to(ROOT / ".process", target_is_directory=True)
        self.repo.base({".process/project/review-dispositions.json": json.dumps({"2359":42,"2805":20})})
        hooks = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]["PreToolUse"]
        self.command, = [hook["command"] for group in hooks for hook in group["hooks"] if "review-limit" in hook["command"]]
        # The broker launcher trusts the OS account home independently of HOME. Give this
        # subprocess a test account lookup while exercising the unmodified registered hook.
        shim = self.home / "python3"
        harness = ("import os,pwd,runpy,sys,types;"
                   "pwd.getpwuid=lambda uid:types.SimpleNamespace(pw_dir=os.environ['HOME']);"
                   "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
        shim.write_text("#!/bin/sh\nwhile [ \"$1\" = -I ] || [ \"$1\" = -B ]; do shift; done\nexec "
                        + shlex.join([sys.executable,"-IB","-c",harness]) + ' "$@"\n')
        shim.chmod(0o755)
        self.env = dict(self.repo.env, HOME=str(self.home), CLAUDE_PROJECT_DIR=str(ROOT),
                        PATH=str(self.home)+os.pathsep+self.repo.env["PATH"])

    def check(self, command, status, reason=None):
        result = subprocess.run(self.command, shell=True, cwd=self.work, env=self.env, text=True,
                                input=json.dumps(dict(cwd=str(self.work),tool_input=dict(command=command))),
                                capture_output=True)
        self.assertEqual(result.returncode,status,(command,result.stderr))
        if reason:
            self.assertIn(reason,result.stderr)

    def test_project_dispositions_apply_only_to_the_named_alerts(self):
        for number in (2359,2805):
            self.check("director-ask issue-"+str(number),2,"disposition")
        self.check("director-ask issue-123",0)

    def test_quoted_review_commands_cannot_evade_dispositions_using_timeout(self):
        for command in ("conform 2359","conform --timeout 60 2359","submit --timeout 60 2805 plan.md",
                        "'revise' '--timeout' '60' '2805' plan.md"):
            self.check("'.process/scripts/plan-review' "+command,2)

    def test_saved_history_is_enforced_with_a_checkout_owned_reviewer_or_permit(self):
        plan = self.history.next_plan(self.repo)
        command = ".process/scripts/plan-review revise 2320 "+shlex.quote(plan)
        local = self.work/".process/scripts/plan_review.py"
        local.parent.mkdir(exist_ok=True)
        local.write_text("def plan_decision_path(): pass\n")
        self.history.history(self.repo,("rejected",))
        self.check(command,0)
        permit = self.work/".git/multipli-review-permits/conform-2320"
        permit.parent.mkdir()
        permit.write_text(json.dumps({"base":self.repo.git("rev-parse","HEAD"),"required":["fix.py"]}))
        self.history.history(self.repo,*([("rejected",)]*3))
        self.check(command,2,"protected Director decision")
        self.repo.base({"fix.py":"fixed"})
        self.check(command,2,"protected Director decision")
        self.history.history(self.repo,*([("rejected",)]*5))
        self.check(command,2,"stage limit")

    def test_conformance_checks_two_deviations_and_the_independent_five_turn_limit(self):
        self.history.history(self.repo,("approved",))
        path = Path(self.repo.record_file())
        record = json.loads(path.read_bytes())
        NATIVE["store_approval"](record)
        local = self.work/".process/scripts/plan_review.py"
        local.parent.mkdir(exist_ok=True)
        local.write_text("def require_recovery_decision(*args): pass\n")
        for count,(verdict,status) in enumerate((("deviates",0),("unavailable",0),("deviates",2),
                                                 ("conforms",0),("conforms",2)),1):
            item = dict(record["versions"][0]["reviews"][0], approvedVersion=1,diffSha256=str(count)*64,result=verdict)
            if verdict=="unavailable":
                item["reason"]=item.pop("text")
            record.setdefault("conformance",[]).append(item)
            path.write_text(json.dumps(record))
            self.check(".process/scripts/plan-review conform 2320",status,
                       "stage limit" if count==5 else "protected Director decision" if count==3 else None)


if __name__ == "__main__":
    unittest.main()
