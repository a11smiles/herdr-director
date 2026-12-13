import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import doctor


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def project(self, tracker=None):
        folder = self.root / "project"
        (folder / ".process").mkdir(parents=True)
        for command in (["init", "-q", "-b", "main"], ["remote", "add", "origin", "https://github.com/example/widgets.git"]):
            subprocess.run(["git", "-C", str(folder), *command], check=True, capture_output=True)
        (folder / ".process/project.json").write_text(json.dumps(
            dict(repository=dict(slug="example/widgets"), tracker=tracker or dict(number=1))))
        return folder

    def test_a_folder_that_is_not_a_project_gets_a_plain_instruction(self):
        rows = doctor.check(self.root, home=self.root / "home")
        self.assertFalse(rows[0]["ok"])
        self.assertIn("process init-project", rows[0]["fix"])

    def test_an_unregistered_project_says_how_to_register_and_start_will_not_work(self):
        folder = self.project()
        with patch.dict(os.environ, dict(HOME=str(self.root))), \
                patch.object(doctor.shutil, "which", return_value="/bin/x"):
            rows = doctor.check(folder, home=self.root / "home", home_app=str(self.root / "app"),
                                run=lambda *a, **k: subprocess.CompletedProcess(a, 0))
        text = doctor.report(rows)
        self.assertIn("process register", text)
        self.assertIn("director-start", text)
        self.assertIn("will NOT work yet", text)

    def test_a_clean_report_says_start_will_work(self):
        self.assertTrue(doctor.report([dict(ok=True, what="everything", fix="")]).endswith("Typing `start` will work here."))
