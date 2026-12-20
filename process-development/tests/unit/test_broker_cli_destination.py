import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from kit.runtime import broker_cli
from kit.runtime.dispatch import Refused
from kit.runtime.effects import NotDelivered


class Fixture:
    """A destination whose collaborators are replaced; the brief and grant inputs are observed."""

    def __init__(self, stage, scratch, task=None, spec=None, **action):
        self.scratch = Path(tempfile.mkdtemp(dir=scratch))
        self.parent = self.scratch / "target"
        (self.parent / "grant").mkdir(parents=True)
        self.target = self.parent / "checkout"
        self.config = dict(targets={stage: dict(brief="BRIEF", harness="h", role="r", **(spec or {}))},
                           machine="m", witness=str(self.scratch / "head"), checkoutRoot="/co", project="proj",
                           workerImage="img", worktree="/wt")
        self.task = dict(criteria=["one", "two"], qaReceipt="qa1")
        self.task.update(task or {})
        self.action = dict(id="a" * 30, epoch=1, issue=7, stage=stage, inputHead="head1", plan="digest1")
        self.action.update(action)
        self.state = dict(epoch=1, owner=dict(machine="m", terminal="t9"),
                          actions={self.action["id"]: dict(status="reserved"), "prior": dict(status="done", assessment="d")},
                          tasks={"7": self.task})
        self.store = Mock()
        self.store.read.return_value = (1, self.state)
        self.stage = stage

    def send(self, patches=None, **named):
        values = dict(
            launch_argv=Mock(return_value=["cmd"]), source_for=Mock(return_value=dict(repository="repo", revision="rev")),
            checkout=Mock(return_value=self.target), legacy_signal=Mock(return_value={"s": 1}),
            provision=Mock(return_value=["inference"]), worker_argv=Mock(return_value=["worker"]),
            mount_checkout=Mock(return_value=["mounted"]), read_plan=Mock(return_value=b"PLAN"),
            issue_grant=Mock(return_value=["granted"]), governed_command=Mock(return_value=["governed"]),
            helper=Mock(return_value="call"), send_herdr=Mock(return_value="sent"), release=Mock(),
            effective=Mock(return_value=[]), rejected_sequence=Mock(return_value=[]), split_reviews=Mock(return_value=[]),
            load_review=Mock(return_value={"kind": "finding"}), deliver_interrupted_work=Mock())
        values.update(named)
        self.mocks = values
        stack = contextlib.ExitStack()
        for key, value in values.items():
            stack.enter_context(patch.object(broker_cli, key, value))
        stack.enter_context(patch("kit.runtime.worker_receipts.release", values["release"]))
        stack.enter_context(patch("kit.runtime.scope_intake.delivery_lane", return_value=(patches or {}).get("lane")))
        stack.enter_context(patch("kit.runtime.instruction_sources.protected_files", return_value=["prot"]))
        stack.enter_context(patch("kit.runtime.case_evidence.decision_cases", return_value={"d": 1}))
        stack.enter_context(patch("kit.runtime.case_evidence.measure_cases", return_value={"m": 1}))
        with stack:
            send = broker_cli.destination(self.config, self.store, self.stage)
            self.result = send(self.action)
        return self.result

    @property
    def brief(self):
        return self.mocks["launch_argv"].call_args.args[2]


