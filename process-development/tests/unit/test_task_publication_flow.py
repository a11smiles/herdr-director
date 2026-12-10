"""publish_task: the new-PR, existing-PR and corrected-handoff publication paths."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime import task_publication as tp

real_run = subprocess.run
HEAD = "a" * 40
REF = "refs/heads/issue-7"


class PublishFlow(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.pr_dir, self.qa_dir = self.dir / "pr", self.dir / "qa"
        self.remote = {}          # ref -> sha seen by ls-remote on origin
        self.calls = []
        self.fence = Mock()

    def state(self, body="Closes #7\n\nQA passed", prior=None, evidence=None, started=None):
        qa = save_bytes(self.qa_dir, json.dumps(dict(issue=7, head=HEAD, report="QA passed")).encode())
        pr = save_bytes(self.pr_dir, json.dumps(dict(issue=7, head=HEAD, qa=qa, branch="issue-7",
                                                    title="[api] Seven", body=body)).encode())
        ok = dict(status="settled", disposition="approved", inputHead=HEAD)
        action = dict(ok, stage="completion", issue=7, assessment=pr)
        if evidence:
            action["metadataEvidence"] = evidence
        task = dict(stage="publish-task-pr", active=None, prReceipt="arch", qaReceipt="qa")
        if prior:
            task["publication"] = prior
        if started:
            task["started"] = started
        return dict(tasks={"7": task}, actions=dict(arch=action, qa=dict(ok, assessment=qa))), pr

    def git(self, root, *args):
        self.calls.append(args)
        if args[:1] == ("remote",):
            return "file:///origin"
        if args[:2] == ("ls-remote", "--refs"):
            if args[2] == "origin":
                ref = args[3]
                return f"{self.remote[ref]}\t{ref}" if ref in self.remote else ""
            return "x\trefs/notes/agent" if self.notes else ""
        if args[:1] == ("push",):
            self.remote[REF] = HEAD
        return ""

    notes = False
    stderr = b""
    trusted = "main"

    def publish(self, state, lookups, opener_rc=0, source=None, **kw):
        @contextmanager
        def checkout(binding):
            yield dict(branch=self.trusted, project={}, root=str(self.dir))
        opened = []

        def runner(cmd, **k):
            if cmd[0] == "git":
                return real_run(cmd, **k)
            opened.append(cmd)
            return subprocess.CompletedProcess(cmd, opener_rc, b"o", self.stderr)
        lookup = Mock(side_effect=lookups)
        with patch.object(tp, "review_checkout", checkout), patch.object(tp, "git", self.git), \
                patch.object(tp, "registered_program", return_value="/bin/opener"), \
                patch.object(tp.subprocess, "run", runner):
            try:
                result = tp.publish_task(dict(slug="o/r", branch="main"), state, 7,
                                         source or dict(revision=HEAD, repository="/src"), self.pr_dir, self.qa_dir,
                                         self.fence, lookup=lookup, verify=kw.pop("verify", Mock()),
                                         confirm_issue=kw.pop("confirm", Mock()), update=kw.pop("update", Mock()), **kw)
            except Refused as error:
                return error, opened
        return result, opened

    def pull(self, body="Closes #7\n\nQA passed", head=HEAD, pr=44, state="open"):
        return dict(pr=pr, head=head, body=body, state=state, merged=False)


class PublishTaskTests(PublishFlow):
    def test_a_new_task_pr_is_pushed_opened_and_read_back_before_it_is_reported(self):
        state, pr = self.state()
        verify = Mock()
        result, opened = self.publish(state, [None, self.pull()], verify=verify)
        self.assertEqual(result, dict(pr=44, head=HEAD, merged=False, handoff=pr))
        self.assertEqual(opened[0][0:2], ["/bin/opener", "7"])
        self.assertEqual(opened[0][2], "[api] Seven")
        self.assertIn(("push", "origin", HEAD + ":" + REF), self.calls)
        verify.assert_called_once()
        self.assertEqual(self.remote[REF], HEAD)
        refusals = {
            "opener exit": (dict(opener_rc=2), [None, self.pull()], "needs readback"),
            "body drift": (dict(), [None, self.pull(body="Closes #7\n\nQA passed edited")], "differs from its authorized"),
            "closed pr": (dict(), [self.pull(state="closed")], "closed PR"),
            "other head": (dict(), [None, self.pull(head="b" * 40)], "differs from its authorized"),
        }
        for name, (kw, lookups, text) in refusals.items():
            with self.subTest(name):
                self.remote.clear()
                error, _ = self.publish(self.state()[0], lookups, **kw)
                self.assertIsInstance(error, Refused)
                self.assertRegex(str(error), text)

    def test_branch_ownership_and_writer_races_refuse_before_changing_the_remote(self):
        state, _ = self.state()
        self.remote[REF] = "c" * 40
        error, opened = self.publish(state, [None])
        self.assertRegex(str(error), "another writer")
        self.assertEqual(opened, [])
        self.assertFalse([c for c in self.calls if c[0] == "push"])
        self.remote.clear()
        state["tasks"]["7"]["started"] = dict(branch="other")
        error, _ = self.publish(state, [None])
        self.assertRegex(str(error), "branch authorized")
        state["tasks"]["7"].pop("started")
        self.trusted = "issue-7"
        error, _ = self.publish(state, [None])
        self.assertRegex(str(error), "protected branch")

    def test_an_open_pr_is_reused_and_a_corrected_handoff_amends_only_the_handoff_difference(self):
        state, pr = self.state()
        self.remote[REF] = HEAD
        existing = self.pull()
        result, opened = self.publish(state, [existing, existing])
        self.assertEqual((result["pr"], opened), (44, []))
        self.assertFalse([c for c in self.calls if c[0] == "push"])
        # corrected handoff: the old receipt is retained, the owner's note survives, the PR body is rewritten
        old_state, old_pr = self.state(body="Closes #7\n\nQA passed\nOLD\n1\n2\n3\n4\n")
        new_state, new_pr = self.state(body="Closes #7\n\nQA passed\nNEW\n1\n2\n3\n4\n")
        prior = dict(handoff=old_pr, pr=44, head=HEAD)
        new_state["tasks"]["7"]["publication"] = prior
        current = self.pull(body="Closes #7\n\nQA passed\nOLD\n1\n2\n3\n4\nowner note\n")
        amended = "Closes #7\n\nQA passed\nNEW\n1\n2\n3\n4\nowner note\n"
        update = Mock()
        corrected = dict(current, body=amended)
        result, _ = self.publish(new_state, [current, dict(current), corrected], update=update)
        self.assertNotIsInstance(result, Refused, result)
        self.assertEqual(result["handoff"], new_pr)
        update.assert_called_once_with(dict(slug="o/r", branch="main"), 44, amended)
        error, _ = self.publish(new_state, [self.pull(pr=99)])
        self.assertRegex(str(error), "retain the original")


class DescriptionAndRepairTests(PublishFlow):
    def test_update_description_patches_the_pull_request_and_refuses_a_failed_edit(self):
        seen = []

        def gh(cmd, **kw):
            seen.append((cmd, kw["input"]))
            return subprocess.CompletedProcess(cmd, rc[0], "", "")
        for rc, ok in (([0], True), ([1], False)):
            with self.subTest(ok=ok), patch.object(tp.subprocess, "run", gh):
                if ok:
                    tp.update_description(dict(slug="o/r"), 44, "new body")
                else:
                    with self.assertRaisesRegex(Refused, "needs readback"):
                        tp.update_description(dict(slug="o/r"), 44, "new body")
        self.assertEqual(seen[0][0][:5], ["gh", "api", "--method", "PATCH", "repos/o/r/pulls/44"])
        self.assertEqual(json.loads(seen[0][1]), dict(body="new body"))

    def test_metadata_repair_and_agent_notes_publish_only_against_the_original_pr(self):
        old_state, old_pr = self.state()
        state, new_pr = self.state(body="Closes #7\n\nQA passed\nrepaired", evidence="e" * 64)
        existing = self.pull()
        update, verify = Mock(), Mock()
        details = dict(pr=44, body="Closes #7\n\nQA passed")
        task = state["tasks"]["7"]
        # no prior publication handoff: the repair has nothing to correct
        error, _ = self.publish(state, [existing])
        self.assertRegex(str(error), "original open PR")
        task["publication"] = dict(handoff=old_pr, pr=44, head=HEAD)
        with patch.object(tp, "verify_correction", return_value=dict(details, pr=45)):
            error, _ = self.publish(state, [existing])
        self.assertRegex(str(error), "different PR")
        with patch.object(tp, "verify_correction", return_value=details), \
                patch.object(tp, "merge_correction", return_value="Closes #7\n\nQA passed\nmerged"):
            result, _ = self.publish(state, [existing, existing, dict(existing, body="Closes #7\n\nQA passed\nmerged")],
                                     update=update, verify=verify)
            self.assertEqual(result["handoff"], new_pr)
            update.assert_called_once()
            error, _ = self.publish(state, [existing, dict(existing, head="b" * 40)])
            self.assertRegex(str(error), "changed before publishing")
            error, _ = self.publish(state, [existing, existing, existing], update=update)
            self.assertRegex(str(error), "hosted readback")
        # shared agent notes are pushed once the branch is verified; a noisy push becomes a saved warning
        plain, _ = self.state()
        self.notes, self.remote[REF] = True, HEAD
        source = dict(revision=HEAD, repository="/src", verifiedHistory=True)
        for stderr, warns in ((b"", False), (b"warn", True)):
            with self.subTest(stderr=stderr):
                self.stderr = stderr
                result, _ = self.publish(plain, [existing, existing], source=source)
            self.assertEqual("notesWarning" in result, warns)


class AdvanceTests(unittest.TestCase):
    def setUp(self):
        from test_effects import MemoryStore
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = scratch.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r", tasks={})
        self.cfg = dict(machine="m", witness=self.dir + "/head", worktree=self.dir,
                        targets=dict(completion=dict(role="application-architect", harness="claude")))
        patches = [patch.object(tp, "project_binding", return_value=dict(slug="o/r")),
                   patch.object(tp, "advance_migrations"), patch.object(tp, "link_task"),
                   patch.object(tp, "check_iteration")]
        self.mocks = {p.attribute: p.start() for p in patches}
        for p in patches:
            self.addCleanup(p.stop)

    def job(self, enabled=True, **kw):
        job = tp.TaskPublication(self.cfg, self.store, lambda: enabled, **kw)
        self.addCleanup(job.close)
        return job

    def task(self, **fields):
        self.store.state["tasks"]["7"] = dict(dict(stage="publish-task-pr", active=None), **fields)
        return self.store.state["tasks"]["7"]

    def test_publication_records_the_receipt_or_imports_a_landed_task_and_isolates_failures(self):
        self.task()
        source = Mock()
        job = self.job()
        job.advance(publish=Mock(return_value=dict(pr=44, head=HEAD, merged=False)), materialize=source)
        task = self.store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["publication"]["pr"]), ("verify-task-completion", 44))
        # a task that already landed upstream is imported rather than published again
        self.task()
        with patch.object(tp, "import_landed_task") as landed:
            job.advance(publish=Mock(return_value=dict(pr=44, head=HEAD, merged=True)), materialize=source)
        landed.assert_called_once_with(self.store, "m", dict(slug="o/r"), 7, 44, HEAD)
        self.assertEqual(self.store.state["tasks"]["7"]["stage"], "publish-task-pr")
        # one failing task records its error once and the stale error clears after success
        job.advance(publish=Mock(side_effect=ValueError("boom")), materialize=source)
        error = self.store.state["tasks"]["7"]["publicationError"]
        self.assertEqual((error["stage"], error["error"]), ("publish-task-pr", "ValueError"))
        tip = self.store.tip
        job.advance(publish=Mock(side_effect=ValueError("boom")), materialize=source)
        self.assertEqual(self.store.tip, tip)
        job.advance(publish=Mock(return_value=dict(pr=44, head=HEAD, merged=False)), materialize=source)
        self.assertIsNone(self.store.state["tasks"]["7"]["publicationError"])

    def test_a_project_start_is_checked_and_receipted_or_its_resource_recheck_is_measured(self):
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p")
        start, check = Mock(return_value=dict(plan="p", branch="issue-7")), Mock()
        job = self.job(check_start=check)
        job.advance(start=start, materialize=Mock())
        check.assert_called_once_with(7)
        self.assertEqual(self.store.state["tasks"]["7"]["started"]["branch"], "issue-7")
        # the iteration check is the fallback and the recheck needs an admission callback
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p", recheckClaims=True)
        self.job().advance(start=start, materialize=Mock())
        self.mocks["check_iteration"].assert_called_once()
        self.assertEqual(self.store.state["tasks"]["7"]["publicationError"]["error"], "Refused")
        admission = Mock(return_value=dict(requiresStart=True, remeasured=True))
        self.job(admission=admission).advance(start=start, materialize=Mock())
        task = self.store.state["tasks"]["7"]
        self.assertEqual((task["launchAdmission"]["remeasured"], task["recheckClaims"]), (True, False))

    def test_completion_checks_advance_complete_security_and_skip_foreign_state(self):
        self.task(stage="verify-task-completion", prReceipt="r")
        security = Mock(return_value=dict(securityReview=True))
        result = dict(next="review-task-security", head=HEAD)
        self.store.state["tasks"]["7"]["completionCheck"] = result
        self.job(security=security).advance(complete=Mock(return_value=result))
        self.assertTrue(self.store.state["tasks"]["7"]["securityReview"])
        self.job().advance(complete=Mock(return_value=dict(next="complete", head=HEAD)))
        self.assertEqual(self.store.state["tasks"]["7"]["stage"], "complete")
        with patch.object(tp, "security_correction", return_value=dict(securityFix=1)):
            self.task(stage="verify-task-completion", prReceipt="r")
            self.job().advance(complete=Mock(return_value=dict(next="x", failed=["security"], head=HEAD)))
        self.assertEqual(self.store.state["tasks"]["7"]["securityFix"], 1)
        # disabled, foreign-owner and foreign-checkout states do nothing or refuse
        tip = self.store.tip
        self.job(enabled=False).advance(complete=Mock(side_effect=AssertionError))
        self.store.state["owner"] = dict(machine="other")
        self.job().advance(complete=Mock(side_effect=AssertionError))
        self.assertEqual(self.store.tip, tip)
        self.store.state["owner"] = dict(machine="m")
        self.store.state["project"] = "x/y"
        with self.assertRaisesRegex(Refused, "another registered checkout"):
            self.job().advance()

    def test_pending_links_and_creates_are_driven_and_poll_reports_a_failed_run_once(self):
        self.store.state.update(pendingTaskLinks={"3": 8}, pendingTaskCreates={"3": {}, "4": {}})
        creates = []

        def complete(cfg, store, binding, parent, enabled):
            creates.append(parent)
            if parent == 4:
                raise Refused("nope")
        job = self.job()
        with patch.object(tp, "requirement_lock") as lock, patch.object(tp, "complete_create", complete), \
                patch.object(tp.sys, "stderr") as err:
            lock.return_value.__enter__ = Mock()
            lock.return_value.__exit__ = Mock(return_value=False)
            job.advance()
        self.mocks["link_task"].assert_called_once_with(self.cfg, self.store, dict(slug="o/r"), 3, 8, job.enabled)
        self.assertEqual(creates, [3, 4])
        self.assertIn("Requirement #4 Task creation: nope", "".join(c.args[0] for c in err.write.call_args_list))
        # poll runs advance in the worker thread, waits for the interval, then reports the failure once
        failing = Mock(side_effect=RuntimeError("x"))
        job.advance = failing
        with patch.object(tp.sys, "stderr") as err:
            job.poll()
            first = job.future
            first.exception()
            job.poll()                      # interval not elapsed: nothing new is submitted
            self.assertIs(job.future, first)
            job.next_at = 0
            job.poll()
            job.future.exception()
        self.assertIn("Task publication pending RuntimeError", "".join(c.args[0] for c in err.write.call_args_list))
        self.assertEqual(failing.call_count, 2)
