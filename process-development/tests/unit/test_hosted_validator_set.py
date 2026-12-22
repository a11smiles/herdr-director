"""The hosted validator set the kit ships is closed: staged alone, with nothing of the kit on the path, it loads.

A project's hosted runner has only the files `project_validator_files` writes under `.github/process-validator/`. A
shared script the validator imports that is not among them kills every pull request's metadata check and every train
validation, so the set is checked as the runner sees it: in a fresh interpreter, in an empty folder."""
import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace

from kit.runtime import registration, train_measure, validator_update
from kit.runtime.registration import previous_validator, project_validator_files

VALIDATOR_SCRIPTS = getattr(registration, "VALIDATOR_SCRIPTS", ())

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


class DeclaredSetTests(unittest.TestCase):
    """The declared list is the one source: what is written, measured, copied by the workflow and documented follows it."""
    def test_the_declared_set_is_what_init_project_writes_and_includes_the_shared_narrow_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, names = staged(tmp)
            self.assertEqual(names, sorted(VALIDATOR_SCRIPTS))
            self.assertIn("narrow_check.py", VALIDATOR_SCRIPTS)

    def test_the_measurement_key_covers_every_file_of_the_set(self):
        for name in VALIDATOR_SCRIPTS:
            self.assertIn("scripts/" + name, train_measure.KIT_FILES)

    def test_the_installation_guide_names_every_file_of_the_set(self):
        text = (KIT / "guide/installation.md").read_text()
        paragraph = next(line for line in text.splitlines() if "process-validator" in line and "pr-metadata" in line)
        for name in VALIDATOR_SCRIPTS:
            self.assertIn("`scripts/" + name + "`", paragraph)

    def test_the_ordinary_workflow_stages_the_whole_set_for_its_runner(self):
        text = (KIT / "templates/ordinary-pr-metadata.yml").read_text()
        step = re.search(r"(?m)^( +)for [^\n]*:\n\1 +shutil\.copyfile\([^\n]*\n", text)
        with tempfile.TemporaryDirectory() as tmp:
            folder, _ = staged(tmp)
            scripts = Path(tmp) / "runner-scripts"
            scripts.mkdir()
            exec(textwrap.dedent(step[0]), {"trusted": folder, "scripts": scripts, "shutil": shutil, "Path": Path})
            self.assertEqual(sorted(path.name for path in scripts.iterdir()), sorted(VALIDATOR_SCRIPTS))


class UpdateTests(unittest.TestCase):
    def test_a_project_holding_the_earlier_three_files_is_brought_the_fourth_by_the_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder, _ = staged(tmp)
            (folder / "narrow_check.py").unlink(missing_ok=True)
            changes, _ = validator_update.changed(root)
            self.assertIn(".github/process-validator/narrow_check.py", changes)
            self.assertNotIn(".github/process-validator/agent_logs.py", changes)

    def test_the_workflow_installed_before_the_set_grew_is_recognised_and_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            workflow = root / ".github/workflows/pr-metadata.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_bytes((Path(__file__).resolve().parents[1] / "fixtures/ordinary-pr-metadata-three-file-set.yml").read_bytes())
            self.assertTrue(previous_validator(root, workflow))
            self.assertEqual(project_validator_files(root)[workflow], (KIT / "templates/ordinary-pr-metadata.yml").read_bytes())


class TrustedSourceTests(unittest.TestCase):
    def test_both_hosted_checks_read_the_set_from_the_default_branch_checkout_never_the_pull_request(self):
        for name in ("ordinary-pr-metadata.yml", "trusted-train.yml"):
            text = (KIT / "templates" / name).read_text()
            self.assertEqual(re.findall(r"(?m)^\s+ref: (.*)$", text), ["${{ github.sha }}"], name)
        ordinary = (KIT / "templates/ordinary-pr-metadata.yml").read_text()
        self.assertIn('trusted = Path(".github/process-validator")', ordinary)
        self.assertNotIn("narrow_check", ordinary)
        self.assertIn("shutil.copyfile(source, scripts / source.name)", ordinary)


def workflow_function(name):
    """The named function of the ordinary workflow's measuring step, compiled alone (None when the step has none)."""
    lines = (KIT / "templates/ordinary-pr-metadata.yml").read_text().splitlines()
    start = next((i for i, line in enumerate(lines) if line.lstrip().startswith("def " + name + "(")), None)
    if start is None:
        return None
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip() and len(lines[i]) - len(lines[i].lstrip()) <= indent), len(lines))
    return textwrap.dedent("\n".join(lines[start:end]))


class MeasureRetryTests(unittest.TestCase):
    """Exit 3 of the validator is a GitHub-side failure (a gh or git call, an unreadable signed journal): the step
    measures again, a bounded number of times with growing waits, and never retries a verdict."""
    def run_measure(self, codes):
        source = workflow_function("measure")
        self.assertIsNotNone(source, "the measuring step has no retrying function")
        calls, waits = [], []
        def run(command, **kw):
            calls.append(command)
            return SimpleNamespace(returncode=codes[min(len(calls), len(codes)) - 1], stdout=b"report")
        scope = {"subprocess": SimpleNamespace(run=run, PIPE=-1, STDOUT=-2), "time": SimpleNamespace(sleep=waits.append)}
        exec(source, scope)
        return scope["measure"](["validator"]), calls, waits

    def test_an_unreadable_journal_is_measured_again_after_a_wait(self):
        done, calls, waits = self.run_measure([3, 3, 0])
        self.assertEqual((done.returncode, len(calls)), (0, 3))
        self.assertEqual(waits, sorted(waits))
        self.assertTrue(all(0 < wait <= 60 for wait in waits) and len(set(waits)) == len(waits))

    def test_a_journal_that_stays_unreadable_stops_after_a_bounded_number_of_tries(self):
        done, calls, waits = self.run_measure([3])
        self.assertEqual((done.returncode, len(calls)), (3, 3))
        self.assertLessEqual(sum(waits), 120)

    def test_a_verdict_is_never_measured_again(self):
        for code in (0, 1, 2, 4):
            done, calls, _ = self.run_measure([code])
            self.assertEqual((done.returncode, len(calls)), (code, 1))