class DestinationTests(unittest.TestCase):
    def assert_stale_reservations_are_refused(self):
        with tempfile.TemporaryDirectory() as scratch:
            for name, edit, message in (
                    ("epoch", lambda f: f.state.update(epoch=2), "reservation no longer owns"),
                    ("status", lambda f: f.state["actions"][f.action["id"]].update(status="done"), "reservation no longer owns"),
                    ("no owner", lambda f: f.state.update(owner=None), "different project owner"),
                    ("other owner", lambda f: f.state["owner"].update(machine="x"), "different project owner")):
                with self.subTest(name):
                    fixture = Fixture("development", scratch)
                    edit(fixture)
                    with self.assertRaisesRegex(Refused, message):
                        fixture.send()
                    fixture.mocks["checkout"].assert_not_called()

    def test_a_development_launch_checks_out_a_writable_tree_and_hands_the_governed_command_to_herdr(self):
        with tempfile.TemporaryDirectory() as scratch:
            fixture = Fixture("development", scratch, task=dict(artifact="art"), plan=None)
            fixture.action.pop("plan")
            fixture.state["tasks"]["7"]["criteria"] = ["only"]
            self.assertEqual(fixture.send(patches=dict(lane="fast")), "sent")
            mocks = fixture.mocks
            self.assertIn("BRIEF\nAssigned action: " + "a" * 30 + "\nWritten criteria:\nonly\n", fixture.brief)
            self.assertIn("Include exactly one Lane: fast line", fixture.brief)
            self.assertIn("Cite Refs #7", fixture.brief)
            self.assertEqual(mocks["launch_argv"].call_args.args[:2], ("h", "r"))
            self.assertEqual(mocks["checkout"].call_args.kwargs, dict(writable=True, verified_history=True, branch=None))
            self.assertEqual(json.loads((fixture.parent / "initial-status.json").read_text()), {"s": 1})
            mocks["worker_argv"].assert_called_once_with("img", ["cmd"], terminal=True)
            self.assertEqual(mocks["mount_checkout"].call_args.kwargs, dict(writable=True, protected=["prot"]))
            self.assertEqual(mocks["governed_command"].call_args.args[0]["role"], "r")
            self.assertEqual(mocks["helper"].call_args.args[:2], ("t9", "r-7"))
            self.assertEqual(mocks["helper"].call_args.kwargs, dict(project="proj", issue=7, role="r"))
            self.assertIsNone(mocks["issue_grant"].call_args.kwargs["plan"])
            mocks["release"].assert_not_called()
            # local inference replaces the plain worker and read-only stages skip the status file
            fixture = Fixture("qa", scratch, spec=dict(localInference=True), inputHead="h2")
            fixture.state["tasks"]["7"].update(probeContracts=[dict(testCommand="run it", caseCheck=1)])
            fixture.state["actions"]["qa1"] = dict(assessment="d")
            fixture.send()
            fixture.mocks["provision"].assert_called_once()
            fixture.mocks["worker_argv"].assert_not_called()
            self.assertEqual(fixture.mocks["checkout"].call_args.kwargs["writable"], False)
            grant = fixture.mocks["issue_grant"].call_args.kwargs
            self.assertEqual((grant["cases"], grant["qa_commands"], grant["plan"]), ({"m": 1}, ["run it"], b"PLAN"))
            self.assertIn("pre-publication task QA", fixture.brief)
            self.assertIn("process-probes block", fixture.brief)
            self.assertIn("case-evidence.json", fixture.brief)
            self.assertIn("The exact head is h2 and the plan digest is digest1", fixture.brief)

    def test_stage_briefs_corrections_and_attachments_follow_the_task_history_and_evidence(self):
        with tempfile.TemporaryDirectory() as scratch:
            history = [dict(finding=dict(findings=["x"]))]
            refinement = Fixture("refinement", scratch, previousPlan="old", proofEvidence="pe",
                                 proofAssignment=dict(purpose="red-green"))
            refinement.task.update(resourceAssessment=True, reviewStop=dict(sourceIssue=3, stage="plan"))
            refinement.state["actions"]["r1"] = dict(status="rejected")
            refinement.send(rejected_sequence=Mock(return_value=list(history)),
                            split_reviews=Mock(return_value=[dict(finding=dict(findings=["early"]))]))
            for text in ("## Criterion N", "previous \"old\"", "The resources field holds", "Read proof-evidence.json",
                         "Its purpose is red-green", "Read the assigned plan", "review-history.json",
                         "leave out red and green and give unavailable instead", "never reject for the missing run alone"):
                self.assertIn(text, refinement.brief)
            self.assertNotIn("worker could not run the check the last review", refinement.brief)
            review = Fixture("conformance", scratch, unverifiedChecks=[dict(check="android-mapping-upload", receipt="r")])
            review.send()
            self.assertIn("worker could not run the check android-mapping-upload", review.brief)
            developer = Fixture("development", scratch, unverifiedChecks=[dict(check="android-mapping-upload", receipt="r")])
            developer.send()
            self.assertIn("is never a reason to settle referred-to-owner", developer.brief)
            self.assertIn("could not run the check android-mapping-upload in this worker image", developer.brief)
            self.assertIn("never settle referred-to-owner for it", developer.brief)
            self.assertNotIn("Remove from the change", developer.brief)
            resumed = Fixture("development", scratch, plan="digest1")
            resumed.task.update(started=dict(plan="digest1", remove=["src/old.ts", "src/other.ts"]))
            resumed.send()
            self.assertIn("Remove from the change (those still in it): src/old.ts, src/other.ts.", resumed.brief)
            self.assertEqual(len(refinement.mocks["issue_grant"].call_args.kwargs["review_history"]), 2)
            self.assertEqual(refinement.mocks["issue_grant"].call_args.kwargs["proof_evidence"], b"PLAN")

            plan = Fixture("plan", scratch, plan="digest1", reviewAuthorization=dict(stop={}))
            plan.task.update(resourceAssessment="digest1", resources=dict(sql=True, heavy=False))
            plan.send(rejected_sequence=Mock(return_value=history))
            for text in ("Review every criterion in one pass", "Compare review-changes.json", "plan digest1",
                         'sql": true'):
                self.assertIn(text.replace("plan digest1", "naming plan digest1"), plan.brief)
            self.assertEqual(plan.mocks["issue_grant"].call_args.kwargs["cases"], {"d": 1})

            plain_plan = Fixture("plan", scratch, plan="digest1")
            plain_plan.send()
            self.assertNotIn("review-history.json", plain_plan.brief)
            self.assertNotIn("requests these resources", plain_plan.brief)

            completion = Fixture("completion", scratch, inputHead="h3")
            completion.state["actions"]["qa1"] = dict(assessment="qadigest")
            completion.task.update(started=dict(branch="task/7"), publication=dict(handoff="prev"))
            completion.send(read_plan=Mock(return_value=b"X"))
            for text in ("Prepare the project's PR title", "Use the registered task branch task/7", "prior-pr.json",
                         "QA digest is qadigest", "Leave the pr-metadata block as the generator emits it",
                         "from the risk matrix and the conformance and QA verdicts."):
                self.assertIn(text, completion.brief)
            self.assertEqual(completion.mocks["issue_grant"].call_args.kwargs["qa"], b"X")
            self.assertEqual(completion.mocks["issue_grant"].call_args.kwargs["prior_handoff"], b"X")
        self.assert_corrections_directions_and_interrupted_work_are_attached()

    def assert_corrections_directions_and_interrupted_work_are_attached(self):
        with tempfile.TemporaryDirectory() as scratch:
            data = Mock(return_value=json.dumps({"c": 1}).encode())
            for name, extra, expected, phrase in (
                    ("metadata", dict(metadataEvidence="me", metadataArchitect=dict(id="arch")), {"c": 1}, "registered identity: {\"id\": \"arch\"}"),
                    ("gate", dict(gateEvidence="ge"), {"c": 1}, "measured delivery gate"),
                    ("measurement", dict(reviewReceipt="rv", measurement="ms"), {"c": 1}, "verified finding")):
                with self.subTest(name):
                    fixture = Fixture("development", scratch, **extra)
                    fixture.send(read_plan=data)
                    self.assertIn(phrase, fixture.brief)
                    if name == "metadata":
                        # The correction says which values are accepted, so one turn is enough.
                        for words in ("The validator found:", "a level is one of R0, R1, R2, R3",
                                      "an agents[].id or human:@<handle>, here arch"):
                            self.assertIn(words, fixture.brief)
                    self.assertEqual(fixture.mocks["issue_grant"].call_args.kwargs["correction"], expected)
            fixture = Fixture("development", scratch, reviewReceipt="rv")
            fixture.state["actions"]["rv"] = dict(status="done")
            fixture.send(load_review=Mock(return_value={"kind": "one"}))
            self.assertEqual(fixture.mocks["issue_grant"].call_args.kwargs["correction"], {"kind": "one"})
            stopped = Fixture("development", scratch, reviewReceipt="rv")
            stopped.state["actions"]["rv"] = dict(status="done")
            stopped.task["reviewStop"] = dict(sourceIssue=3, receipt="rv")
            groups = [dict(finding=dict(findings=["a"])), dict(finding=dict(findings=["b", "c"]))]
            stopped.send(split_reviews=Mock(return_value=groups))
            self.assertEqual(stopped.mocks["issue_grant"].call_args.kwargs["correction"],
                             dict(kind="plan-findings", findings=["a", "b", "c"]))

            fixture = Fixture("development", scratch, interruptedWork="iw")
            fixture.send(effective=Mock(return_value=[dict(id="d1")]))
            self.assertIn("interrupted-work.tar", fixture.brief)
            self.assertIn("directions.json", fixture.brief)
            written = fixture.parent / "grant/directions.json"
            self.assertEqual(json.loads(written.read_text()), [dict(id="d1")])
            self.assertEqual(written.stat().st_mode & 0o777, 0o444)
            self.assertEqual(fixture.mocks["deliver_interrupted_work"].call_args.args[1:], (
                fixture.parent / "grant", fixture.action, "rev"))

    def test_stale_reservations_are_refused_and_launch_failures_release_the_worker_and_discard_its_grant_key(self):
        self.assert_stale_reservations_are_refused()
        with tempfile.TemporaryDirectory() as scratch:
            for name, named, error in (
                    ("send", dict(send_herdr=Mock(side_effect=NotDelivered("lost"))), NotDelivered),
                    ("helper", dict(helper=Mock(side_effect=ValueError("bad"))), ValueError),
                    ("interrupted", dict(deliver_interrupted_work=Mock(side_effect=OSError("io"))), NotDelivered)):
                with self.subTest(name):
                    fixture = Fixture("development", scratch, interruptedWork="iw" if name == "interrupted" else None)
                    if name != "interrupted":
                        fixture.action.pop("interruptedWork")
                    key = fixture.parent / "grant/key"
                    key.write_text("secret")
                    with self.assertRaises(error):
                        fixture.send(**named)
                    fixture.mocks["release"].assert_called_once_with(fixture.parent, "proj", "a" * 30)
                    self.assertFalse(key.exists())
            fixture = Fixture("development", scratch)
            with self.assertRaises(RuntimeError):
                fixture.send(send_herdr=Mock(side_effect=RuntimeError("other")))
            fixture.mocks["release"].assert_not_called()


