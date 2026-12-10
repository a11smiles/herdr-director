import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import hashlib
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("director_pipeline", Path(__file__).resolve().parents[1]/"live/test_director_pipeline.py")
pipeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipeline)


class LivePipelineEntryTests(unittest.TestCase):
    def test_module_entry_loads_its_sibling_fixture_before_refusing_an_observe_only_seed(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "broker.json"
            board = Path(tmp) / "board.json"
            config.write_text(json.dumps(dict(project="example/test", worktree=tmp)))
            board.write_text("{}")
            env = dict(DIRECTOR_E2E_CONFIG=str(config), DIRECTOR_E2E_TERMINAL="t1",
                       DIRECTOR_E2E_BOARD=str(board), DIRECTOR_E2E_OBSERVE="1")
            terminal = dict(cwd=tmp, state="live", labels={"herdr.space": "s1"})
            with patch.dict(os.environ, env), patch.object(pipeline, "read_json", return_value=terminal), \
                    patch.object(subprocess, "run") as send, self.assertRaisesRegex(AssertionError, "read-only"):
                pipeline.DirectorPipeline().test_one_start_fills_three_slots_and_produces_work_in_each_issue_session()
            send.assert_not_called()


class PipelineEvidenceTests(unittest.TestCase):
    def test_a_window_reconnection_reads_the_same_desktop_without_restarting_workers(self):
        error=subprocess.CalledProcessError(2,["herdr-app","ls"],stderr="no Herdr window at herdr-app.sock: Connection refused")
        with patch.object(subprocess,"check_output",side_effect=[error,'{"spaces":[]}']) as read, \
                patch.object(pipeline.time,"sleep"):
            self.assertEqual(pipeline.desktop_spaces(time.monotonic()+10),[])
            self.assertEqual([call.args[0] for call in read.call_args_list],[("herdr-app","ls")]*2)

    def test_start_confirmation_survives_worker_exit_messages_scrolling_it_offscreen(self):
        message = "Started fixture/example in t5."
        with patch.object(subprocess, "check_output", side_effect=[message, "worker exited"]) as read:
            seen = pipeline.saw_start(False, "fixture/example", "t5")
            self.assertTrue(pipeline.saw_start(seen, "fixture/example", "t5"))
            self.assertEqual(read.call_count, 1)

    def test_unattended_qualification_refuses_owner_input_on_a_seeded_issue(self):
        questions = {"earlier": {"issue": 68, "state": "answered"}}
        pipeline.require_unattended(questions, {712, 713, 714})
        for status in ("open", "answered"):
            questions["current"] = {"issue": 712, "state": status}
            with self.subTest(status=status), self.assertRaisesRegex(AssertionError, "#712"):
                pipeline.require_unattended(questions, {712, 713, 714})

    def test_desktop_ids_follow_the_machine_of_the_actual_terminal(self):
        self.assertEqual(pipeline.desktop_id("mini/t2", "issue-42"), "mini/issue-42")
        self.assertEqual(pipeline.desktop_id("mini/t2", "agent-qa-42"), "mini/agent-qa-42")
        self.assertEqual(pipeline.desktop_id("t2", "issue-42"), "issue-42")

    def test_plan_evidence_accepts_wrapped_criteria_but_requires_every_written_outcome(self):
        plan="Criterion 1: preserve both\nteam IDs."
        self.assertTrue(pipeline.includes_criteria(plan,["preserve both team IDs."]))
        self.assertFalse(pipeline.includes_criteria(plan,["preserve both team IDs.","register the device"]))

    def test_concurrency_counts_distinct_issues_actively_owned_in_the_same_snapshot(self):
        state={"tasks":{"10":{"stage":"development"},"11":{"stage":"plan"},
                        "12":{"stage":"complete"},"13":{"stage":"qa"}},
               "actions":{"a":{"issue":10,"stage":"development","status":"acknowledged"},
                          "b":{"issue":11,"stage":"refinement","status":"settled"}}}
        # Issue 11 retains its visible session between agents. Issue 13 has no visible session.
        self.assertEqual(pipeline.working_issues(state,{10,11,12}),{10,11})

    def test_prior_commit_does_not_prove_work_by_the_launched_developer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project="owner/fixture"
            area=root/(hashlib.sha256(project.encode()).hexdigest()+"-action")
            subprocess.run(["git","init","-q",area],check=True)
            (area/"existing").write_text("preexisting")
            subprocess.run(["git","-C",area,"add","existing"],check=True)
            subprocess.run(["git","-C",area,"-c","user.name=Fixture","-c","user.email=fixture@example.org",
                            "commit","-qm","Initial file"],check=True)
            head=subprocess.check_output(["git","-C",area,"rev-parse","HEAD"],text=True).strip()
            (area/"grant").mkdir()
            (area/"grant/base").write_text(head+"\n")
            subprocess.run(["git","clone","-q","--bare",area,area/("verified-"+head+".git")],check=True)
            with self.assertRaises(AssertionError):
                pipeline.verify_development(dict(project=project,checkoutRoot=tmp),dict(id="action",head=head))

    def test_corrected_release_invalidates_both_previous_development_and_qa_proof(self):
        proof=dict(refinement="scope",plan="plan",development="original",qa="old-verdict")
        pipeline.align_artifact(proof,"correction")
        self.assertEqual(proof,dict(refinement="scope",plan="plan"))
