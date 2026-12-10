from pathlib import Path
import tempfile
import unittest
from kit.runtime.skills import assigned_context,Refused
from kit.runtime.skills import herdr_guidance, STAGE_SKILLS
from kit.runtime.dispatch import PROJECT_STAGES,STAGES


class SkillTests(unittest.TestCase):
    def test_scheduled_review_guides_link_the_installed_exemption_procedure(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "guidance"
            herdr_guidance(folder, "worker", "plan")
            target = folder / "skills/record-exemption/SKILL.md"
            procedure = target.read_text()
            for name in ("codex-review.md", "hourly-train-build.md", "twice-daily-merge-train.md"):
                guide = folder / "adapters/codex" / name
                link = "../../skills/record-exemption/SKILL.md#verify-at-train-time"
                with self.subTest(name=name):
                    self.assertIn(f"]({link})", guide.read_text())
                    self.assertTrue((guide.parent / link.split("#")[0]).samefile(target))
            self.assertIn("## Verify at train time", procedure)
            self.assertIn("verify-train <pr>", procedure)
            self.assertIn("verify-train <prs> --apply --train <train> --report <file>", procedure)

    def test_every_worker_stage_has_an_explicit_instruction_set(self):
        self.assertEqual(set(STAGE_SKILLS), STAGES | PROJECT_STAGES | {"director"})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/"guidance"
            herdr_guidance(folder,"worker","plan")
            self.assertEqual({p.name for p in folder.glob("skill-*.md")},{"skill-plan-approval.md"})
            guide = folder/"skill-plan-approval.md"
            self.assertEqual(guide.read_bytes(),(folder/"skills/plan-approval/SKILL.md").read_bytes())
            for entry, revision in [(guide,"For a revision"),(folder/"workflows/plan-approval.md","On a completed rejection")]:
                contents=entry.read_text()
                stop=contents.index("On exit 5, stop automatic review immediately.")
                self.assertLess(contents.index("Needs Review for human review",stop), contents.index(revision,stop))
            self.assertIn("written acceptance criterion",guide.read_text())
            self.assertEqual(guide.stat().st_mode & 0o222,0)
            template=folder/"templates/pr-body.md"
            self.assertIn("Closes #<task>",template.read_text())
            self.assertIn("rule 7 of",template.read_text())
            self.assertNotIn("rule 10 of",template.read_text())
            self.assertTrue((folder/"definitions/definition-of-complete.md").is_file())
            self.assertTrue((folder/"pr-metadata-rubric.md").is_file())
            self.assertEqual(template.stat().st_mode & 0o222,0)
            for adapter, entry in (("codex","codex-review.md"),("claude","README.md"),
                                   ("copilot","copilot-instructions.md"),("herdr","README.md")):
                manual = folder/"adapters"/adapter/entry
                self.assertTrue(manual.is_file(), adapter)
                self.assertEqual(manual.stat().st_mode & 0o222,0)
                self.assertTrue((manual.parent/"../../guide/herdr.md").is_file())
            self.assertFalse((folder/"adapters/codex/scripts/set-verdict").exists())
            specialist=folder/"skills/database-migrations/SKILL.md"
            self.assertTrue(specialist.is_file())
            self.assertEqual(specialist.stat().st_mode & 0o222,0)
            self.assertFalse((folder/"skill-database-migrations.md").exists())
            for role,stage in (("reviewer","plan"),("worker","unknown-stage")):
                with self.assertRaisesRegex(Refused,"invalid Herdr guidance role"):
                    herdr_guidance(Path(temp)/"refused",role,stage)
            self.assertFalse((Path(temp)/"refused").exists())
            from unittest.mock import patch
            import subprocess
            for name,reply in (("failed",subprocess.CompletedProcess([],1,b"# x",b"")),
                               ("not markdown",subprocess.CompletedProcess([],0,b"plain",b"")),
                               ("oversized",subprocess.CompletedProcess([],0,b"# "+b"x"*262144,b""))):
                with self.subTest(name),patch("kit.runtime.skills.subprocess.run",return_value=reply), \
                        self.assertRaisesRegex(Refused,"unable to read the installed hc capabilities"):
                    herdr_guidance(Path(temp)/("guidance-"+name),"worker","plan")

    def test_selected_guides_only_and_project_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);release=root/"kit";project=root/"repo"
            (project/".process").mkdir(parents=True);(project/".process/project.json").write_text("{}")
            for p in ["guide/herdr.md","guide/worker.md","skills/pr-metadata/SKILL.md","skills/other/SKILL.md"]:
                dest=release/p;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_text("guide")
            def get(names):return assigned_context(release,project,"worker",names,"AC1")
            actual=get(["pr-metadata","pr-metadata"])
            self.assertEqual(len(actual["instructions"]),3)
            self.assertEqual(actual["projectConfig"],str((project/".process/project.json").resolve()))
            with self.assertRaises(Refused):get(["../outside"])
            g=release/"skills/pr-metadata/SKILL.md";g.unlink();g.symlink_to(project/".process/project.json")
            with self.assertRaises(Refused):get(["pr-metadata"])

    def test_assignment_inputs_are_refused_before_any_guide_is_read(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);release=root/"kit";project=root/"repo"
            (project/".process").mkdir(parents=True);(project/".process/project.json").write_text("{}")
            for p in ["guide/herdr.md","guide/worker.md","skills/pr-metadata/SKILL.md"]:
                dest=release/p;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_text("guide")
            valid=dict(role="worker",skills=["pr-metadata"],criterion="AC1")
            for name,change in (("blank criterion",dict(criterion="  ")),("non-text criterion",dict(criterion=None)),
                                ("unknown role",dict(role="reviewer")),("too many skills",dict(skills=["pr-metadata"]*9)),
                                ("uppercase skill",dict(skills=["PR"])),("skills not a list",dict(skills="pr-metadata")),
                                ("missing guide",dict(skills=["absent"]))):
                args=dict(valid,**change)
                with self.subTest(name),self.assertRaises((Refused,FileNotFoundError)):
                    assigned_context(release,project,args["role"],args["skills"],args["criterion"])
            context=assigned_context(release,project,"worker",valid["skills"],valid["criterion"])
            self.assertEqual(context["writtenRequirement"],"AC1")
