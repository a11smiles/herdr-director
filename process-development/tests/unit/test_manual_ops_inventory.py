import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class InstalledManualOpsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.kit = Path(temporary.name) / "installed"
        self.project = Path(temporary.name) / "project"
        self.project.mkdir()
        source = Path(__file__).resolve().parents[2] / "kit"
        for name in ("manual-ops-audit", "manual_ops_audit.py", "train_project.py"):
            destination = self.kit / "scripts" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / "scripts" / name, destination)
        self.program = self.kit / "scripts/manual-ops-audit"
        for name in ("roles/demo.md", "workflows/demo.md", "adapters/codex/scripts/set-verdict",
                     "skills/test-skill/SKILL.md"):
            path = self.kit / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Example.\n")
        (self.kit / "adapters/codex/scripts/set-verdict").chmod(0o755)
        records = {p.relative_to(self.kit).as_posix(): {
            "mode": p.stat().st_mode & 0o777, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()
        } for p in self.kit.rglob("*") if p.is_file()}
        (self.kit / "release-manifest.json").write_text(json.dumps({"files": records}))
        (self.kit / "roles/unregistered.md").write_text("Run gh issue edit 1\n")
        (self.project / ".claude/skills/test-skill").mkdir(parents=True)
        (self.project / "docs").mkdir()
        (self.project / ".process-records/notes").mkdir(parents=True)
        self.folders = ["docs", "/run/process-kit/roles", "/run/process-kit/workflows"]
        self.settings = self.project / ".process-records/notes/manual-ops.json"
        self.settings.write_text(json.dumps({"folders": self.folders, "covered": []}))
        self.doc = self.project / "docs/manual.md"
        self.doc.touch()
        for argv in (["init", "-q"], ["add", "docs"]):
            subprocess.run(["git", *argv], cwd=self.project, check=True)

    def invoke(self, *args):
        return subprocess.run([self.program, *args, "--root", self.project], cwd=self.project,
                              capture_output=True, text=True)

    def checklist(self, script, quiet="/run/process-kit/scripts/manual-ops-audit", doc_script=None):
        self.doc.write_text(f"Use `{doc_script or script}` with test-skill.\n")
        path = self.project / "list.md"
        path.write_text(
            "- [ ] `docs/manual.md` (1 lines)\n"
            f"- [ ] `docs/manual.md:1` - Run tool - script: `{script}` (skill `test-skill`)\n"
            + "".join(f"- [ ] `{folder}/demo.md` (1 lines) - no manual step - checked by `{quiet}`\n"
                      for folder in self.folders[1:]))
        return self.invoke("checklist", path)

    def test_public_gate_scans_registered_guides_and_checks_both_installed_spellings(self):
        result = self.invoke("scan")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("3 files scanned", result.stdout)
        result = self.checklist("/run/process-kit/adapters/codex/scripts/set-verdict",
                                "$HOME/.process/scripts/manual-ops-audit",
                                "$HOME/.process/adapters/codex/scripts/set-verdict")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_rejects_external_unregistered_and_nonexecutable_scripts(self):
        rogue = self.kit / "scripts/unregistered"
        shutil.copy2(self.program, rogue)
        for path in ("/bin/sh", "../installed/scripts/manual-ops-audit",
                     "/run/process-kit/scripts/../scripts/manual-ops-audit",
                     "/run/process-kit/scripts/unregistered", "/run/process-kit/scripts/train_project.py"):
            with self.subTest(path=path):
                result = self.checklist(path)
                self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
                self.assertIn(path, result.stdout)
        result = self.checklist("/run/process-kit/scripts/manual-ops-audit",
                                "/run/process-kit/adapters/codex/scripts/set-verdict")
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        self.assertIn("no manual step", result.stdout)

    def test_installed_rows_accept_registered_skills_without_a_project_copy(self):
        (self.project / ".claude/skills/test-skill").rmdir()
        script = "/run/process-kit/adapters/codex/scripts/set-verdict"
        result = self.checklist(script)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        (self.kit / "skills/test-skill/SKILL.md").unlink()
        result = self.checklist(script)
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        self.assertIn("skill test-skill does not exist", result.stdout)

    def test_unregistered_folder_and_manifest_entry_replaced_with_symlink_are_refused(self):
        self.settings.write_text(json.dumps({"folders": ["/run/process-kit/scripts"], "covered": []}))
        self.assertEqual(self.invoke("scan").returncode, 2)
        self.settings.write_text(json.dumps({"folders": self.folders, "covered": []}))
        guide = self.kit / "roles/demo.md"
        guide.unlink()
        guide.symlink_to(self.doc)
        self.assertEqual(self.invoke("scan").returncode, 2)
