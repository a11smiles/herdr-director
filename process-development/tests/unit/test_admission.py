import json
from copy import deepcopy
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.admission import (FilesHeld, LaunchHeld, Refused, check_files, declared_files, file_waits, project_admission,
                                   release_claims, resource_scope, waiting_ahead)
from test_file_claims_and_seat_order import claims


from launched import past_interpreter  # noqa: E402


class AdmissionTests(unittest.TestCase):
    def test_claim_release_is_atomic_when_one_file_is_unowned_or_the_worker_is_active(self):
        for active, files in ((None, ["a.py", "other.py"]), ("receipt", ["a.py"])):
            with self.subTest(active=active, files=files):
                task = dict(active=active, launchAdmission=dict(hotFiles=["a.py"], writeFiles=["a.py"]))
                before = deepcopy(task)
                with self.assertRaises(Refused):
                    release_claims(task, files, "reassigned", "ruling")
                self.assertEqual(task, before)

    def test_replaying_a_claim_release_preserves_the_other_grants_and_the_original_evidence(self):
        task = dict(launchAdmission=dict(hotFiles=["a.py"], writeFiles=["a.py", "b.py"]))
        self.assertTrue(release_claims(task, ["a.py"], "rescoped", "ruling"))
        after = deepcopy(task)
        self.assertFalse(release_claims(task, ["a.py"], "rescoped", "ruling"))
        self.assertEqual(task, after)
        self.assertEqual(task["launchAdmission"], {"hotFiles": [], "writeFiles": ["b.py"]})
        self.assertEqual(list(task["claimReleases"].values()), [dict(files=["a.py"], reason="rescoped", evidence="ruling")])
        self.assertTrue(task["recheckClaims"])

    def test_only_explicit_scope_entries_reserve_files_for_the_task(self):
        body = """## Context
- `read-only.md`
## Write scope
Free text is not a path.
- `src/current.py`
- `src/current.py`
## Acceptance criteria
- `another-task.py`
"""
        self.assertEqual(declared_files(body), ["src/current.py"])

    def test_existing_claim_survives_removing_project_hot_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            binding = {"root": tmp, "project": {}}
            state = {"tasks": {"42": {"launchAdmission": {"hotFiles": ["package.json"]}}},
                     "actions": {"w": {"issue": 42, "stage": "development", "status": "sent"}}}
            with self.assertRaisesRegex(LaunchHeld, "task #42"):
                check_files(binding, state, 43, ["package.json"])
            self.assertEqual(check_files(binding, state, 43, ["other.json"]), (["other.json"], []))

    def test_active_write_scope_blocks_only_the_overlapping_sibling_until_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            (root/"src").mkdir()
            (root/"module").symlink_to("src")
            binding=dict(root=str(root),slug="fixture/repo",project=dict(director={},hotFiles=[]))
            cfg=dict(worktree=str(root))
            def candidate(path):
                return dict(active=None,resources=resource_scope(dict(files=[path],sql=False,heavy=False)))
            state=dict(project=binding["slug"],tasks={"1":candidate("module/code.py"),"2":candidate("src/code.py"),
                                                    "3":candidate("src/other.py")})
            with patch("kit.runtime.admission.project_binding",return_value=binding), \
                    patch("kit.runtime.admission.started_gaps",return_value=[]), patch("kit.runtime.admission.ancestors_hold",return_value=""), \
                    patch("kit.runtime.admission.subprocess.run",return_value=Mock(returncode=0,stdout="launch\n")):
                held=state["tasks"]["1"]
                held["launchAdmission"]=project_admission(cfg,state,1)
                held.update(active="legacy")
                state["actions"]={"legacy":dict(issue=1,stage="development",status="acknowledged")}
                del held["launchAdmission"]["writeFiles"]
                with self.assertRaisesRegex(LaunchHeld,"task #1"):
                    project_admission(cfg,state,2)
                held["active"]=None
                held["launchAdmission"]=project_admission(cfg,state,1)
                with self.assertRaisesRegex(LaunchHeld,"task #1"):
                    project_admission(cfg,state,2)
                self.assertEqual(project_admission(cfg,state,3)["writeFiles"],["src/other.py"])
                release_claims(held,["src/code.py"],"reassigned","signed-handoff")
                self.assertEqual(project_admission(cfg,state,2)["writeFiles"],["src/code.py"])

    def test_admission_measures_signed_resources_and_respects_cross_machine_hot_file_claims(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            config = dict(project="example/project",worktree=str(root))
            state = dict(project=config["project"], tasks={"12":{
                "resources":resource_scope(dict(files=["alias/file"],sql=True,heavy=False))}})
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/"shared").mkdir()
            (root/"alias").symlink_to("shared")
            project = dict(repository=dict(slug=state["project"],defaultBranch="main"),
                           director={},hotFiles=["shared/file"])
            (root/".process/project.json").write_text(json.dumps(project))
            state["tasks"]["10"] = dict(launchAdmission=dict(hotFiles=["shared/file"]))
            state["actions"] = {"w":dict(issue=10,stage="development",status="sent")}
            with self.assertRaisesRegex(LaunchHeld,"task #10"):
                project_admission(config,state,12)
            del state["tasks"]["10"]
            state["actions"] = {}
            from kit.runtime.config import project_binding
            binding = project_binding(root)
            with patch("kit.runtime.admission.project_binding",return_value=binding), \
                    patch("kit.runtime.admission.ancestors_hold",return_value=""), patch("kit.runtime.admission.started_gaps",return_value=[]) as ready, \
                    patch("kit.runtime.admission.subprocess.run") as run:
                run.return_value = Mock(returncode=0,stdout="launch\n")
                self.assertEqual(project_admission(config,state,12),
                                 dict(policy="launch-rules",hotFiles=["shared/file"],writeFiles=["shared/file"]))
                self.assertEqual(past_interpreter(run.call_args.args[0])[1:],["12","--sql","--file","alias/file"])
                ready.assert_called_once_with(root,12)
                run.return_value = Mock(returncode=1,stderr="launch-rules: SQL pools: (0, 1); free >= 1\n")
                with self.assertRaisesRegex(LaunchHeld,"SQL pools"):
                    project_admission(config,state,12)
                ready.return_value = ["Condition 7 failed: branch"]
                run.reset_mock()
                with self.assertRaisesRegex(LaunchHeld,"readiness checks: Condition 7 failed: branch"):
                    project_admission(config,state,12)
                run.assert_not_called()

    def test_invalid_or_ambiguous_resource_grants_are_rejected(self):
        for path in [".","../a","a/./b","/tmp/x","a//b","a\nb",None]:
            with self.subTest(path=path), self.assertRaises(Refused):
                resource_scope(dict(files=[path],sql=False,heavy=False))
        with self.assertRaises(Refused):
            resource_scope(dict(files=[],sql=0,heavy=True))
        with self.assertRaisesRegex(Refused, "duplicate launch path"):
            resource_scope(dict(files=["a.py", "a.py"], sql=False, heavy=False))

    def test_scope_conflicts_with_repairs_and_declared_scope_hold_the_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            binding = {"root": str(root), "project": {}}
            with self.assertRaisesRegex(Refused, "escapes the project checkout"):
                check_files(binding, {}, 1, ["../outside.py"])
            repair = {"repairPr": 9, "status": "open", "issue": 7,
                      "trainRejection": {"drop": {"files": ["src/../a.py"]}}}
            state = {"actions": {"r": repair}}
            with self.assertRaisesRegex(LaunchHeld, "overlaps repair for task #7"):
                check_files(binding, state, 1, ["a.py"])
            repair["repairFiles"] = ["b.py"]
            self.assertEqual(check_files(binding, state, 1, ["a.py"]), (["a.py"], []))
            state["tasks"] = {"5": {"declaredFiles": ["a.py"]}}
            # a Task that has only declared its scope writes nothing: it reserves nothing
            self.assertEqual(check_files(binding, state, 1, ["a.py"]), (["a.py"], []))
            state["actions"]["w"] = {"issue": 5, "stage": "development", "status": "sent"}
            with self.assertRaisesRegex(LaunchHeld, "reserved by task #5"):
                check_files(binding, state, 1, ["a.py"])
            state["landedTasks"] = {"5": True}
            self.assertEqual(check_files(binding, state, 1, ["a.py"]), (["a.py"], []))
        # a Task that edits nothing now holds no file
        with tempfile.TemporaryDirectory() as root:
            state, binding = claims(root)
            with self.assertRaises(FilesHeld) as held:
                check_files(binding, state, 9, ["a.ts"])
            self.assertEqual((str(held.exception), held.exception.files), ("write scope overlaps task #1", ["a.ts"]))
            self.assertIsInstance(held.exception, LaunchHeld)
            # complete, parked or held for its owner, and waiting for a slot: each releases (its turn has ended)
            self.assertEqual(check_files(binding, state, 9, ["b.ts"]), (["b.ts"], []))
            state["actions"]["W1"]["status"] = "settled"
            for change in (dict(stage="owner-decision"), dict(stage="qa", slotWait=5), dict(stage="done")):
                state["tasks"]["1"].update(stage="development", slotWait=None)
                state["tasks"]["1"].update(change)
                self.assertEqual(check_files(binding, state, 9, ["a.ts"]), (["a.ts"], []))
            # a Task under review with no turn that writes holds nothing; its correction asks for the files again
            state["tasks"]["1"].update(stage="qa", slotWait=None)
            state["actions"]["W1"]["status"] = "settled"
            self.assertEqual(check_files(binding, state, 9, ["a.ts"]), (["a.ts"], []))
            state["actions"]["W1"]["status"] = "sent"
            with self.assertRaises(FilesHeld):
                check_files(binding, state, 9, ["a.ts"])
        # files go to the dispatch that waited longest
        with tempfile.TemporaryDirectory() as root:
            state, binding = claims(root)
            state["issueTeams"]["8"] = "M"
            state["actions"]["M"] = dict(id="M", issue=8, stage="issue-team", epoch=1, status="acknowledged")
            state["fileWaits"] = {"9": dict(lead="L", role="developer", files=["a.ts", "c.ts"], since=10),
                                  "8": dict(lead="M", role="developer", files=["c.ts"], since=20)}
            self.assertEqual([issue for issue, _ in file_waits(state)], [9, 8])
            # issue 9 cannot take its files while Task 1 edits a.ts: its place holds nobody back from c.ts meanwhile
            self.assertEqual(check_files(binding, state, 8, ["c.ts"]), (["c.ts"], []))
            state["fileWaits"]["9"]["files"] = ["c.ts"]
            # c.ts is free, and issue 8 and a new Task still wait behind issue 9, which asked first
            for issue in (8, 30):
                with self.assertRaises(FilesHeld) as held:
                    check_files(binding, state, issue, ["c.ts"])
                self.assertIn("is next for task #9, which has waited for it longer", str(held.exception))
            self.assertEqual(waiting_ahead(state, 9, ["c.ts"]), None)
            self.assertEqual(check_files(binding, state, 30, ["d.ts"]), (["d.ts"], []))
            # a wait whose lead is gone holds nobody
            state["actions"]["L"]["status"] = "settled"
            self.assertEqual(check_files(binding, state, 8, ["c.ts"]), (["c.ts"], []))
            # but a Task that gave its seat up to wait for those files keeps its place in line for them
            state["tasks"]["9"] = dict(stage="development", slotWait=50, slotYielded=50, seatYields=[dict(kind="files", at=50)])
            self.assertEqual([issue for issue, _ in file_waits(state)], [8], "it is no seated wait")
            with self.assertRaises(FilesHeld) as held:
                check_files(binding, state, 8, ["c.ts"])
            self.assertIn("is next for task #9, which has waited for it longer", str(held.exception))
            # its place for a seat counts from when it gave the seat up: the time it sat is no wait for a seat
            from kit.runtime.director import slot_rows
            state["tasks"]["40"] = dict(stage="development", slotWait=30)
            state["tasks"]["41"] = dict(stage="development", slotWait=5)
            self.assertEqual([issue for _, issue in sorted(slot_rows(state))], [41, 40, 9])
            # once it is seated again or moved on, the kept place ends
            state["tasks"]["9"].update(slotWait=None)
            self.assertEqual(check_files(binding, state, 8, ["c.ts"]), (["c.ts"], []))
        # an idle claim behind an older waiter does not block that waiter
        from kit.runtime.admission import behind, claim_conflict
        with tempfile.TemporaryDirectory() as root:
            binding = {"root": str(Path(root).resolve()), "project": {}}
            lead = lambda key, issue: dict(id=key, issue=issue, stage="issue-team", epoch=1, status="acknowledged")
            state = dict(actions=dict(L=lead("L", 361), M=lead("M", 433)), issueTeams={"361": "L", "433": "M"},
                         tasks={"361": dict(stage="development", launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=[])),
                                "433": dict(stage="development", launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["a.tf", "b.tf"]))})
            self.assertEqual(check_files(binding, state, 361, ["a.tf"]), (["a.tf"], []))   # #433 writes nothing: it holds nothing
            # Both wait: #361 for the claim of #433, #433 for the place of #361. #433 edits nothing, so #361 goes.
            state["fileWaits"] = {"361": dict(lead="L", role="developer", files=["a.tf"], since=10),
                                  "433": dict(lead="M", role="developer", files=["a.tf", "b.tf"], since=20)}
            self.assertEqual((behind(state, "433", 361), behind(state, "361", 433)), (True, False))
            self.assertEqual(check_files(binding, state, 361, ["a.tf"]), (["a.tf"], []))
            with self.assertRaisesRegex(FilesHeld, "is next for task #361"):
                check_files(binding, state, 433, ["a.tf"])
            state["tasks"]["361"]["launchAdmission"]["writeFiles"] = ["a.tf"]
            claim_conflict(state, 361)
            # A holder with a turn of its work out edits now: its claim stands, whoever waits.
            state["actions"]["dev"] = dict(id="dev", issue=433, stage="development", status="acknowledged")
            self.assertFalse(behind(state, "433", 361))
            with self.assertRaisesRegex(FilesHeld, "overlaps task #433"):
                claim_conflict(state, 361)

    def test_a_task_that_waits_on_its_own_start_holds_no_file(self):
        from kit.runtime.admission import awaits_start, releases
        waiting = dict(stage="development", approvedPlan="p", launchAdmission=dict(requiresStart=True, writeFiles=["a.tf"]))
        self.assertTrue(awaits_start(waiting) and releases(waiting))
        for change in (dict(started=dict(plan="p")), dict(active="dev"), dict(stage="qa"),
                       dict(launchAdmission=dict(writeFiles=["a.tf"]))):
            with self.subTest(change=change):
                self.assertFalse(awaits_start(dict(waiting, **change)))
        self.assertTrue(awaits_start(dict(waiting, started=dict(plan="older"))), "a start of an earlier plan is not this plan's")

    def test_admission_refuses_another_projects_checkout_and_unmeasured_launches(self):
        binding = {"slug": "o/p", "root": "/", "project": {}}
        cfg = {"worktree": "/"}
        with patch("kit.runtime.admission.project_binding", return_value=binding):
            with self.assertRaisesRegex(Refused, "another project"):
                project_admission(cfg, {"project": "o/other", "tasks": {"1": {}}}, 1)
            state = {"project": "o/p", "tasks": {"1": {}}}
            self.assertEqual(project_admission(cfg, state, 1), dict(hotFiles=[], policy="project-without-director-rules"))
            state["tasks"]["1"]["resources"] = dict(files=["x.py"], sql=False, heavy=False)
            self.assertEqual(project_admission(cfg, state, 1), dict(hotFiles=[], policy="project-without-director-rules",
                                                                    writeFiles=["x.py"]))
            binding["project"] = {"director": {}}
            del state["tasks"]["1"]["resources"]
            with self.assertRaisesRegex(LaunchHeld, "scope registrar"):
                project_admission(cfg, state, 1)
            state["tasks"]["1"]["resources"] = dict(files=[], sql=False, heavy=True)
            with patch("kit.runtime.admission.started_gaps", return_value=[]), patch("kit.runtime.admission.ancestors_hold", return_value=""), \
                    patch("kit.runtime.admission.subprocess.run") as run:
                run.return_value = Mock(returncode=0, stdout="hold\n", stderr="")
                with self.assertRaisesRegex(LaunchHeld, "measurement incomplete"):
                    project_admission(cfg, state, 1)
                self.assertIn("--heavy", run.call_args.args[0])
                run.return_value = Mock(returncode=1, stderr="unrelated noise\n")
                with self.assertRaisesRegex(LaunchHeld, "launch resource unavailable"):
                    project_admission(cfg, state, 1)
                run.return_value = Mock(returncode=3, stdout="launch\n", stderr="")
                with self.assertRaisesRegex(LaunchHeld, "measurement incomplete"):
                    project_admission(cfg, state, 1)

    def test_claim_release_needs_files_and_a_known_reason(self):
        for files, reason in (([], "merged"), (["a.py"], "other")):
            with self.subTest(files=files, reason=reason), self.assertRaisesRegex(Refused, "invalid claim release"):
                release_claims(dict(launchAdmission=dict(hotFiles=["a.py"])), files, reason, "ruling")
