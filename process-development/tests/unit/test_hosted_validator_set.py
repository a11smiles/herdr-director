"""The hosted validator set the kit ships is closed: staged alone, with nothing of the kit on the path, it loads.

A project's hosted runner has only the files `project_validator_files` writes under `.github/process-validator/`. A
shared script the validator imports that is not among them kills every pull request's metadata check and every train
validation, so the set is checked as the runner sees it: in a fresh interpreter, in an empty folder."""
import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from kit.runtime.registration import project_validator_files

KIT = Path(project_validator_files.__code__.co_filename).resolve().parents[1]
CLEAN_ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent"}


def staged(folder):
    """The validator scripts exactly as init-project writes them, in `folder`, and nothing else."""
    root = Path(folder).resolve()
    names = []
    for path, content in project_validator_files(root).items():
        if path.parent == root / ".github/process-validator":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            names.append(path.name)
    return root / ".github/process-validator", sorted(names)


class HostedValidatorSetTests(unittest.TestCase):
    def test_the_ordinary_check_starts_from_the_staged_set_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, _ = staged(tmp)
            done = subprocess.run([sys.executable, "-IB", str(folder / "pr-metadata.py")], cwd=tmp, env=CLEAN_ENV,
                                  capture_output=True, text=True)
            self.assertNotIn("ModuleNotFoundError", done.stderr)
            self.assertIn("usage: pr-metadata", done.stderr)

    def test_the_train_check_loads_from_the_staged_set_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            staged(tmp)
            code = "import runpy; runpy.run_path('.github/process-validator/pr-metadata.py')['project']"
            done = subprocess.run([sys.executable, "-c", code], cwd=tmp, env=CLEAN_ENV, capture_output=True, text=True)
            self.assertNotIn("ModuleNotFoundError", done.stderr)

    def test_every_import_of_the_set_resolves_inside_the_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, names = staged(tmp)
            own = {name[:-3] for name in names}
            for name in names:
                for node in ast.walk(ast.parse((folder / name).read_text())):
                    modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                               else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else [])
                    for module in modules:
                        top = module.split(".")[0]
                        self.assertTrue(not top or top in sys.stdlib_module_names or top in own,
                                        f"{name} imports {module}, which the hosted set does not ship")
