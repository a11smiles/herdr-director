"""What a worker's private grant contains for its stage, and the guard rails on receipts read back from it."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
import unittest.mock
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.worker_receipts import (ReceiptCollector, action_area, issue_grant, load_review, receive, source_for,
                                         verify_pr_handoff, verify_qa_report)

from test_effects import MemoryStore


PLAN = b"## Scope\n\n- `a.py`\n\n## Criterion 1\n\n> Do the one thing.\n\nEdit a.py to do it.\n"
CRITERIA = ["Do the one thing."]


class GrantFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cfg = dict(project="r", machine="m", checkoutRoot=str(self.root), workerImage="image")
        self.counter = 0

    def grant(self, stage, argv=("docker", "run", "image"), cfg=None, **options):
        self.counter += 1
        action = dict(dict(id=("%064x" % self.counter), epoch=1, issue=7, stage=stage), **options.pop("action", {}))
        area = action_area(cfg or self.cfg, action["id"])
        area.mkdir()
        command = issue_grant(cfg or self.cfg, action, list(argv), **options)
        return area / "grant", command


class IssueGrantTests(GrantFixture):
    def test_each_stage_receives_only_the_read_only_inputs_its_assignment_supplies(self):
        grant, command = self.grant("development", base="b" * 40, lane="Standard", action=dict(
            existingPr=81, inputHead="c" * 40, proofAssignment=dict(case="x")), cases=dict(c=1),
            correction=dict(fix="y"), proof_evidence=b"proof", prior_handoff=b"{}")
        assignment = json.loads((grant / "assignment.json").read_text())
        self.assertEqual((assignment["pr"], assignment["head"], assignment["stage"]), (81, "c" * 40, "development"))
        self.assertEqual((grant / "commit-lane").read_text(), "Standard")
        self.assertEqual((grant / "base").read_text(), "b" * 40 + "\n")
        self.assertTrue((grant / "attribution-required").exists())
        for name, expected in (("case-evidence.json", dict(c=1)), ("correction.json", dict(fix="y")),
                               ("proof-assignment.json", dict(case="x"))):
            self.assertEqual(json.loads((grant / name).read_text()), expected)
            self.assertEqual((grant / name).stat().st_mode & 0o777, 0o444)
        self.assertEqual((grant / "proof-evidence.json").read_bytes(), b"proof")
        self.assertEqual((grant / "prior-pr.json").read_bytes(), b"{}")
        self.assertIn("--label", command)
        self.assertTrue(any(part.startswith("--mount") or "target=/run/process-grant" in part for part in command))
        with self.assertRaisesRegex(Refused, "invalid Task risk lane"):
            self.grant("development", base="b" * 40, lane="Critical")
        plain, _ = self.grant("development", base="b" * 40)
        self.assertFalse((plain / "commit-lane").exists())
        self.assertFalse((plain / "case-evidence.json").exists())

    def test_review_stages_receive_the_plan_its_steps_criteria_history_and_qa_inputs(self):
        history = [dict(reviewedPlan=PLAN.decode(), plan="p" * 64, references=["r/1"],
                        finding=dict(kind="criterion-gap", criterion=CRITERIA[0], expected="e", observed="o"))]
        grant, _ = self.grant("plan", plan=PLAN, criteria=CRITERIA, review_history=history, qa=b'{"qa":1}')
        for name in ("plan.md", "review-steps.json", "review-input.json", "criteria.json", "review-history.json",
                     "review-changes.json", "qa.json", "process-worker"):
            self.assertTrue((grant / name).exists(), name)
        self.assertEqual(json.loads((grant / "criteria.json").read_text()), CRITERIA)
        self.assertEqual(len(json.loads((grant / "review-changes.json").read_text())), 1)
        qa, _ = self.grant("qa", plan=PLAN, criteria=CRITERIA, qa_commands=[["pytest"]], review_history=history)
        self.assertEqual(json.loads((qa / "qa-commands.json").read_text()), [["pytest"]])
        self.assertTrue((qa / "review-steps.json").exists())
        for absent in ("review-input.json", "review-changes.json"):
            self.assertFalse((qa / absent).exists(), absent)
        conformance, _ = self.grant("conformance", plan=PLAN, criteria=CRITERIA)
        self.assertTrue((conformance / "review-steps.json").exists())

    def test_filing_refinement_and_coaching_workers_receive_their_grammar_and_attribution_helpers(self):
        grant, _ = self.grant("backlog-filing")
        grammar = json.loads((grant / "filing-format.json").read_text())
        self.assertEqual(set(grammar), {"heading", "nextHeading", "criterion", "conjunction", "outcomeStart"})
        grant, _ = self.grant("refinement")
        self.assertTrue(json.loads((grant / "scope-format.json").read_text()))
        cfg = dict(self.cfg, targets=dict(qa=dict(role="qa-role"), completion=dict(role="pr-role")))
        for stage, role in (("coaching-qa", "qa-role"), ("coaching-metadata", "pr-role")):
            grant, command = self.grant(stage, argv=("docker", "run", "image", "codex"), cfg=cfg)
            source = json.loads((grant / "coaching-source.json").read_text())
            self.assertEqual(source, dict(harness="codex", role=role))
            self.assertIn("--env=PROCESS_ROLE=" + role, command)
            self.assertIn("--env=PROCESS_COACHING_HOME=/tmp", command)
            self.assertTrue((grant / "coaching-events.js").exists())
        grant, command = self.grant("native-review", action=dict(reviewStage="plan"))
        self.assertFalse((grant / "coaching-source.json").exists())
        self.assertEqual(command[command.index("image") - 1:][:1], ["--env=HC_TERMINAL_ID"])


class ReceiptGuardTests(GrantFixture):
    def test_stored_findings_and_task_sources_are_trusted_only_when_they_match_their_receipts(self):
        area = action_area(self.cfg, "a" * 64)
        area.mkdir()
        raw = json.dumps(dict(kind="extra-step")).encode()
        import hashlib
        digest = hashlib.sha256(raw).hexdigest()
        (area / ("finding-" + digest)).write_bytes(raw)
        self.assertEqual(load_review(self.cfg, dict(id="a" * 64, finding=digest)), dict(kind="extra-step"))
        (area / ("finding-" + "0" * 64)).write_bytes(raw)
        for finding, message in (("short", "invalid recorded review finding"), ("0" * 64, "differs from the signed review")):
            with self.subTest(finding), self.assertRaisesRegex(Refused, message):
                load_review(self.cfg, dict(id="a" * 64, finding=finding))
        with self.assertRaisesRegex(Refused, "invalid worker action"):
            action_area(self.cfg, "short")
        cfg = dict(self.cfg, taskSources={"7": dict(repository="/repo", revision="r")})
        state = dict(tasks={"7": {}, "8": dict(launchAdmission=dict(source=dict(ref="refs/heads/main", revision="c" * 40))),
                            "9": dict(artifact="a" * 64)}, actions={"a" * 64: dict(head="h" * 40, issue=9,
                            stage="development", disposition="approved")})
        self.assertEqual(source_for(cfg, state, 7), dict(repository="/repo", revision="r"))
        self.assertTrue(source_for(cfg, state, 9)["repository"].endswith("verified-" + "h" * 40 + ".git"))
        state["actions"]["a" * 64]["issue"] = 8
        with self.assertRaisesRegex(Refused, "does not belong to this task"):
            source_for(cfg, state, 9)
        with patch("kit.runtime.worker_receipts.materialize_source", return_value="materialized") as materialize:
            self.assertEqual(source_for(cfg, state, 8), "materialized")
        materialize.assert_called_once_with(cfg, dict(ref="refs/heads/main", revision="c" * 40))

    def test_a_pr_handoff_and_qa_report_must_match_the_approved_task_head_plan_and_criteria(self):
        qa = dict(assessment="q" * 64, status="settled", disposition="approved", inputHead="h" * 40)
        state = dict(tasks={"7": dict(qaReceipt="qa", artifact="art", approvedPlan="p" * 64, criteria=CRITERIA,
                                      probeContracts=[dict(id="case", caseCheck=True)])},
                     actions=dict(qa=qa, art=dict(head="h" * 40)))
        action = dict(issue=7, inputHead="h" * 40, plan="p" * 64)
        report = dict(issue=7, head="h" * 40, qa="q" * 64, branch="feature/x", title="[T] Title", body="Body")
        verify_pr_handoff(state, action, report)
        for change in (dict(extra=1), dict(issue=8), dict(branch="-x"), dict(branch="refs/heads/x"), dict(branch=""),
                       dict(title="no brackets"), dict(body=" "), dict(qa="z" * 64)):
            with self.subTest(change), self.assertRaisesRegex(Refused, "architect PR handoff must identify"):
                verify_pr_handoff(state, action, dict(report, **change))
        with self.assertRaisesRegex(Refused, "architect PR handoff must identify"):
            verify_pr_handoff(state, action, [])
        with self.assertRaisesRegex(Refused, "invalid branch name"):
            verify_pr_handoff(state, action, dict(report, branch="bad..name"))
        state["tasks"]["7"].pop("probeContracts")
        good = dict(issue=7, head="h" * 40, plan="p" * 64, report="Verified.",
                    criteria=[dict(criterion=CRITERIA[0], evidence="Observed.")])
        verify_qa_report(state, action, good)
        for change in (dict(issue=8), dict(head="x"), dict(plan="z"), dict(report=" "), dict(extra=1),
                       dict(criteria=[]), dict(criteria=[dict(criterion="Other.", evidence="e")]),
                       dict(criteria=[dict(criterion=CRITERIA[0], evidence=" ")]),
                       dict(criteria=[dict(criterion=CRITERIA[0])])):
            with self.subTest(change), self.assertRaises(Refused):
                verify_qa_report(state, action, dict(good, **change))
        state["tasks"]["7"]["probeContracts"] = [dict(id="case", caseCheck=True)]
        for cases in (None, dict(case=dict(head="x")), dict(other=dict(head="h" * 40))):
            with self.subTest(cases), self.assertRaisesRegex(Refused, "broker observations at the assigned head"):
                verify_qa_report(state, action, good, cases)


class QaCaseEvidenceTests(unittest.TestCase):
    def test_measured_cases_must_be_cited_exactly_and_probes_checked_before_a_qa_report_is_accepted(self):
        head = "h" * 40
        state = dict(tasks={"7": dict(artifact="art", approvedPlan="p" * 64, criteria=CRITERIA,
                                      probeContracts=[dict(id="case", caseCheck=dict(decisions=[]))])},
                     actions=dict(art=dict(head=head)))
        action = dict(issue=7, inputHead=head, plan="p" * 64)
        measured = dict(case=dict(head=head, status="verified", owner="o", criterion=CRITERIA[0], verification="v",
                                  predicate="p", observed="seen"))
        report = dict(issue=7, head=head, plan="p" * 64, report="Verified.", probes={"case": []},
                      criteria=[dict(criterion=CRITERIA[0], evidence="Observed.")], caseEvidence=dict(measured))
        with patch("kit.runtime.worker_receipts.verify_probes") as probes:
            verify_qa_report(state, action, report, measured)
            probes.assert_called_once_with(state["tasks"]["7"]["probeContracts"], {"case": []}, head, ())
            for evidence, message in ((dict(), "must cite every measured case"), (dict(case=dict(measured["case"],
                                       observed="other")), "unknown"), ("none", "must cite every measured case")):
                with self.subTest(message), self.assertRaisesRegex(Refused, message):
                    verify_qa_report(state, action, dict(report, caseEvidence=evidence), measured)
            unverified = dict(case=dict(measured["case"], status="unknown"))
            with self.assertRaisesRegex(Refused, "unknown"):
                verify_qa_report(state, action, dict(report, caseEvidence=unverified), unverified)


class Racing(MemoryStore):
    def __init__(self, losses=0):
        super().__init__()
        self.losses = losses

    def append(self, base, state):
        if self.losses:
            self.losses -= 1
            from kit.runtime.journal import Conflict
            raise Conflict()
        return super().append(base, state)


class ReceiveBoundaryTests(GrantFixture):
    def setUp(self):
        super().setUp()
        self.id = "c" * 64
        self.store = Racing()
        self.store.state.update(project="r", owner={"machine": "m"})
        self.store.state["actions"][self.id] = dict(id=self.id, issue=7, epoch=1, stage="qa", status="launched")
        self.area = action_area(self.cfg, self.id)
        (self.area / "outbox").mkdir(parents=True)
        (self.area / "allowed").write_text("")

    def test_only_a_regular_bounded_receipt_for_this_worker_and_operation_is_read(self):
        self.assertEqual(receive(self.cfg, self.store, self.id)["status"], "launched")
        for action_id, owner in (("d" * 64, "m"), (self.id, "other")):
            self.store.state["owner"] = {"machine": owner}
            with self.subTest(action_id, owner=owner), self.assertRaisesRegex(Refused, "unknown worker or inactive"):
                receive(self.cfg, self.store, action_id)
        self.store.state["owner"] = {"machine": "m"}
        # a launch another process recorded after this process's shared read is found by observing the journal now
        stale = dict(self.store.state, actions={})
        self.store.read_fresh = unittest.mock.Mock(side_effect=self.store.read)
        with patch.object(self.store, "read", return_value=(0, stale)):
            self.assertEqual(receive(self.cfg, self.store, self.id)["status"], "launched")
        self.store.read_fresh.assert_called_once_with()
        del self.store.read_fresh
        receipt = self.area / "outbox" / "ack.json"
        os.mkfifo(receipt)
        with self.assertRaisesRegex(Refused, "must be a regular file"):
            receive(self.cfg, self.store, self.id)
        receipt.unlink()
        receipt.write_bytes(b" " * 131073)
        with self.assertRaisesRegex(Refused, "worker receipt too large"):
            receive(self.cfg, self.store, self.id)
        for request in (dict(operation="settle", cause=self.id), dict(operation="ack", cause="e" * 64)):
            receipt.write_text(json.dumps(dict(request=request, signature="")))
            with self.subTest(request), self.assertRaisesRegex(Refused, "outside its grant"):
                receive(self.cfg, self.store, self.id)
        self.assertEqual(self.store.state["actions"][self.id]["status"], "launched")


class RepairPublicationTests(GrantFixture):
    def setUp(self):
        super().setUp()
        self.id = "c" * 64
        self.store = Racing()
        self.store.state.update(project="r", owner={"machine": "m"})
        self.action = dict(id=self.id, issue=7, epoch=1, stage="development", status="settled", disposition="approved",
                           repairPr=81, head="b" * 40, inputHead="a" * 40)
        self.store.state["actions"][self.id] = self.action
        self.area = action_area(self.cfg, self.id)
        self.area.mkdir()
        (self.area / "allowed").write_text("")
        self.cfg.update(worktree=str(self.root), remote="origin-url")
        self.git = []
        self.notes = ""

    def fake_git(self, repo, *args):
        self.git.append(args)
        return self.notes if args[0] == "ls-remote" else ""

    def receive(self, publish, enabled=lambda: True, shared=(0, b"")):
        run = unittest.mock.Mock(return_value=unittest.mock.Mock(returncode=shared[0], stderr=shared[1]))
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="r")), \
                patch("kit.runtime.review_repair.publish_repair", publish), \
                patch("kit.runtime.train_source.git", self.fake_git), \
                patch("kit.runtime.worker_receipts.subprocess.run", run), \
                patch("kit.runtime.worker_receipts.release_worker_grant") as release:
            result = receive(self.cfg, self.store, self.id, enabled=enabled)
        return result, release

    def push_once(self, binding, action, inventory, push):
        push("refs/heads/repair", "a" * 40, "b" * 40)

    def test_a_settled_repair_is_published_once_with_its_fenced_push_and_confirmed_attribution_notes(self):
        result, release = self.receive(self.push_once)
        self.assertEqual(self.store.state["actions"][self.id]["repairPublication"], "published")
        release.assert_called_once()
        push = [args for args in self.git if args[0] == "push"][0]
        self.assertEqual(push[1], "--force-with-lease=refs/heads/repair:" + "a" * 40)
        self.assertEqual(push[-1], "b" * 40 + ":refs/heads/repair")
        self.assertIn(("merge-base", "--is-ancestor", "a" * 40, "b" * 40), self.git)
        tip = self.store.tip
        self.receive(self.push_once)
        self.assertEqual(self.store.tip, tip)
        self.store.state["actions"][self.id].pop("repairPublication")
        self.notes = "refs/notes/agent"
        self.git.clear()
        self.receive(self.push_once, shared=(0, b""))
        self.assertIn("fetch", [args[0] for args in self.git])
        self.store.state["actions"][self.id].pop("repairPublication")
        with self.assertRaisesRegex(Refused, "attribution needs confirmed publication"):
            self.receive(self.push_once, shared=(1, b""))
        with self.assertRaisesRegex(Refused, "attribution needs confirmed publication"):
            self.receive(self.push_once, shared=(0, b"warning"))

    def test_a_superseded_repair_a_lost_owner_or_a_lost_journal_race_is_never_reported_as_published(self):
        from kit.runtime.review_repair import RepairSuperseded
        def superseded(binding, action, inventory, push):
            raise RepairSuperseded("newer head")
        self.receive(superseded)
        self.assertEqual(self.store.state["actions"][self.id]["repairPublication"], "superseded")
        self.store.state["actions"][self.id].pop("repairPublication")
        self.store.state["actions"][self.id]["repairPublication"] = "superseded"
        tip = self.store.tip
        self.receive(self.push_once)
        self.assertEqual(self.store.tip, tip)
        self.store.state["actions"][self.id].pop("repairPublication")
        for label, enabled in (("disabled", lambda: False), ("unchecked", None)):
            with self.subTest(label), self.assertRaisesRegex(Refused, "lost its project owner"):
                self.receive(self.push_once, enabled=enabled)
        self.store.state["epoch"] = 2
        with self.assertRaises(Refused):
            self.receive(self.push_once)
        self.store.state["epoch"] = 1
        def reassigned(binding, action, inventory, push):
            _, state = self.store.read()
            state["actions"][self.id]["head"] = "d" * 40
            self.store.append(self.store.tip, state)
            push("refs/heads/repair", "a" * 40, "b" * 40)
        with self.assertRaisesRegex(Refused, "lost its confirmed revision"):
            self.receive(reassigned)
        self.store.state["actions"][self.id]["head"] = "b" * 40
        self.store.losses = 1
        self.receive(self.push_once)
        self.assertEqual(self.store.state["actions"][self.id]["repairPublication"], "published")
        self.store.state["actions"][self.id].pop("repairPublication")
        self.store.losses = 8
        from kit.runtime.journal import Conflict
        with self.assertRaisesRegex(Conflict, "awaits journal confirmation"):
            self.receive(self.push_once)

    def test_an_approved_existing_pr_review_is_published_after_settlement_and_before_the_grant_is_released(self):
        self.action.pop("repairPr")
        self.action.update(existingPr=81)
        with patch("kit.runtime.reviewer_launch.publish_existing_qa") as publish:
            result, release = self.receive(self.push_once)
        publish.assert_called_once_with(self.cfg, self.store.state["actions"][self.id])
        release.assert_called_once()
        self.assertEqual(self.git, [])
        self.action.update(disposition="rejected")
        with patch("kit.runtime.reviewer_launch.publish_existing_qa") as publish:
            self.receive(self.push_once)
        publish.assert_not_called()


class CollectorTests(GrantFixture):
    def area(self, action_id="a" * 64):
        area = action_area(self.cfg, action_id)
        (area / "outbox").mkdir(parents=True)
        return area

    def poll(self, collector, now):
        collector.clock = lambda: now
        with patch("sys.stderr") as stderr:
            collector.poll()
        return "".join(call.args[0] for call in stderr.write.call_args_list)

    def test_polling_is_rate_limited_ignores_foreign_areas_and_backs_off_after_a_failed_receipt(self):
        area = self.area()
        (self.root / "unrelated").mkdir()
        (self.root / (collector_prefix(self.cfg) + "not-an-action")).mkdir()
        (area / "outbox/ack.json").write_text("{}")
        store = MemoryStore()
        collector = ReceiptCollector(self.cfg, store)
        calls = []
        def failing(cfg, db, action_id, enabled=None):
            calls.append(action_id)
            raise OSError("receipt unreadable")
        with patch("kit.runtime.worker_receipts.receive", failing):
            printed = self.poll(collector, 10)
            self.assertIn("Worker receipt pending " + "a" * 64 + " OSError", printed)
            self.assertNotIn("unreadable", printed)
            self.poll(collector, 10)
            self.poll(collector, 12)
            self.assertEqual(len(calls), 1)
            self.poll(collector, 41)
            self.assertEqual(len(calls), 2)
        def refusing(cfg, db, action_id, enabled=None):
            raise Refused("settlement names another candidate")
        with patch("kit.runtime.worker_receipts.receive", refusing):
            self.assertIn("Refused settlement names another candidate", self.poll(collector, 200))
        quiet = ReceiptCollector({k: v for k, v in self.cfg.items() if k != "checkoutRoot"}, store)
        self.poll(quiet, 100)
        self.assertEqual(quiet.next_scan, 0)

    def test_signed_worker_reports_are_retained_once_and_a_failed_report_keeps_the_area_open(self):
        area = self.area()
        digest = "f" * 64
        for name in (f"incidental-{digest}.json", f"rate-limit-{digest}.json", f"product-question-{'e' * 64}.json",
                     "other.json", f"incidental-{'d' * 64}.json"):
            (area / "outbox" / name).write_text("{}")
        (area / ("received-incidental-" + "d" * 64)).touch()
        (area / "received-settle").touch()
        collector = ReceiptCollector(self.cfg, MemoryStore())
        retained, held = [], []
        def retain(cfg, store, where, action_id, report):
            if report.name.startswith("product-question"):
                raise ValueError("bad report")
            retained.append(report.name)
        with patch("kit.runtime.worker_receipts.retain_worker_report", retain), \
                patch("kit.runtime.monitor.retain_rate_hold", lambda *args: held.append(args[-1].name)):
            printed = self.poll(collector, 5)
        self.assertEqual((retained, held), ([f"incidental-{digest}.json"], [f"rate-limit-{digest}.json"]))
        self.assertIn("Worker report pending " + "a" * 64 + " ValueError", printed)
        self.assertFalse((area / "received-reports").exists())
        self.assertTrue((area / ("received-incidental-" + digest)).exists())
        (area / "outbox" / f"product-question-{'e' * 64}.json").unlink()
        with patch("kit.runtime.worker_receipts.retain_worker_report", retain):
            self.poll(collector, 7)
        self.assertTrue((area / "received-reports").exists())
        collector.next_scan = 0
        with patch("kit.runtime.worker_receipts.receive", side_effect=AssertionError("settled areas are skipped")):
            self.poll(collector, 9)

    def test_acknowledged_and_settled_receipts_leave_markers_only_for_the_state_they_reached(self):
        area = self.area()
        (area / "outbox/ack.json").write_text("{}")
        collector = ReceiptCollector(self.cfg, MemoryStore(), enabled=lambda: True)
        statuses = iter(["launched", "acknowledged"])
        seen = []
        def receipt(cfg, store, action_id, enabled=None):
            seen.append(enabled())
            return dict(status=next(statuses))
        with patch("kit.runtime.worker_receipts.receive", receipt):
            self.poll(collector, 5)
            self.assertEqual(list(area.glob("received-*")), [])
            self.poll(collector, 7)
        self.assertEqual((seen, [p.name for p in area.glob("received-*")]), ([True, True], ["received-ack"]))
        (area / "outbox/settle.json").write_text("{}")
        with patch("kit.runtime.worker_receipts.receive", return_value=dict(status="settled")):
            self.poll(collector, 9)
        self.assertEqual(sorted(p.name for p in area.glob("received-*")),
                         ["received-ack", "received-reports", "received-settle"])


def collector_prefix(cfg):
    import hashlib
    return hashlib.sha256(cfg["project"].encode()).hexdigest() + "-"


class RefinementAssessmentTests(unittest.TestCase):
    def draft(self, task_changes=None, **draft_changes):
        """Run one signed architect draft through the real receipt path and return its outcome."""
        store = MemoryStore()
        state = store.state
        task = dict(stage="plan", active=None, criteria=["one"])
        task.update(task_changes or {})
        state.update(owner=dict(machine="host", terminal="t1"), tasks={"7": task})
        from kit.runtime.broker import admitted_stage
        from kit.runtime.dispatch import record_launch
        action = admitted_stage(state, 7, "refinement", "director/draft", 1, require_plan=True)
        record_launch(state, action["id"], 1, "t2")
        store.append(0, state)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="r", machine="host", checkoutRoot=tmp, workerImage="image", witness=tmp + "/witness")
            area = action_area(cfg, action["id"])
            area.mkdir()
            issue_grant(cfg, action, ["docker", "run", "image", "harness"], criteria=["one"])
            env = dict(os.environ, PROCESS_WORKER_GRANT=str(area / "grant"), PROCESS_WORKER_OUTBOX=str(area / "outbox"),
                       HC_TERMINAL_ID="t2")
            text = "## Criterion 1\n> one\nVerify the result.\n## Scope\n- `a.py`\n"
            body = dict(issue=7, previous=None, text=text)
            body.update(draft_changes)
            (area / "draft").write_text(json.dumps(body))
            for args in (["ack"], ["settle", "approved", area / "draft"]):
                subprocess.run([area / "grant/process-worker", *args], env=env, capture_output=True, check=True)
            try:
                receive(cfg, store, action["id"])
            except Refused as error:
                return str(error), store.state["tasks"]["7"]
            return None, store.state["tasks"]["7"]

    def test_a_draft_without_an_assessed_resource_claim_must_stay_inside_a_recorded_scope_decision(self):
        message, task = self.draft()
        self.assertIsNone(message)
        self.assertNotIn("resources", task)
        decision = dict(resources=dict(files=["a.py"], sql=False, heavy=False))
        message, task = self.draft(dict(scopeDecision="d", scopeDecisions=dict(d=decision)))
        self.assertIsNone(message)
        decision["resources"]["files"] = ["other.py"]
        message, _ = self.draft(dict(scopeDecision="d", scopeDecisions=dict(d=decision)))
        self.assertIn("successor resources differ from the recorded scope decision", message)
        decision["resources"]["files"] = ["a.py"]
        message, _ = self.draft(dict(scopeDecision="d", resourceAssessment="await-draft", scopeDecisions=dict(d=decision)),
                                resources=dict(sql=True, heavy=False))
        self.assertIn("successor resources differ", message)

    def test_a_draft_that_writes_fewer_files_than_the_recorded_decision_is_admitted_and_narrows_it(self):
        text = "## Criterion 1\n> one\nVerify the result.\n## Scope\n- `a.py`\n"
        decision = dict(approved="x", criteria=["one"], reason="r", resources=dict(files=["a.py", "b.py"], sql=False, heavy=False))
        message, task = self.draft(dict(scopeDecision="d", scopeDecisions=dict(d=decision)))
        self.assertIsNone(message)
        self.assertEqual(task["resources"]["files"], ["a.py"])
        self.assertEqual(task["scopeDecisions"][task["scopeDecision"]]["resources"]["files"], ["a.py"])
        self.assertEqual(task["scopeNarrowings"][0]["removed"], ["b.py"])
        self.assertTrue(task["recheckClaims"])
        # Adding a file the decision does not list is still refused without a grant.
        decision["resources"]["files"] = ["z.py"]
        message, _ = self.draft(dict(scopeDecision="d", scopeDecisions=dict(d=decision)))
        self.assertIn("successor resources differ", message)
