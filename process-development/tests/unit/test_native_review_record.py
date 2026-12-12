import contextlib
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class NativeWriterTests(unittest.TestCase):
    def test_rejection_must_identify_the_assigned_revision_and_evidence(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.native_review_worker import verify_verdict
        subject = dict(issue=42, head="a" * 40)
        action = dict(subject=subject, evidence="e" * 64, reviewStage="plan")
        report = dict(subject=subject, evidence=action["evidence"],
                      text="VERDICT: REJECTED\nCriterion 2 has no verification step.")
        verify_verdict({"subject": subject}, action, report, "revision-required")
        for changed in (dict(subject=dict(subject, head="b"*40)), dict(evidence="f"*64)):
            with self.subTest(changed=changed), self.assertRaises(Refused):
                verify_verdict({"subject": subject}, action, dict(report, **changed), "revision-required")

    def test_conformance_deviation_requires_reasons_and_a_matching_disposition(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.native_review_worker import verify_verdict
        subject = dict(issue=42, head="a" * 40)
        action = dict(subject=subject, evidence="e" * 64, reviewStage="conformance")
        report = dict(subject=subject, evidence=action["evidence"],
                      text="CONFORMANCE: DEVIATES\nCriterion 1 is missing.")
        verify_verdict({"subject": subject}, action, report, "revision-required")
        with self.assertRaises(Refused):
            verify_verdict({"subject": subject}, action, report, "approved")
        with self.assertRaises(Refused):
            verify_verdict({"subject": subject}, action, dict(report, text="CONFORMANCE: DEVIATES"), "revision-required")

    def test_registered_rulings_follow_the_moved_project_file(self):
        kit = Path(__file__).resolve().parents[2] / "kit"
        read = runpy.run_path(str(kit / "scripts/plan_review.py"))["review_dispositions"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git = ["git", "-C", root, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                   "-c", "core.hooksPath=/dev/null"]
            subprocess.run([*git, "init", "-q"], check=True)
            moved = root / ".process/project/review-dispositions.json"
            moved.parent.mkdir(parents=True)
            moved.write_text('{"42":4}')
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "commit", "-qm", "Project ruling"], check=True)
            subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
            moved.write_text('{"42":1}')
            self.assertEqual(read(root), {"42": 4})

    def test_worker_and_project_client_read_the_same_verdict_line(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.native_review_worker import verify_verdict
        root = Path(__file__).resolve().parents[2]
        client = runpy.run_path(str(root/"kit/scripts/plan_review.py"))
        for stage, token, parser in (("plan", "VERDICT: APPROVED", "parse_verdict"),
                                     ("conformance", "CONFORMANCE: CONFORMS", "parse_conformance")):
            with self.subTest(stage=stage):
                action = dict(subject={"issue": 1}, evidence="digest", reviewStage=stage)
                report = dict(subject=action["subject"], evidence="digest", text="\ufeff\n \n"+token+" \r\nEvidence.")
                verify_verdict(action, action, report, "approved")
                self.assertIn(client[parser](report["text"]), ("approved", "conforms"))
                report["text"] = " "+token+"\nEvidence."
                with self.assertRaises(Refused):
                    verify_verdict(action, action, report, "approved")
                with self.assertRaises(client["CodexUnavailable"]):
                    client[parser](report["text"])

    def test_superseded_plan_between_conformance_measurement_and_reservation_spends_no_turn(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.native_review_worker import review
        from test_effects import MemoryStore
        store = MemoryStore()
        store.state.update(owner={"machine":"m"}, tasks={"7":{"approvedPlan":"a"*64}})
        subject = dict(issue=7, operation="conform", version=1, candidate="c"*64, head="f"*40)
        def measure(cfg, state, request):
            self.assertEqual(state["tasks"]["7"]["approvedPlan"], "a"*64)
            tip, changed = store.read()
            changed["tasks"]["7"]["approvedPlan"] = "b"*64
            store.append(tip, changed)
            return {"subject":subject, "prompt":"Verify this change"}, 0, "ordinary"
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(machine="m", project="r", witness=str(Path(tmp)/"head"),
                       targets={"conformance":{"harness":"codex", "role":"reviewer"}})
            with patch("kit.runtime.native_review_worker.send_reserved", side_effect=AssertionError("stale launch")):
                with self.assertRaisesRegex(Refused, "authorization changed"):
                    review(cfg, store, {"subject":subject}, lambda:True, None, measure=measure)
        self.assertEqual(store.state["actions"], {})
        self.assertFalse(store.state.get("nativeReviewCharges"))

    def test_incomplete_tracker_criteria_refuse_broker_measurement_before_admission(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.native_review_worker import measured_packet
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git = ["git", "-C", root, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                   "-c", "core.hooksPath=/dev/null"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "commit", "--allow-empty", "-qm", "Baseline"], check=True)
            head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            subject = dict(issue=42, operation="submit", version=0, candidate="d"*64, head=head)
            tracker = lambda *_: dict(number=42, title="Task", body="No written criteria.")
            with self.assertRaisesRegex(Refused, "issue 42 has no acceptance criteria"):
                measured_packet(dict(worktree=root, project="test/repo"), {},
                                dict(root=str(root), subject=subject, plan="Implement"), read=tracker)

    def test_mutating_commands_share_the_plan_review_issue_lock(self):
        source=Path(__file__).resolve().parents[2]/"kit/scripts/plan_review.py"
        with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
            lib=runpy.run_path(str(source))
        functions=lib["command_finding"].__globals__
        held=[]
        @contextlib.contextmanager
        def lock(root,issue):
            self.assertEqual((root,issue),("checkout",7))
            held.append(issue)
            try:
                yield
            finally:
                held.pop()
        def observe(*args):
            self.assertEqual(held,[7])
            return "record",dict(versions=[],findings=[],approved=dict(version=1))
        with patch.dict(functions,dict(issue_lock=lock,issue_context=lambda *_:(7,"checkout","title","body"),
                                       repository_root=lambda:"checkout",fetch_issue=lambda *_:("title","body"),
                                       run_tool=lambda *_:"gitdir",read_text=lambda *_:"finding",
                                       check_recorded_disposition=observe,require_record=observe,store_approval=observe,write_record=observe,
                                       review_current_diff=observe,admit_and_review=observe,parse_criteria=lambda *_:[],
                                       read_plan=lambda *_:"text",record_path=lambda *_:"path",issue_slug=lambda *_:"slug")),patch("builtins.print"):
            for command,args in (("submit",["7","plan"]),("revise",["7","plan"]),("store",["7"]),
                                 ("finding",["7","qa","gap","finding"]),("conform",["7"])):
                with self.subTest(command=command):
                    lib["command_"+command](args)
                    self.assertEqual(held,[])
