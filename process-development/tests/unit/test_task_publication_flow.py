"""publish_task: the new-PR, existing-PR and corrected-handoff publication paths."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import io
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan, save_bytes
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
        if args[:1] == ("rev-parse",) and args[1].startswith("refs/remotes/origin/"):
            return self.remote.get(REF, "")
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

    def test_metadata_repair_publishes_only_against_the_original_pr(self):
        old_state, old_pr = self.state()
        state, new_pr = self.state(body="Closes #7\n\nQA passed\nrepaired", evidence="e" * 64)
        handoff = json.loads(read_plan(self.pr_dir, new_pr))
        existing = self.pull()
        update, verify = Mock(), Mock()
        details = dict(pr=44, body="Closes #7\n\nQA passed")
        prior = dict(handoff=old_pr, pr=44, head=HEAD)
        def repair(lookups, existing=existing, prior=prior, correction=True, **kw):
            context = dict(action=state["actions"]["arch"], handoff=handoff, existing=existing, prior=prior,
                           storage=self.pr_dir, correction=correction)
            return tp.republish_metadata(dict(slug="o/r", branch="main"), 7, context, self.fence,
                                         lookup=Mock(side_effect=lookups), verify=kw.get("verify", verify),
                                         update=kw.get("update", update))
        # no prior publication handoff, a moved head or another PR: the repair has nothing to correct
        for name, args in (("no handoff", dict(prior={}, correction=None)), ("no pr", dict(existing=None)),
                           ("moved head", dict(existing=dict(existing, head="b" * 40))),
                           ("other pr", dict(prior=dict(prior, pr=45)))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "original open PR"):
                repair([], **args)
        with patch.object(tp, "verify_correction", return_value=dict(details, pr=45)), \
                self.assertRaisesRegex(Refused, "different PR"):
            repair([])
        merged = "Closes #7\n\nQA passed\nmerged"
        with patch.object(tp, "verify_correction", return_value=details), \
                patch.object(tp, "merge_correction", return_value=merged):
            result = repair([existing, dict(existing, body=merged)])
            self.assertEqual(result, dict(pr=44, head=HEAD, merged=False, handoff=new_pr))
            update.assert_called_once_with(dict(slug="o/r", branch="main"), 44, merged)
            verify.assert_called_once()
            with self.assertRaisesRegex(Refused, "changed before publishing"):
                repair([dict(existing, head="b" * 40)])
            with self.assertRaisesRegex(Refused, "hosted readback"):
                repair([existing, existing], update=Mock())
        with patch.object(tp, "verify_correction", return_value=details), \
                patch.object(tp, "merge_correction", return_value=existing["body"]):
            update.reset_mock()
            repair([existing, existing])
            update.assert_not_called()

    def test_shared_agent_notes_are_pushed_once_and_a_noisy_push_becomes_a_saved_warning(self):
        source = dict(revision=HEAD, repository="/src", verifiedHistory=True)
        def share(source=source, stderr=b"", code=0):
            self.stderr = stderr
            def runner(cmd, **k):
                return subprocess.CompletedProcess(cmd, code, b"o", stderr)
            with patch.object(tp, "git", self.git), patch.object(tp.subprocess, "run", runner):
                return tp.share_task_notes(self.dir, source, self.pr_dir, self.fence)
        self.notes = False
        self.assertIsNone(share())
        self.assertIsNone(share(dict(source, verifiedHistory=False)))
        self.notes = True
        self.assertIsNone(share())
        warning = share(stderr=b"warn")
        self.assertIn(b"warn", read_plan(self.pr_dir, warning))
        self.assertTrue(read_plan(self.pr_dir, share(code=1)))
        self.assertEqual(self.fence.call_count, 3)
        self.assertIn(("config", "user.name", "Process"), self.calls)

    def test_a_task_branch_is_pushed_only_when_absent_or_an_ancestor_of_the_approved_head(self):
        def push(task=None, existing=None, correction=False, remote=None, after=None):
            self.remote.clear()
            self.remote.update(remote or {})
            self.calls.clear()
            def git(root, *args):
                result = self.git(root, *args)
                if args[:1] == ("push",) and after is not None:
                    self.remote[REF] = after
                return result
            with patch.object(tp, "git", git):
                tp.push_task_branch(self.dir, task or {}, existing, correction, HEAD, REF, self.fence)
            return [c[0] for c in self.calls]
        self.assertIn("push", push())
        self.assertNotIn("push", push(remote={REF: HEAD}))
        previous = dict(launchAdmission=dict(source=dict(ref="refs/pull/44/head")))
        existing = self.pull(head="c" * 40)
        self.assertEqual(push(previous, existing, remote={REF: "c" * 40}).count("fetch"), 1)
        self.assertIn("merge-base", push(previous, existing, remote={REF: "c" * 40}))
        self.assertIn("push", push({}, existing, True, {REF: "c" * 40}))
        for name, args, text in (("foreign", dict(remote={REF: "d" * 40}), "another writer"),
                                 ("not the existing head", dict(task=previous, existing=existing, remote={REF: "d" * 40}), "another writer"),
                                 ("not this PR", dict(task={}, existing=existing, remote={REF: "c" * 40}), "another writer"),
                                 ("readback", dict(after="e" * 40), "readback differs")):
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                push(**args)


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
        self.assertEqual(error["stage"], "publish-task-pr")
        self.assertRegex(error["error"], r"^ValueError at task_publication\.py:\d+ in \w+$")
        tip = self.store.tip
        job.advance(publish=Mock(side_effect=ValueError("boom")), materialize=source)
        self.assertEqual(self.store.tip, tip)
        job.advance(publish=Mock(return_value=dict(pr=44, head=HEAD, merged=False)), materialize=source)
        self.assertIsNone(self.store.state["tasks"]["7"]["publicationError"])
        # a start's file claim is remeasured before the journal writers are held, and recorded with them held
        from contextlib import contextmanager
        held = []
        @contextmanager
        def hold():
            held.append("in")
            yield
            held.append("out")
        self.store.hold = hold
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p", recheckClaims=True)
        admission = Mock(side_effect=lambda *a: dict(requiresStart=True, at=list(held)))
        self.job(admission=admission, check_start=Mock()).advance(materialize=source)
        task = self.store.state["tasks"]["7"]
        self.assertEqual((task["launchAdmission"]["at"], task["recheckClaims"], held), ([], False, ["in", "out"]))

    def test_a_task_whose_record_moves_during_the_pass_is_taken_from_the_record_as_it_is_and_never_counted_as_refused(self):
        self.task()
        self.store.state["tasks"]["8"] = dict(stage="publish-task-pr", active=None)
        job = self.job()
        source = Mock()

        def first(*args, **kwargs):
            # Another writer settles a stage of Task #8 while Task #7 is published.
            self.store.state["tasks"]["8"]["ownerTurns"] = dict(qa=1)
            return dict(pr=44, head=HEAD, merged=False)
        published = Mock(side_effect=lambda binding, state, issue, *a, **k: first() if issue == 7 else dict(pr=45, head=HEAD, merged=False))
        with patch.object(tp, "FRESH_AFTER", -1):
            job.advance(publish=published, materialize=source)
        self.assertEqual([self.store.state["tasks"][key]["publication"]["pr"] for key in ("7", "8")], [44, 45])
        # A step that finds its record moved is neither said nor recorded as an error: the next pass reads it again.
        del self.store.state["tasks"]["8"]
        moved = Mock(side_effect=tp.RecordMoved("PR publication's Task record moved while the step ran"))
        self.task(stage="publish-task-pr")
        with patch("sys.stderr", io.StringIO()) as log:
            job.advance(publish=moved, materialize=source)
        self.assertEqual((log.getvalue(), self.store.state["tasks"]["7"].get("publicationError")), ("", None))

    def test_every_pass_looks_at_the_host_condition_and_a_refusal_of_that_look_is_said_once_and_blocks_no_task(self):
        self.task()
        job = self.job()
        with patch("kit.runtime.host_refusal.return_stranded") as stranded, \
                patch("kit.runtime.host_refusal.sweep", side_effect=Refused("GitHub unavailable")) as sweep, \
                patch("sys.stderr", io.StringIO()) as log:
            job.advance(publish=Mock(return_value=dict(pr=44, head=HEAD, merged=False)), materialize=Mock())
            job.advance(publish=Mock(return_value=dict(pr=44, head=HEAD, merged=False)), materialize=Mock())
        self.assertEqual((stranded.call_count, sweep.call_count), (2, 2))
        self.assertEqual(log.getvalue().count("Host refusal pending"), 1)
        self.assertEqual(self.store.state["tasks"]["7"]["publication"]["pr"], 44)

    def reopening(self, **fields):
        return self.task(stage="verify-task-completion", publication=dict(pr=456, head=HEAD, merged=False), **fields)

    def test_the_marker_is_in_the_journal_before_the_pull_request_is_closed_so_a_concurrent_reader_can_see_it(self):
        self.reopening()
        job = self.job()
        seen = []

        def route(binding, state, issue, storage, result, *, rerun, reran, ready, reopen, member):
            reopen("o/r", 456)
            return dict(checksReopened=dict(head=HEAD, at=5), checksReopening=None)
        def close(slug, pr, value, **kwargs):
            # What another reader of the journal sees at the moment the pull request is closed or opened.
            seen.append((value, dict(self.store.read()[1]["tasks"]["7"]).get("checksReopening")))
            return Mock(returncode=0)
        turn = self.turn(job)
        with patch.object(tp.gate_findings, "route", route), patch.object(tp.gate_findings, "set_pull_state", close):
            job._gate_findings(turn, dict(failed=["checks"], head=HEAD))
        self.assertEqual(seen, [("closed", dict(head=HEAD, at=seen[0][1]["at"])), ("open", dict(head=HEAD, at=seen[0][1]["at"]))])

    def test_a_pull_request_left_closed_between_the_two_calls_is_opened_by_the_next_pass_and_every_pass_after(self):
        self.reopening(checksReopening=dict(head=HEAD, at=5))
        job = self.job()
        opened = Mock(side_effect=[Refused("GitHub unavailable"), None])
        closed = dict(state="closed", merged_at=None)
        with patch.object(tp, "query", return_value=closed), patch.object(tp.gate_findings, "open_pull", opened), \
                patch("sys.stderr", io.StringIO()) as log:
            job.advance(materialize=Mock())
            self.assertEqual(self.store.state["tasks"]["7"]["checksReopening"], dict(head=HEAD, at=5))
            self.assertIn("still closed, opened again every pass", log.getvalue())
            job.advance(materialize=Mock())
        self.assertEqual((opened.call_count, self.store.state["tasks"]["7"]["checksReopening"]), (2, None))
        # A marker whose pull request is open again, or merged, is only cleared.
        self.reopening(checksReopening=dict(head=HEAD, at=5))
        with patch.object(tp, "query", return_value=dict(state="open", merged_at=None)), patch.object(tp.gate_findings, "open_pull", opened):
            job.advance(materialize=Mock())
        self.assertEqual((opened.call_count, self.store.state["tasks"]["7"]["checksReopening"]), (2, None))

    def test_a_task_whose_pull_request_a_train_record_includes_is_a_train_member_and_an_unreadable_record_counts_as_one(self):
        job = self.job()
        task = dict(publication=dict(pr=456, head=HEAD))
        record = dict(included=[dict(pr=456, head=HEAD)])
        with patch("kit.runtime.review_repair.train_records", return_value=[(".build-evidence", {})]), \
                patch("kit.runtime.review_repair.repair_record", return_value=("d", record)):
            self.assertTrue(job._on_train({}, task))
            self.assertFalse(job._on_train({}, dict(publication=dict(pr=457, head=HEAD))))
        with patch("kit.runtime.review_repair.train_records", side_effect=OSError("gone")):
            self.assertTrue(job._on_train({}, task))

    def turn(self, job, key="7", funcs=None):
        state = self.store.read()[1]
        task = state["tasks"][key]
        return tp._Turn(binding=dict(slug="o/r"), state=state, key=key, task=task, issue=int(key),
                        witness=Path(self.dir) / "head", starting=False, funcs=funcs or {}, measured_tip=None,
                        fence=job._fence(state, key, task))

    def test_a_project_start_is_checked_and_receipted_or_its_resource_recheck_is_measured(self):
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p")
        start, check = Mock(return_value=dict(plan="p", branch="issue-7")), Mock()
        job = self.job(check_start=check)
        changes = job._start_changes(self.turn(job, funcs=dict(start=start, materialize=Mock())))
        check.assert_called_once_with(7)
        self.assertEqual(changes["started"]["branch"], "issue-7")
        # the iteration check is the fallback and the recheck needs an admission callback
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p", recheckClaims=True)
        job = self.job()
        with self.assertRaisesRegex(Refused, "development resource check unavailable"):
            job._start_changes(self.turn(job, funcs=dict(start=start, materialize=Mock())))
        self.mocks["check_iteration"].assert_called_once()
        admission = Mock(return_value=dict(requiresStart=True, remeasured=True))
        job = self.job(admission=admission)
        turn = self.turn(job, funcs=dict(start=start, materialize=Mock()))
        self.assertIsNone(job._start_changes(turn))   # recorded by the step itself, on the head its claims were checked on
        recorded = self.store.state["tasks"]["7"]
        self.assertEqual((recorded["launchAdmission"]["remeasured"], recorded["recheckClaims"]), (True, False))
        self.assertEqual(turn.measured_tip+1, self.store.tip)

    def test_a_refused_start_is_said_tried_again_and_stopped_when_it_stands(self):
        import contextlib
        import io
        from kit.runtime import plan_limit
        from kit.runtime.stop_rulings import STOP
        self.store.state.update(epoch=1, actions=dict(lead=dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1)),
                                issueTeams={"7": "lead"}, stages={})
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p")
        refuse = Mock(side_effect=Refused("project start command refused Task 7 (exit 3, log none)"))
        job, heard, clock = self.job(check_start=Mock()), io.StringIO(), [1000]
        with patch.object(tp.time, "time", side_effect=lambda: clock[0]), contextlib.redirect_stderr(heard):
            for clock[0] in (1000, 1060, 1000 + tp.START_BOUND - 1):
                job.advance(start=refuse, materialize=Mock())
            task = self.store.state["tasks"]["7"]
            self.assertEqual((refuse.call_count, task["stage"], task["publicationError"]["since"]), (3, "development", 1000))
            self.assertEqual(heard.getvalue().count("Task #7 start refused at development: Refused project start command refused"), 1)
            clock[0] = 1000 + tp.START_BOUND
            job.advance(start=refuse, materialize=Mock())
        task = self.store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["ownerDecision"]["governor"], task["ownerDecision"]["resume"]), ("owner-decision", STOP, "development"))
        self.assertIn("has been refused for 10 minutes (project start command refused Task 7", task["ownerDecision"]["reason"])
        self.assertEqual(task["ownerDecision"]["refused"], "start")
        self.assertEqual(self.store.state["actions"]["lead"]["disposition"], "owner-decision")
        self.assertIn("Task #7 stopped for a Governor ruling", heard.getvalue())
        # A plan hand-off the process published under a review that then approved is withdrawn before the start.
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p")
        self.store.state["planLimitHandoffs"] = {"7": dict(status="complete", digest="d", comment=1)}
        board, start = ["Needs Review"], Mock(return_value=dict(plan="p", branch="issue-7"))
        binding = dict(slug="o/r", project=dict(review=dict(queue=dict(needsReviewStatus="Needs Review"))))
        with patch.object(tp, "project_binding", return_value=binding), contextlib.redirect_stderr(heard):
            job = self.job(check_start=Mock())
            with patch.object(plan_limit.withdraw_limit, "__kwdefaults__", dict(status=lambda *a: board[0],
                              write=lambda binding, issue, target, fence: board.__setitem__(0, target))):
                job.advance(start=start, materialize=Mock())
                self.assertEqual((board, start.call_count, "planLimitHandoffs" in self.store.state), (["Planned"], 0, False))
                job.advance(start=start, materialize=Mock())
        self.assertEqual(self.store.state["tasks"]["7"]["started"]["branch"], "issue-7")

    def test_a_start_refused_for_changed_criteria_returns_the_task_to_its_plan_at_once_with_no_ruling(self):
        import contextlib
        import io
        from kit.runtime.task_start import CriteriaChanged
        plans = Path(self.dir) / "head.plans"
        digest = save_bytes(plans, ("## Criterion 1\n> Return the result.\nBuild it.\n\n## Scope\n- `a.py`\n").encode())
        self.store.state.update(stages={"7/plan": ["p1"]}, actions=dict(p1=dict(id="p1", issue=7, status="settled")), landedTasks={})
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan=digest,
                  criteria=["Return the result."], resources=dict(files=["a.py"], sql=False, heavy=False))
        refuse = Mock(side_effect=CriteriaChanged(["Return the result.", "It matches its prototype."]))
        heard = io.StringIO()
        with patch.object(tp.time, "time", return_value=1000), contextlib.redirect_stderr(heard):
            self.job(check_start=Mock()).advance(start=refuse, materialize=Mock())
        task = self.store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["criteria"][1], "approvedPlan" in task, task["processFaultTurns"], "ownerDecision" in task),
                         ("plan", "It matches its prototype.", False, ["p1"], False))
        self.assertIn("Added criterion 2: It matches its prototype.", heard.getvalue())
        self.assertNotIn("stopped for a Governor ruling", heard.getvalue())

    def test_a_start_behind_files_another_task_edits_waits_by_name_and_is_never_stopped(self):
        import contextlib
        import io
        from kit.runtime.admission import FilesHeld
        self.task(stage="development", launchAdmission=dict(requiresStart=True), approvedPlan="p")
        refuse = Mock(side_effect=FilesHeld("write scope overlaps task #456", {"a"}))
        job, heard, clock = self.job(check_start=Mock()), io.StringIO(), [1000]
        with patch.object(tp.time, "time", side_effect=lambda: clock[0]), contextlib.redirect_stderr(heard):
            for clock[0] in (1000, 1000 + tp.START_BOUND, 1000 + 5 * tp.START_BOUND):
                job.advance(start=refuse, materialize=Mock())
        task = self.store.state["tasks"]["7"]
        self.assertEqual((refuse.call_count, task["stage"], task["publicationError"]["since"]), (3, "development", 1000))
        self.assertIn("write scope overlaps task #456", heard.getvalue())
        self.assertNotIn("stopped for a Governor ruling", heard.getvalue())

    def test_completion_checks_advance_complete_and_security(self):
        self.task(stage="verify-task-completion", prReceipt="r")
        security = Mock(return_value=dict(securityReview=True))
        result = dict(next="review-task-security", head=HEAD)
        self.store.state["tasks"]["7"]["completionCheck"] = result
        job = self.job(security=security)
        changes = job._completion_changes(self.turn(job, funcs=dict(complete=Mock(return_value=result))))
        # The review it owes is reserved by the step, once, after the answer is recorded (_reserve_review), not here.
        self.assertEqual((changes["completionCheck"]["next"], security.call_count), ("review-task-security", 0))
        self.assertTrue(job._review_owed(changes))
        job = self.job()
        changes = job._completion_changes(self.turn(job, funcs=dict(complete=Mock(return_value=dict(next="complete", head=HEAD)))))
        self.assertEqual(changes["stage"], "complete")
        with patch.object(tp, "security_correction", return_value=dict(securityFix=1)):
            self.task(stage="verify-task-completion", prReceipt="r")
            changes = job._completion_changes(self.turn(
                job, funcs=dict(complete=Mock(return_value=dict(next="x", failed=["security"], head=HEAD)))))
        self.assertEqual(changes["securityFix"], 1)
        self.assertEqual(changes["completionCheck"]["failed"], ["security"])

    def test_a_security_review_with_no_turn_left_parks_the_task_for_a_ruling_in_the_first_pass_and_says_so_once(self):
        # Tasks #433 and #366: completion check next review-task-security, five security turns used, the review refused
        # with BudgetExhausted every pass and only said as "publication held" until a 30-minute bound.
        import contextlib
        import io
        from kit.runtime.dispatch import BudgetExhausted
        from kit.runtime.stop_rulings import STOP, spent_stage
        self.store.state.update(epoch=1, actions=dict(lead=dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1)),
                                issueTeams={"7": "lead"}, stages={})
        check = dict(next="review-task-security", head=HEAD, pr=44)
        self.task(stage="verify-task-completion", prReceipt="r", publication=dict(pr=44, head=HEAD, merged=False), completionCheck=check)
        security = Mock(side_effect=BudgetExhausted("stage limit reached"))
        job, heard = self.job(security=security), io.StringIO()
        with contextlib.redirect_stderr(heard):
            for _ in range(3):
                job.advance(complete=Mock(return_value=check), materialize=Mock())
        task = self.store.state["tasks"]["7"]
        own = task["ownerDecision"]
        self.assertEqual((security.call_count, task["stage"], own["governor"], own["resume"], spent_stage(own)),
                         (1, "owner-decision", STOP, "verify-task-completion", "security"))
        self.assertEqual(self.store.state["actions"]["lead"]["disposition"], "owner-decision")
        self.assertEqual(heard.getvalue().count("stopped for a Governor ruling: its security stage has no turn left"), 1)

    def test_a_disabled_foreign_or_misregistered_publication_does_nothing_or_refuses(self):
        self.task(stage="verify-task-completion", prReceipt="r")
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
            job._follow_up(dict(slug="o/r"), self.store.state)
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
