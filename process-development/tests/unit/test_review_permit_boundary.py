"""Criterion 2996: the correct review permit is spent exactly once, observed at the real boundary.

The Claude review hook runs as a subprocess against a temporary git project. Its protected-process call lands in the
real broker entry (`broker_cli.main consume-review-permit`) over a real signed, file-backed journal in a temporary
directory. The tests read that journal back to see which permit changed. Only the broker daemon's socket hop is
omitted: the stub `process` executable runs the broker entry in-process."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import kit.runtime
from kit.runtime.authority import Authority
from kit.runtime.broker import Broker
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead

SLUG = "acme/widgets"
ISSUE = 7
KIT = Path(kit.runtime.__file__).resolve().parents[1]
GIT_ENV = dict(GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.test",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.test")
# Run the hook with the account home redirected, as the hook resolves the protected install from the account database.
DRIVER = """import pwd, runpy, sys, types
home, hook = sys.argv[1:3]
pwd.getpwuid = lambda uid: types.SimpleNamespace(pw_dir=home)
sys.argv = [hook]
runpy.run_path(hook, run_name="__main__")
"""
PROCESS = """import sys
sys.path.insert(0, {parent!r})
from kit.runtime.broker_cli import main
assert sys.argv[1] == "consume-review-permit"
main(["consume-review-permit", "--config", {config!r}])
"""
GH = """#!{python}
import json
print(json.dumps(dict(title="Fix", body="Body")))
"""


class ReviewPermitBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.env = dict(os.environ, **GIT_ENV, HOME=str(self.home))
        self.build_repository()
        self.build_journal()
        (self.home / ".process/bin").mkdir(parents=True)
        (self.home / ".process/bin/process").write_text(PROCESS.format(parent=str(KIT.parent), config=str(self.config)))
        helpers = self.tmp / "helpers"
        helpers.mkdir()
        (helpers / "gh").write_text(GH.format(python=sys.executable))
        (helpers / "gh").chmod(0o755)
        (self.tmp / "driver.py").write_text(DRIVER)
        self.env["PATH"] = os.pathsep.join([str(helpers), os.environ["PATH"]])
        self.hook = KIT / "adapters/claude/hooks/review-limit.py"
        self.native = runpy.run_path(str(KIT / "scripts/plan_review.py"))
        self.tip, _ = self.store.read()

    def git(self, *args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True)

    def build_repository(self):
        origin = self.tmp / "origin.git"
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "--bare", "-b", "main", str(origin), cwd=self.tmp)
        self.git("init", "-q", "-b", "main")
        (self.repo / ".process/project").mkdir(parents=True)
        (self.repo / ".process/project.json").write_text(json.dumps(dict(repository=dict(slug=SLUG))))
        (self.repo / ".process/project/review-dispositions.json").write_text(json.dumps({str(ISSUE): 1}))
        (self.repo / "a.py").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "origin", "main")
        self.git("fetch", "-q", "origin")
        self.git("remote", "set-head", "origin", "main")
        (self.repo / "a.py").write_text("corrected\n")
        plan = "The plan.\n"
        stamp = "2026-01-01T00:00:00Z"
        review = dict(result="approved", at=stamp, reviewer="codex", reviewerVersion="x")
        digest = hashlib.sha256(plan.encode()).hexdigest()
        record = dict(schema=1, issue=ISSUE, branch="issue-7-fix", criteria=[], findings=[], conformance=[],
                      versions=[dict(version=1, submittedAt=stamp, sha256=digest, text=plan, reviews=[review])],
                      approved=dict(version=1, sha256=digest, at=stamp, reviewer="codex"))
        self.record = self.repo / ".process-records/plans/issue-7-fix.json"
        self.record.parent.mkdir(parents=True)
        self.record.write_text(json.dumps(record))

    def build_journal(self):
        self.key = self.tmp / "issuer"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        signers = self.tmp / "signers"
        signers.write_text("process-owner,process-journal " + self.key.with_suffix(".pub").read_text())
        remote = self.tmp / "journal.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, env=self.env)
        self.authority = Authority(signers)
        self.store = SignedJournal(Journal(self.tmp / "cache", str(remote)), SLUG, self.authority, self.key,
                                   ObservedHead(self.tmp / "head"))
        state = new_state(SLUG)
        state.update(epoch=1, owner=dict(machine="fixture", terminal="t1"))
        self.store.append(None, state)
        self.broker = Broker(SLUG, self.store, self.authority, {}, machine="fixture")
        self.config = self.tmp / "broker.json"
        self.config.write_text(json.dumps(dict(
            project=SLUG, machine="fixture", allowedSigners=str(signers), cache=str(self.tmp / "cache"),
            remote=str(remote), witness=str(self.tmp / "head"), signingKey=str(self.key), dispatchEnabled=True,
            worktree=str(self.repo), targets={})))
        self.config.chmod(0o600)

    def subject(self, version=1, operation="conform", candidate=None):
        digest = candidate or self.native["task_diff"](str(self.repo), ".process-records/plans/issue-7-fix.json").digest
        return self.native["review_subject"](str(self.repo), ISSUE, operation, version, digest)

    def issue(self, subject):
        request = dict(schema=1, operation="issue-review-permit", epoch=1, project=SLUG, subject=subject,
                       source="Director decision", reason="Verify the corrected diff.", expires=int(time.time()) + 600)
        return self.broker.apply(request, self.authority.sign(request, self.key))["id"]

    def statuses(self):
        _, state = self.store.read()
        return {key: row["status"] for key, row in state.get("nativeReviewPermits", {}).items()}

    def start_hook(self):
        event = dict(cwd=str(self.repo), tool_input=dict(command=".process/scripts/plan-review conform %d" % ISSUE))
        child = subprocess.Popen([sys.executable, "-B", str(self.tmp / "driver.py"), str(self.home), str(self.hook)],
                                 cwd=self.repo, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        child.stdin.write(json.dumps(event))
        child.stdin.close()
        self.addCleanup(lambda: child.poll() is None and child.kill())
        return child

    def finish(self, child):
        child.wait(timeout=60)
        err = child.stderr.read()
        child.stdout.close()
        child.stderr.close()
        return child.returncode, err

    def hook_exit(self):
        return self.finish(self.start_hook())

    def start_launch(self, subject):
        child = subprocess.Popen([sys.executable, "-IB", str(self.home / ".process/bin/process"), "consume-review-permit",
                                  "--project", str(self.repo)], env=dict(self.env, HOME=str(self.home)),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        child.stdin.write(json.dumps(dict(subject=subject, phase="launch", used=0)))
        child.stdin.close()
        self.addCleanup(lambda: child.poll() is None and child.kill())
        return child

    def launch_exit(self, subject):
        return self.finish(self.start_launch(subject))[0]

    def test_permit_for_the_exact_diff_is_admitted_then_spent_exactly_once(self):
        subject = self.subject()
        permit = self.issue(subject)
        self.tip, _ = self.store.read()
        self.assertEqual(self.hook_exit()[0], 0)
        self.assertEqual(self.statuses(), {permit: "checked"})  # admitted by the hook; not yet the launch spend
        self.assertEqual(self.launch_exit(subject), 0)
        self.assertEqual(self.statuses(), {permit: "spent"})
        spent_tip, _ = self.store.read()
        self.assertEqual(self.launch_exit(subject), 3)  # a second spend is refused by the broker entry
        self.assertEqual(self.store.read()[0], spent_tip)  # and writes nothing

    def test_replay_of_a_checked_or_spent_permit_exits_2_without_a_write(self):
        subject = self.subject()
        permit = self.issue(subject)
        self.assertEqual(self.hook_exit()[0], 0)
        checked_tip, _ = self.store.read()
        code, err = self.hook_exit()
        self.assertEqual(code, 2, err)
        self.assertIn("protected Director decision", err)
        self.launch_exit(subject)
        spent_tip, _ = self.store.read()
        self.assertEqual(self.hook_exit()[0], 2)
        self.assertEqual((self.statuses(), self.store.read()[0]), ({permit: "spent"}, spent_tip))
        self.assertNotEqual(checked_tip, spent_tip)

    def test_a_permit_for_another_diff_or_another_approved_version_is_refused_and_unchanged(self):
        stale = self.issue(self.subject(candidate="e" * 64))  # names a diff that is not the current one
        other_version = self.issue(self.subject(version=2))  # names a version that is not the approved one
        tip, _ = self.store.read()
        code, err = self.hook_exit()
        self.assertEqual(code, 2, err)
        self.assertIn("protected Director decision", err)
        self.assertEqual(self.statuses(), {stale: "issued", other_version: "issued"})
        self.assertEqual(self.store.read()[0], tip)

    def test_a_permit_issued_before_the_diff_changed_is_refused(self):
        permit = self.issue(self.subject())
        (self.repo / "a.py").write_text("changed after the decision\n")
        tip, _ = self.store.read()
        self.assertEqual(self.hook_exit()[0], 2)
        self.assertEqual((self.statuses(), self.store.read()[0]), ({permit: "issued"}, tip))

    def rewrite(self, permit, **fields):
        """Re-sign the journal with one permit row altered, as only the journal's own writer could."""
        tip, state = self.store.read()
        state["nativeReviewPermits"][permit].update(fields)
        self.store.append(tip, state)

    def test_an_expired_permit_is_refused_and_not_spent(self):
        permit = self.issue(self.subject())
        self.rewrite(permit, expires=1)
        tip, _ = self.store.read()
        self.assertEqual(self.hook_exit()[0], 2)
        self.assertEqual(self.launch_exit(self.subject()), 3)
        self.assertEqual((self.statuses(), self.store.read()[0]), ({permit: "issued"}, tip))

    def test_a_permit_row_whose_recorded_subject_differs_from_the_request_is_refused(self):
        permit = self.issue(self.subject())
        self.rewrite(permit, subject=self.subject(candidate="e" * 64))
        tip, _ = self.store.read()
        self.assertEqual(self.hook_exit()[0], 2)
        self.assertEqual((self.statuses(), self.store.read()[0]), ({permit: "issued"}, tip))

    def test_with_two_permits_present_only_the_correct_one_is_spent(self):
        right = self.issue(self.subject())
        wrong = self.issue(self.subject(candidate="e" * 64))
        self.assertEqual(self.hook_exit()[0], 0)
        self.assertEqual(self.launch_exit(self.subject()), 0)
        self.assertEqual(self.statuses(), {right: "spent", wrong: "issued"})

    def test_two_concurrent_admissions_spend_the_permit_once(self):
        permit = self.issue(self.subject())
        before, _ = self.store.read()
        hooks = [self.start_hook(), self.start_hook()]
        codes = sorted(self.finish(child)[0] for child in hooks)
        self.assertEqual(codes, [0, 2])
        self.assertEqual(self.statuses(), {permit: "checked"})
        launches = [self.start_launch(self.subject()), self.start_launch(self.subject())]
        results = sorted(self.finish(child)[0] for child in launches)
        self.assertEqual(results[0], 0)
        self.assertNotEqual(results[1], 0)
        self.assertEqual(self.statuses(), {permit: "spent"})
        self.assertNotEqual(before, self.store.read()[0])


if __name__ == "__main__":
    unittest.main()