class OpenDirectorTests(unittest.TestCase):
    def test_a_director_launch_mounts_its_mailbox_under_the_governed_hosted_command(self):
        cfg = dict(machine="m", worktree="/wt", installedHerdr="/herdr", workerImage="img",
                   director=dict(harness="claude", name="Director", model="mod"))
        store = Mock()
        seen = {}
        def session(store_, machine, launch, find, finished):
            seen.update(launch=launch, find=find, finished=finished)
            return "session"
        run = Mock(return_value=Mock(stdout="reply"))
        with patch.object(broker_cli, "open_session", side_effect=session) as opened, \
                patch.object(broker_cli, "launch_argv", return_value=["cmd"]) as argv, \
                patch.object(broker_cli, "worker_argv", return_value=["worker"]) as worker, \
                patch.object(broker_cli, "mount_mailbox", return_value=["mounted"]) as mount, \
                patch("kit.runtime.director_channel.mailbox", return_value=Path("/area")), \
                patch.object(broker_cli, "governed_command", return_value=["governed"]) as governed, \
                patch.object(broker_cli, "start_director", return_value=["start"]) as start, \
                patch.object(broker_cli, "launched", return_value="terminal-1") as parse, \
                patch.object(broker_cli.subprocess, "run", run), \
                patch.object(broker_cli, "find_director", return_value="found") as find, \
                patch.object(broker_cli, "finished_local_launch", return_value="done") as finished:
            self.assertEqual(broker_cli.open_director(cfg, store), "session")
            self.assertEqual(opened.call_args.args[:2], (store, "m"))
            self.assertEqual(seen["launch"]("r" * 64), "terminal-1")
            self.assertEqual(seen["find"]("receipt"), "found")
            find.assert_called_once_with("receipt", "/wt")
            self.assertEqual(seen["finished"]({"id": 1}), "done")
            finished.assert_called_once_with(cfg, {"id": 1})
        argv.assert_called_once_with("claude", "director", "start", "mod")
        worker.assert_called_once_with("img", ["cmd"], terminal=True)
        mount.assert_called_once_with(cfg, "r" * 64, ["worker"])
        self.assertEqual(governed.call_args.args[:3], (cfg["director"], ["mounted"], "img"))
        self.assertEqual((governed.call_args.args[3], governed.call_args.kwargs), (Path("/area/guidance"), dict(director=True)))
        start.assert_called_once_with("/herdr", "/wt", "Director", ["governed"], receipt="r" * 64)
        self.assertEqual(run.call_args.args[0], ["start"])
        self.assertEqual((run.call_args.kwargs["check"], run.call_args.kwargs["timeout"]), (True, 30))
        parse.assert_called_once_with("reply")


if __name__ == "__main__":
    unittest.main()
