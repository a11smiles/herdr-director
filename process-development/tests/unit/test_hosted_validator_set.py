"""The hosted validator set the kit ships is closed: staged alone, with nothing of the kit on the path, it loads.

A project's hosted runner has only the files `project_validator_files` writes under `.github/process-validator/`. A
shared script the validator imports that is not among them kills every pull request's metadata check and every train
validation, so the set is checked as the runner sees it: in a fresh interpreter, in an empty folder."""
import ast
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from kit.runtime import hosted_validator, registration, train_measure, validator_update
from kit.runtime.dispatch import Refused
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
        step = workflow_block("for source in sorted(trusted.glob")
        with tempfile.TemporaryDirectory() as tmp:
            folder, _ = staged(tmp)
            scripts = Path(tmp) / "runner-scripts"
            scripts.mkdir()
            exec(step, {"trusted": folder, "scripts": scripts, "shutil": shutil, "Path": Path})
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
            self.assertEqual(validator_update.changed(root)[0][".github/workflows/pr-metadata.yml"],
                             (KIT / "templates/ordinary-pr-metadata.yml").read_bytes())


class TrustedSourceTests(unittest.TestCase):
    def test_both_hosted_checks_read_the_set_from_the_default_branch_checkout_never_the_pull_request(self):
        for name in ("ordinary-pr-metadata.yml", "trusted-train.yml"):
            text = (KIT / "templates" / name).read_text()
            self.assertEqual(re.findall(r"(?m)^\s+ref: (.*)$", text), ["${{ github.sha }}"], name)
        ordinary = (KIT / "templates/ordinary-pr-metadata.yml").read_text()
        self.assertIn('trusted = Path(".github/process-validator")', ordinary)
        self.assertNotIn("narrow_check", ordinary)
        self.assertIn("shutil.copyfile(source, scripts / source.name)", ordinary)


def workflow_block(start_with, template="ordinary-pr-metadata.yml"):
    """The workflow step's statement that begins with `start_with`, with the lines indented below it (None when absent)."""
    lines = (KIT / "templates" / template).read_text().splitlines()
    start = next((i for i, line in enumerate(lines) if line.lstrip().startswith(start_with)), None)
    if start is None:
        return None
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip() and len(lines[i]) - len(lines[i].lstrip()) <= indent), len(lines))
    return textwrap.dedent("\n".join(lines[start:end]))


def workflow_function(name):
    """The named function of the ordinary workflow's measuring step, compiled alone (None when the step has none)."""
    return workflow_block("def " + name + "(")


UNREADABLE = runpy.run_path(str(KIT / "scripts/pr-metadata.py")).get("EXIT_JOURNAL_UNREADABLE")


class MeasureRetryTests(unittest.TestCase):
    """The validator's own exit code for a signed journal that could not be read: the step measures again, a bounded
    number of times with growing waits. Every other code (a verdict, or exit 3, another failure) is kept at once."""
    def run_measure(self, codes):
        source = workflow_function("measure")
        self.assertIsNotNone(source, "the measuring step has no retrying function")
        calls, waits = [], []
        def run(command, **kw):
            calls.append(command)
            return SimpleNamespace(returncode=codes[min(len(calls), len(codes)) - 1], stdout=b"report")
        scope = {"subprocess": SimpleNamespace(run=run, PIPE=-1, STDOUT=-2), "time": SimpleNamespace(sleep=waits.append)}
        exec(source, scope)
        return scope["measure"](["validator"], UNREADABLE), calls, waits

    def test_an_unreadable_journal_is_measured_again_after_a_wait(self):
        done, calls, waits = self.run_measure([UNREADABLE, UNREADABLE, 0])
        self.assertEqual((done.returncode, len(calls)), (0, 3))
        self.assertEqual(waits, sorted(waits))
        self.assertTrue(all(0 < wait <= 60 for wait in waits) and len(set(waits)) == len(waits))

    def test_a_journal_that_stays_unreadable_stops_after_a_bounded_number_of_tries(self):
        done, calls, waits = self.run_measure([UNREADABLE])
        self.assertEqual((done.returncode, len(calls)), (UNREADABLE, 3))
        self.assertLessEqual(sum(waits), 120)

    def test_a_verdict_is_never_measured_again(self):
        for code in (0, 1, 2, 3, 4):
            done, calls, _ = self.run_measure([code])
            self.assertEqual((done.returncode, len(calls)), (code, 1))


    def test_the_step_names_the_validators_own_code_and_never_a_literal(self):
        text = (KIT / "templates/ordinary-pr-metadata.yml").read_text()
        self.assertIn('validator["EXIT_JOURNAL_UNREADABLE"]', text)
        self.assertNotIn("returncode != 3", text)


