import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from kit.runtime.config import project_binding, registered_program, Refused
from kit.runtime.registration import initialize_project
from kit.runtime.train_source import git


class ConfigTests(unittest.TestCase):
    def test_installed_train_record_uses_shared_prefix_and_respects_project_override(self):
        kit=Path(__file__).resolve().parents[2]/"kit"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/".process").mkdir()
            for train,prefix in (({},"train/"),({"branchPrefix":"release/"},"release/")):
                (root/".process/project.json").write_text(json.dumps({"repository":{"slug":"org/project"},"train":train}))
                code="import runpy,sys; print(runpy.run_path(sys.argv[1])['read_project']()[1])"
                import os
                out=subprocess.check_output([sys.executable,"-IB","-c",code,kit/"scripts/train-record.py"],
                    env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),text=True)
                self.assertEqual(out.strip(),prefix)

    def test_installed_and_hosted_pr_policy_classify_the_same_paths_and_checks(self):
        from kit.runtime.registration import project_validator_files
        from kit.runtime.coaching_changes import coaching_lane
        from kit.runtime.settings import shared_settings
        kit = Path(__file__).resolve().parents[2] / "kit"
        project = {"prMetadata": {"agentAuthors": "@process", "requiredChecks": ["criteria"],
            "riskPaths": {"R2": {"authentication,authorization": [{"app/api": ["session.py"]}]}}}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for path, content in project_validator_files(root).items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            inspect = """import json,runpy,sys
tool=runpy.run_path(sys.argv[1])
project=json.loads(sys.argv[2])
settings=tool['settings_of'](project)
personal=tool['settings_of']({**project,'prMetadata':{**project['prMetadata'],'security':{'intermediateModel':'explicit'}}})
stage=tool['settings_of']({**project,'stageTargets':{'security':{'harness':'claude','model':'assigned'}}})
print(json.dumps([tool['risk_floor']([p],settings)[:2] for p in ['README.md','app/api/session.py','other/session.py']]
    + [settings['requiredChecks'][0]['name'],settings['agentAuthors'],settings['security']['intermediateModel'],
       settings['securityHarness'],personal['security']['intermediateModel'],stage['securityHarness'],stage['security']['intermediateModel']]))"""
            for script in (kit/"scripts/pr-metadata.py",root/".github/process-validator/pr-metadata.py"):
                output = subprocess.check_output([sys.executable, "-IB", "-c", inspect, script, json.dumps(project)])
                self.assertEqual(json.loads(output), [["R0", ["documentation"]],
                    ["R2", ["authentication","authorization"]], ["R0", []], "criteria",
                    shared_settings()["prMetadataPolicy"]["agentAuthors"], "gpt-6.2-sol", "codex", "explicit", "claude", "assigned"])
            self.assertEqual(coaching_lane(project, ["README.md"]), "Standard")
            self.assertEqual(coaching_lane(project, ["app/api/session.py"]), "High")

    def test_partial_train_override_drives_both_real_promotion_slots(self):
        from datetime import datetime, timezone
        from kit.runtime.settings import migrate_schedules, schedule_settings
        from kit.runtime.scheduler import due
        project = {"train": {"timeZone": "UTC", "promotions": ["07:05", "15:40"]}}
        plan = schedule_settings(project)
        for hour, minute, expected in [(7, 5, True), (15, 40, True), (7, 40, False), (15, 5, False)]:
            at = datetime(2026, 12, 7, hour, minute, tzinfo=timezone.utc)
            self.assertEqual(any(job == "train-promotion" for job, _ in due(
                "example/project", at, schedules=plan, train_enabled=True)), expected)
        migrated = {}
        migrate_schedules(migrated, {"jobs": {"train-build": {"minutes": [17]},
                          "train-promotion": {"minutes": [30], "hours": [1, 13]}}})
        self.assertEqual(migrated, {})

    def test_shared_programs_work_without_checkout_wrappers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            roles = {"startTask": "set-status.sh", "setStatus": "set-status.sh", "planRecord": "plan_review.py"}
            scripts = dict.fromkeys(roles, "@process")
            binding = {"root": str(root), "project": {"scripts": scripts}}
            installed = Path(__file__).resolve().parents[2] / "kit/scripts"
            for role, filename in roles.items():
                program = registered_program(binding, role)
                self.assertEqual(program, installed / filename)
                self.assertTrue(program.is_file())
            (root / "escape").symlink_to(installed / "set-status.sh")
            scripts["setStatus"] = "escape"
            with self.assertRaises(Refused):
                registered_program(binding, "setStatus")

    def test_initialize_from_origin_keeps_existing_project_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-qb", "feature", root], check=True)
            git(root, "remote", "add", "origin", "git@github.com:example/project.git")
            def read(repo, *args):
                if args == ("ls-remote", "--symref", "origin", "HEAD"):
                    return "ref: refs/heads/trunk\tHEAD"
                return git(repo, *args)
            signers = root/"publisher-signers"
            signers.write_text("process-journal ssh-ed25519 fixture-journal\ngovernor ssh-ed25519 fixture-governor\n")
            with patch("kit.runtime.registration.git", side_effect=read), patch(
                    "kit.runtime.registration.broker_profile", return_value={"allowedSigners": str(signers)}):
                result = initialize_project(root, "example/project")
            file = Path(result["path"])
            self.assertTrue(result["created"])
            data = json.loads(file.read_bytes())
            self.assertEqual(data["repository"]["defaultBranch"], "trunk")
            self.assertEqual(set(data), {"repository"})
            self.assertEqual(project_binding(root)["project"]["train"]["branchPrefix"], "train/")
            kit = Path(__file__).resolve().parents[2]/"kit"
            workflow = ".github/workflows/trusted-train.yml"
            assets = {workflow: kit/"templates/trusted-train.yml"}
            for name in ("agent_logs.py", "train_project.py", "pr-metadata.py"):
                assets[".github/process-validator/"+name] = kit/"scripts"/name
            self.assertEqual(set(result["installed"]), {*assets, ".process/journal.allowed-signers"})
            self.assertEqual((file.parent/"journal.allowed-signers").read_text(), "process-journal ssh-ed25519 fixture-journal\n")
            for path, source in assets.items():
                if source.name == "train_project.py":
                    import runpy
                    adapter = runpy.run_path(str(root/path))["effective_project"]
                    self.assertEqual(adapter({})["train"]["branchPrefix"], project_binding(root)["project"]["train"]["branchPrefix"])
                    self.assertEqual(adapter({"train": {"branchPrefix": "release/"}})["train"]["branchPrefix"], "release/")
                else:
                    self.assertEqual((root/path).read_bytes(), source.read_bytes())
            data["director"] = {"settings": {"openPrLimit": 1}}
            original = json.dumps(data)
            file.write_text(original)
            self.assertFalse(initialize_project(root, "example/project")["created"])
            self.assertEqual(file.read_text(), original)
            self.assertEqual(initialize_project(root, "example/project")["installed"], [])
            (root/workflow).unlink()
            self.assertEqual(initialize_project(root, "example/project")["installed"], [workflow])
            (root/workflow).write_text("project-owned workflow")
            (root/".github/process-validator/agent_logs.py").unlink()
            with self.assertRaisesRegex(Refused, "trusted-train.yml"):
                initialize_project(root, "example/project")
            self.assertEqual((root/workflow).read_text(), "project-owned workflow")
            self.assertFalse((root/".github/process-validator/agent_logs.py").exists())
            self.assertEqual(file.read_text(), original)
            (root/workflow).write_bytes(assets[workflow].read_bytes())
            self.assertEqual(initialize_project(root, "example/project")["installed"],
                             [".github/process-validator/agent_logs.py"])
            with self.assertRaises(Refused):
                initialize_project(root, "example/other")
            file.write_text("invalid existing file")
            with self.assertRaises(Refused):
                initialize_project(root, "example/project")
            self.assertEqual(file.read_text(), "invalid existing file")

    def test_install_refuses_a_linked_workflows_directory_before_writing_project_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"project"
            outside = Path(tmp)/"outside"
            outside.mkdir()
            subprocess.run(["git","init","-q",root],check=True)
            git(root,"remote","add","origin","https://github.com/example/project.git")
            (root/".github").mkdir()
            (root/".github/workflows").symlink_to(outside)
            with self.assertRaisesRegex(Refused, "validator path"):
                initialize_project(root, "example/project")
            self.assertEqual(list(outside.iterdir()), [])
            self.assertFalse((root/".process/project.json").exists())
            self.assertFalse((root/".github/process-validator").exists())

    def test_worktree_root_and_identity_and_portable_project_rejects_private_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            folder = root / ".process"
            folder.mkdir()
            file = folder / "project.json"
            projects = json.loads((Path(__file__).resolve().parents[1]/"fixtures/projects.json").read_bytes())
            for project in projects:
                file.write_text(json.dumps(project))
                result = project_binding(folder)
                self.assertEqual(result["root"], str(root))
                self.assertEqual(result["slug"],project["repository"]["slug"])
                tracker = result["project"]["tracker"]
                self.assertEqual({key: tracker[key] for key in project["tracker"]}, project["tracker"])
                self.assertEqual(tracker["iterationTaskCap"], 150)
            file.write_text("{}")
            with self.assertRaises(Refused):
                project_binding(folder)

        # a portable project rejects private values and accepts shared policy patterns
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            path=root/".process/project.json"
            path.parent.mkdir()
            basic=dict(repository=dict(slug="o/r",defaultBranch="main"))
            for private in ({"clientSecret":"credential"},["/Users/example/projects/local"],
                            {"test":["-----BEGIN OPENSSH PRIVATE KEY-----"]}):
                path.write_text(json.dumps(dict(basic,extension=private)))
                with self.assertRaises(Refused):
                    project_binding(root)
            path.write_text(json.dumps(dict(basic,sandbox={"writeProtected":["/Users/**/.dotnet/tools"]})))
            self.assertEqual(project_binding(root)["project"]["sandbox"]["writeProtected"],["/Users/**/.dotnet/tools"])

    def test_escape_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "r"
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            folder = root / ".process"
            folder.mkdir()
            outside = Path(directory) / "out"
            outside.write_text('{"repository":{"slug":"o/r","defaultBranch":"main"}}')
            (folder / "project.json").symlink_to(outside)
            with self.assertRaises(Refused):
                project_binding(folder)
            # an unusable checkout, repository slug or default branch is refused as well
            with self.assertRaisesRegex(Refused, "registered project checkout"):
                project_binding(directory)
            (folder / "project.json").unlink()
            for name, project, message in (("slug", {"repository": {"slug": "not a slug", "defaultBranch": "main"}},
                                            "repository slug"),
                                           ("branch", {"repository": {"slug": "o/r", "defaultBranch": "-main"}},
                                            "default branch")):
                (folder / "project.json").write_text(json.dumps(project))
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    project_binding(folder)


class ProgramAndPrivateConfigurationTests(unittest.TestCase):
    def test_registered_programs_must_be_relative_and_stay_inside_the_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "bin").mkdir()
            (root / "bin/start").write_text("#!/bin/sh\n")
            for value in (None, "", 7, "/bin/sh", "../start", "bin/../../start"):
                with self.subTest(value=value), self.assertRaisesRegex(Refused, "invalid registered project program"):
                    registered_program({"root": str(root), "project": {"scripts": {"startTask": value}}}, "startTask")
            binding = {"root": str(root), "project": {"scripts": {"startTask": "bin/start"}}}
            self.assertEqual(registered_program(binding, "startTask"), root / "bin/start")
            with self.assertRaisesRegex(Refused, "invalid registered project program"):
                registered_program(binding, "unregistered")

    def test_broker_configuration_must_be_an_owner_private_regular_file(self):
        from kit.runtime.config import board_action_enabled, broker_config, private_configuration
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good = root / "good.json"
            good.write_text('{"witness": "w"}')
            good.chmod(0o600)
            self.assertEqual(private_configuration(good), {"witness": "w"})
            link = root / "link.json"
            link.symlink_to(good)
            shared = root / "shared.json"
            shared.write_text("{}")
            shared.chmod(0o640)
            for name, path, message in (("symlink", link, "symlink"), ("group readable", shared, "owner-private"),
                                        ("directory", root, "owner-private")):
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    private_configuration(path)
            with patch("pathlib.Path.home", return_value=root):
                self.assertEqual(broker_config("o/p"), broker_config("o/p"))
                self.assertNotEqual(broker_config("o/p"), broker_config("o/q"))
                self.assertEqual(broker_config("o/p").parent, root / ".process/brokers")
        statuses = {"tracker": {"statuses": {"Ready": "x"}}}
        self.assertTrue(board_action_enabled({"scripts": {"setStatus": "custom.sh"}}, "setStatus"))
        self.assertFalse(board_action_enabled({"scripts": {"setStatus": "@process"}}, "setStatus"))
        self.assertTrue(board_action_enabled(dict(statuses, scripts={"setStatus": "@process"}), "setStatus"))
        self.assertFalse(board_action_enabled(dict(statuses), "setStatus"))
