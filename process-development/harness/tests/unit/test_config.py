import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from kit.runtime.config import project_binding, Refused


class ConfigTests(unittest.TestCase):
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
                tracker = result["project"]["tracker"]
                self.assertEqual({key: tracker[key] for key in project["tracker"]}, project["tracker"])
                self.assertEqual(tracker["iterationTaskCap"], 150)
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