class UnreadableJournalTests(unittest.TestCase):
    """Only a signed journal GitHub did not serve has its own exit code; every other failure stays exit 3."""
    def main_with(self, error):
        tool = runpy.run_path(str(KIT / "scripts/pr-metadata.py"))
        def failing(*args):
            raise error(tool)
        stubs = {"project": lambda: ("o/r", "main", {"trainPrefix": "train/"}), "pulls": lambda *a: {1: {"headRefOid": "a" * 40}},
                 "fetch_notes": lambda **k: None, "notes": lambda *a: {}, "validate": failing}
        with patch.dict(tool["main"].__globals__, stubs):
            with patch("sys.stderr"):
                return tool["main"](["1", "--notes-only", "--validate"])

    def test_an_unreadable_signed_journal_ends_with_its_own_code(self):
        self.assertEqual(self.main_with(lambda tool: tool["JournalUnreadable"]("the signed journal could not be read")), UNREADABLE)
        self.assertNotIn(UNREADABLE, (0, 1, 2, 3, 4))

    def test_any_other_failure_is_still_exit_three(self):
        self.assertEqual(self.main_with(lambda tool: tool["Failure"]("gh pr view failed")), 3)

    def test_the_narrow_proof_reports_a_journal_it_could_not_read_as_that_failure(self):
        tool = runpy.run_path(str(KIT / "scripts/pr-metadata.py"))
        def read(slug, branch):
            raise tool["BadInput"]("no journal") from tool["Failure"]("gh api failed")
        with self.assertRaises(tool["JournalUnreadable"]):
            tool["signed_narrow"]("o/r", "main", 1, "a" * 40, "b" * 40, read=read)

    def test_the_published_message_says_the_record_could_not_be_read_and_the_check_passes_when_run_again(self):
        summarize = workflow_function("summarize")
        self.assertIsNotNone(summarize, "the publish step has no summary function")
        scope = {}
        exec(summarize, scope)
        said = scope["summarize"](False, str(UNREADABLE), True)
        self.assertIn("could not be read", said)
        self.assertIn("run again", said)
        self.assertNotIn("needs fixing", said)
        self.assertIn("needs fixing (exit 1)", scope["summarize"](False, "1", False))
        self.assertEqual(scope["summarize"](True, "0", False), "pr-metadata: the block is valid.")


class TriggerAndGuardTests(unittest.TestCase):
    """`pull_request_target` runs the default branch's copy of the workflow and its files, never the pull request's;
    that and the checkout guard are what make executing the copied scripts safe."""
    def test_both_hosted_checks_trigger_only_on_pull_request_target(self):
        for name in ("ordinary-pr-metadata.yml", "trusted-train.yml"):
            text = (KIT / "templates" / name).read_text()
            triggers = re.search(r"(?ms)^on:\n(.*?)^(?=\S)", text)[1]
            self.assertEqual(re.findall(r"(?m)^  (\w+):", triggers), ["pull_request_target"], name)

    def test_the_default_branch_guard_runs_before_any_copied_script_is_executed(self):
        ordinary = (KIT / "templates/ordinary-pr-metadata.yml").read_text()
        guard = ordinary.index("PR event does not match its trusted checkout")
        self.assertLess(guard, ordinary.index("for source in sorted(trusted.glob"))
        self.assertLess(guard, ordinary.index("runpy.run_path"))
        train = (KIT / "templates/trusted-train.yml").read_text()
        self.assertIn("trusted checkout differs from the default branch", train)
        self.assertLess(train.index("trusted checkout differs from the default branch"), train.index("runpy.run_path"))

    def test_only_regular_files_of_the_folder_are_copied(self):
        step = workflow_block("for source in sorted(trusted.glob")
        with tempfile.TemporaryDirectory() as tmp:
            folder, _ = staged(tmp)
            (folder / "stray.py").mkdir()
            (folder / "linked.py").symlink_to(folder / "agent_logs.py")
            scripts = Path(tmp) / "runner-scripts"
            scripts.mkdir()
            exec(step, {"trusted": folder, "scripts": scripts, "shutil": shutil, "Path": Path})
            self.assertEqual(sorted(path.name for path in scripts.iterdir()), sorted(VALIDATOR_SCRIPTS))


