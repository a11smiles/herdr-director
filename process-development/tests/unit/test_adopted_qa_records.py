from pathlib import Path
import re
import runpy
import tempfile
import unittest


KIT = Path(__file__).resolve().parents[2] / "kit"
GUIDES = ("roles/reviewer.md", "roles/qa-analyst.md", "definitions/qa-matrix.md",
          "definitions/qa-gate.md", "definitions/definition-of-complete.md")


class AdoptedQaRecordsTests(unittest.TestCase):
    def test_recorder_refusals_name_the_installed_procedure(self):
        recorder = runpy.run_path(str(KIT / "scripts/record_exemption.py"))
        skill = "skills/record-exemption/SKILL.md"
        self.assertTrue((KIT / skill).is_file())
        refusals = [recorder["argument_refusal"]('invalid "quote"', None, None, []),
                    recorder["NOT_EXEMPTABLE"] % "test failed"]
        for refusal in refusals:
            self.assertIn(skill, refusal)
            self.assertNotIn(".process/project/", refusal)

    def test_current_inline_guidance_resolves_against_the_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            notes = root / ".process-records/notes"
            notes.mkdir(parents=True)
            for name in ("qa.md", "reviewer.md", "qa-matrix-exemptions.md", "qa-gate-terms.md", "complete-checks.md"):
                (notes / name).touch()
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text("{}")
            for guide in GUIDES:
                with self.subTest(guide=guide):
                    text = (KIT / guide).read_text()
                    self.assertNotRegex(text, r"`\.\./project(?:/|\.json)")
                    names = re.findall(r"`(\.process(?:-records/notes(?:/[\w.-]+)?|/project\.json))`", text)
                    self.assertTrue(names)
                    for name in names:
                        self.assertTrue((root / name).exists(), name)

    def test_head_exemptions_prefer_adopted_records_and_validate_them(self):
        matrix = runpy.run_path(str(KIT / "scripts/qa-matrix.py"))
        read = matrix["read_exemptions"]
        table = "| Id | Ruling | Until | Quote |\n| --- | --- | --- | --- |\n| row | %s | end | yes |\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adopted = root / ".process-records/notes/qa-matrix-exemptions.md"
            legacy = root / ".process/project/qa-matrix-exemptions.md"
            self.assertEqual(read(root, ["row"]), {})
            legacy.parent.mkdir(parents=True)
            legacy.write_text(table % "archived")
            self.assertEqual(read(root, ["row"]), {"row": "archived, until end (yes)"})
            adopted.parent.mkdir(parents=True)
            adopted.write_text(table % "current")
            self.assertEqual(read(root, ["row"]), {"row": "current, until end (yes)"})
            adopted.write_text((table % "current").replace("| row |", "| other |"))
            with self.assertRaisesRegex(matrix["Failure"], "not a matrix id"):
                read(root, ["row"])
