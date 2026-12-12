"""The shared runtime serves every project: it holds no project's names, and it runs against a project it has never seen."""
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

try:
    import markdown_it  # noqa: F401
except ImportError:  # the instruction check needs its hash-pinned parser (requirements-instructions.txt)
    markdown_it = None

KIT = Path(__file__).resolve().parents[2] / "kit"
if not KIT.is_dir():
    KIT = Path(__file__).resolve().parents[3] / ".process"
SCRIPTS = KIT / "scripts"

# Names of the projects this runtime was written beside; the shared files must not carry them as behaviour or prose.
FORBIDDEN = re.compile(r"(?<![A-Za-z])(multipli|discipledchurch)(?![a-z])", re.I)
# An originating project's issue numbers and review-round shorthand (TD-n, P1-n, ruling Qn, Copilot rn, QA rn); only the
# clearly generic example numbers 123, 456 and 789 may follow a "#".
ORIGIN = re.compile(r"#(?!0?(?:123|456|789)\b)\d{3,5}\b|\b(?:TD-\d+|P\d-\d+|ruling Q\d+|Copilot r\d+|QA r\d+)\b")


def neutral_project(root):
    """A repository nothing in the runtime was written for: other owner, name, default branch, board and status words."""
    subprocess.run(["git", "init", "-q", "-b", "trunk", str(root)], check=True)
    (root / ".process").mkdir()
    project = {"repository": {"slug": "orbit-labs/zephyr-api", "defaultBranch": "trunk"},
               "tracker": {"owner": "orbit-labs", "number": 7, "statusField": "Stage", "doneStatus": "Shipped",
                           "iterationTaskCap": 3},
               "hotFiles": ["lib/core.rs"],
               "portability": {"terms": ["zephyr"]}}
    (root / ".process/project.json").write_text(json.dumps(project))
    (root / "lib").mkdir()
    (root / "lib/core.rs").write_text("fn main() {}\n")
    identity = ["-c", "user.name=fixture", "-c", "user.email=fixture@example.test"]
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), *identity, "commit", "-qm", "start"], check=True)
    subprocess.run(["git", "-C", str(root), "checkout", "-q", "-b", "issue-12-core-work"], check=True)
    return project


class NeutralProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "zephyr-api"
        self.root.mkdir()
        self.project = neutral_project(self.root)

    def test_hot_files_claims_follow_the_projects_own_files_and_branch(self):
        def run(*args):
            return subprocess.run([SCRIPTS / "hot-files", *args], cwd=self.root, capture_output=True, text=True, timeout=30,
                                  env={"PATH": os.environ["PATH"], "HOME": str(self.root.parent)})
        claimed = run("claim", "lib/core.rs", "--task", "12", "--session", "s1")
        self.assertEqual((claimed.returncode, claimed.stderr), (0, ""))
        listed = run("list")
        self.assertEqual(listed.returncode, 0)
        self.assertIn("lib/core.rs", listed.stdout)
        self.assertIn("issue-12-core-work", listed.stdout)
        self.assertEqual(run("claim", "lib/other.rs", "--task", "12", "--session", "s1").returncode, 2)
        self.assertEqual(run("release", "lib/core.rs", "--task", "12").returncode, 0)

    def test_board_and_repository_settings_are_read_from_the_project_not_assumed(self):
        guard = runpy.run_path(str(SCRIPTS / "done-guard.py"))
        owner, number, field, done, query = guard["settings"](str(self.root))
        self.assertEqual((owner, number, field, done), ("orbit-labs", 7, "Stage", "Shipped"))
        self.assertEqual(query, 'repo:orbit-labs/zephyr-api "Stage":"Shipped"')
        schema = KIT / "policy/project.schema.json"
        cap = runpy.run_path(str(SCRIPTS / "new_issue.py"))["task_cap"](self.root / ".process/project.json", schema)
        self.assertEqual(cap, 3)
        rule = json.loads(schema.read_text())["properties"]["repository"]["properties"]["slug"]["pattern"]
        self.assertTrue(re.fullmatch(rule, self.project["repository"]["slug"]))

    @unittest.skipIf(markdown_it is None, "markdown-it-py is not installed")
    def test_instruction_check_reports_the_projects_own_terms_and_nothing_of_another_project(self):
        (self.root / ".process/guide.md").write_text("Notes on the zephyr service.\n")
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            check = runpy.run_path(str(SCRIPTS / "check_instructions.py"))
        self.assertEqual(check["portability"](self.root), [".process/guide.md:1: project-specific term: zephyr"])


class SharedFilesTests(unittest.TestCase):
    def test_no_shared_file_names_a_project(self):
        found = []
        for path in sorted(KIT.rglob("*")):
            relative = path.relative_to(KIT).as_posix()
            if "__pycache__" in path.parts or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            found += ["%s:%d" % (relative, number) for number, line in enumerate(text.splitlines(), 1)
                      if FORBIDDEN.search(line) or ORIGIN.search(line)]
        self.assertEqual(found, [])
        self.assertTrue(ORIGIN.search("fixes #2301") and ORIGIN.search("ruling Q7") and not ORIGIN.search("see #123 and #12"))

    def test_shared_defaults_and_scripts_fix_no_temporary_folder_or_package_manager_prefix_in_a_default_setting(self):
        self.assertNotIn("/tmp", (KIT / "config.json").read_text())
        for folder in ("scripts", "runtime"):
            for path in sorted((KIT / folder).glob("*.py")):
                with self.subTest(file=path.name):
                    self.assertNotIn("/tmp/claude", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