class KeptWorkflowTests(unittest.TestCase):
    """A project's own edited workflow is never overwritten; so the update must not ship scripts it cannot run."""
    def project(self, tmp, text):
        root = Path(tmp).resolve()
        workflow = root / ".github/workflows/pr-metadata.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(text)
        return root, workflow

    def edited_old(self):
        return (Path(__file__).resolve().parents[1] / "fixtures/ordinary-pr-metadata-three-file-set.yml").read_text() + "# our note\n"

    def test_an_edited_workflow_that_copies_only_part_of_the_set_refuses_the_whole_update_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = self.project(tmp, self.edited_old())
            with self.assertRaises(Refused) as caught:
                validator_update.changed(root)
            said = str(caught.exception)
            for word in ("pr-metadata.yml", "narrow_check.py", "ModuleNotFoundError", "ordinary-pr-metadata.yml"):
                self.assertIn(word, said)
            with self.assertRaises(Refused):
                validator_update.plan(dict(project={}), root, "b" * 40, "a" * 64)

    def test_an_edited_workflow_that_copies_the_whole_folder_another_way_is_kept_and_one_that_cannot_be_read_is_refused(self):
        loop = ('          for source in sorted(trusted.glob("*.py")):\n'
                '              if source.is_file() and not source.is_symlink():\n'
                '                  shutil.copyfile(source, scripts / source.name)\n')
        template = (KIT / "templates/ordinary-pr-metadata.yml").read_text()
        self.assertIn(loop, template)
        whole = {"copytree": '          shutil.copytree(trusted, scripts, dirs_exist_ok=True)\n',
                 "cp wildcard": '          subprocess.run("cp .github/process-validator/*.py " + str(scripts), shell=True, check=True)\n',
                 "cp folder": '          subprocess.run(["cp", "-R", ".github/process-validator/.", str(scripts)], check=True)\n'}
        for name, step in whole.items():
            with self.subTest(copies=name), tempfile.TemporaryDirectory() as tmp:
                root, _ = self.project(tmp, template.replace(loop, step) + "# our note\n")
                self.assertNotIn(".github/workflows/pr-metadata.yml", validator_update.changed(root)[0])
        # A workflow the update cannot read is refused, never guessed at: the update PR's own check runs the workflow on
        # the default branch (pull_request_target), so a wrong acceptance would break every later check.
        unknown = '          subprocess.run(["fetch-validator", str(scripts)], check=True)\n'
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = self.project(tmp, template.replace(loop, unknown) + "# our note\n")
            with self.assertRaises(Refused) as caught:
                validator_update.changed(root)
            self.assertIn("restore it from templates/ordinary-pr-metadata.yml", str(caught.exception))

    def test_the_older_than_the_kit_line_carries_that_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = self.edited_old()
            def read(binding, root):
                (root / ".github/workflows").mkdir(parents=True)
                (root / ".github/workflows/pr-metadata.yml").write_text(text)
                return True
            named = hosted_validator.older(dict(), read=read)
            self.assertEqual(len(named), 1)
            self.assertIn("narrow_check.py", named[0])
            self.assertIn("restore it from templates/ordinary-pr-metadata.yml", named[0])

    def test_an_edited_workflow_that_copies_the_whole_set_or_never_uses_the_validator_is_kept_without_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, workflow = self.project(tmp, (KIT / "templates/ordinary-pr-metadata.yml").read_text() + "# our note\n")
            self.assertNotIn(".github/workflows/pr-metadata.yml", validator_update.changed(root)[0])
            workflow.write_text("name: custom\n")
            self.assertNotIn(".github/workflows/pr-metadata.yml", validator_update.changed(root)[0])
