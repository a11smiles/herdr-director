import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.admission import LaunchHeld, Refused, check_files, declared_files, project_admission, release_claims, resource_scope


class AdmissionTests(unittest.TestCase):
    def test_only_explicit_scope_entries_reserve_files_for_the_task(self):
        body = """## Context
- `read-only.md`
## Write scope
- `src/current.py`
- `src/current.py`
## Acceptance criteria
- `another-task.py`
"""
        self.assertEqual(declared_files(body), ["src/current.py"])

    def test_existing_claim_survives_removing_project_hot_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            binding = {"root": tmp, "project": {}}
            state = {"tasks": {"42": {"launchAdmission": {"hotFiles": ["package.json"]}}}}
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
                    patch("kit.runtime.admission.ready_in_checkout",return_value=True), \
                    patch("kit.runtime.admission.subprocess.run",return_value=Mock(returncode=0,stdout="launch\n")):
                held=state["tasks"]["1"]
                held["launchAdmission"]=project_admission(cfg,state,1)
                held.update(active="legacy")
                state["actions"]={"legacy":dict(stage="development",status="acknowledged")}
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
            with self.assertRaisesRegex(LaunchHeld,"task #10"):
                project_admission(config,state,12)
            del state["tasks"]["10"]
            from kit.runtime.config import project_binding
            binding = project_binding(root)
            with patch("kit.runtime.admission.project_binding",return_value=binding), \
                    patch("kit.runtime.admission.ready_in_checkout",return_value=True) as ready, \
                    patch("kit.runtime.admission.subprocess.run") as run:
                run.return_value = Mock(returncode=0,stdout="launch\n")
                self.assertEqual(project_admission(config,state,12),
                                 dict(policy="launch-rules",hotFiles=["shared/file"],writeFiles=["shared/file"]))
                self.assertEqual(run.call_args.args[0][1:],["12","--sql","--file","alias/file"])
                ready.assert_called_once_with(root,12)
                run.return_value = Mock(returncode=1,stderr="launch-rules: SQL pools: (0, 1); free >= 1\n")
                with self.assertRaisesRegex(LaunchHeld,"SQL pools"):
                    project_admission(config,state,12)
                ready.return_value = False
                run.reset_mock()
                with self.assertRaisesRegex(LaunchHeld,"readiness"):
                    project_admission(config,state,12)
                run.assert_not_called()

    def test_invalid_or_ambiguous_resource_grants_are_rejected(self):
        for path in [".","../a","a/./b","/tmp/x","a//b","a\nb",None]:
            with self.subTest(path=path), self.assertRaises(Refused):
                resource_scope(dict(files=[path],sql=False,heavy=False))
        with self.assertRaises(Refused):
            resource_scope(dict(files=[],sql=0,heavy=True))
