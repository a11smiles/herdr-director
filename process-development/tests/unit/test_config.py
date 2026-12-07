import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from kit.runtime.config import project_binding, registered_program, Refused
from kit.runtime.registration import initialize_project
from kit.runtime.train_source import git


class ConfigTests(unittest.TestCase):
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
            with patch("kit.runtime.registration.git", side_effect=read):
                result = initialize_project(root, "example/project")
            file = Path(result["path"])
            self.assertTrue(result["created"])
            data = json.loads(file.read_bytes())
            self.assertEqual(data["repository"]["defaultBranch"], "trunk")
            self.assertEqual(data["train"]["branchPrefix"], "train/")
            kit = Path(__file__).resolve().parents[2]/"kit"
            workflow = ".github/workflows/trusted-train.yml"
            assets = {workflow: kit/"templates/trusted-train.yml"}
            for name in ("agent_logs.py", "train_project.py", "pr-metadata.py"):
                assets[".github/process-validator/"+name] = kit/"scripts"/name
            self.assertEqual(set(result["installed"]), set(assets))
            for path, source in assets.items():
                self.assertEqual((root/path).read_bytes(), source.read_bytes())
            data["director"]["settings"]["openPrLimit"] = 1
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

    def test_portable_project_rejects_private_values_and_accepts_shared_policy_patterns(self):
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
    def test_worktree_root_and_identity(self):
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
                self.assertEqual(result["project"]["tracker"],project["tracker"])
            file.write_text("{}")
            with self.assertRaises(Refused):
                project_binding(folder)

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
