"""Cold agents receive verifiable rule grants, role files and protected-path patterns."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.instruction_sources import (grant_rules, protected_files, protected_path,
                                             registered_rules, write_grant)
from kit.runtime.settings import project_settings


class GrantRulesTests(unittest.TestCase):
    def test_launch_session_cap_and_plan_reviewer_rules_derive_from_the_registered_stage(self):
        cfg = {"project": "demo", "targets": {"plan": {"harness": "codex", "model": "m1", "role": "plan-reviewer", "extra": 1},
                                               "dev": {"harness": "claude", "role": "dev"}},
               "director": {"harness": "claude"},
               "instructionSources": {"config": {"path": "c"}, "documentation": {"revision": "r", "blobs": {}},
                                      "rules": {"sessionCap": {"value": 9}}}}
        dev = grant_rules(cfg, "dev")
        self.assertEqual(dev["rules"]["launch"]["value"][:2], ["claude", "--dangerously-skip-permissions"])
        self.assertEqual(dev["rules"]["sessionCap"]["value"], 9)
        self.assertEqual(dev["rules"]["planReviewer"]["value"], {"harness": "codex", "model": "m1", "role": "plan-reviewer"})
        self.assertEqual(dev["rules"]["planReviewer"]["source"]["configuration"], {"path": "c"})
        self.assertEqual(dev["documentation"]["revision"], "r")
        director = grant_rules({"project": "demo", "director": {"harness": "claude", "role": "director"}}, "director")
        self.assertEqual(director["rules"]["sessionCap"], {"value": 3, "source": {"path": "runtime/registration.py", "field": "sessionCap"}})
        self.assertNotIn("planReviewer", director["rules"])
        self.assertEqual(director["rules"]["launch"]["value"][-1:], ["--"])
        bare = grant_rules({"project": "demo", "sessionCap": 5}, "qa")
        self.assertEqual(bare["rules"], {"sessionCap": {"value": 5, "source": {"path": "runtime/registration.py", "field": "sessionCap"}}})


class WriteGrantTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "repo"
        self.out = Path(folder.name) / "out"
        self.root.mkdir()
        self.out.mkdir()
        self.git("init", "-q")
        (self.root / "role.md").write_text("claude role")
        (self.root / "coach.md").write_text("coach note")
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@e.x", "-c", "commit.gpgSign=false", "commit", "-qm", "x")
        self.blob = {n: self.git("rev-parse", "HEAD:" + n) for n in ("role.md", "coach.md")}

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()

    def cfg(self, blobs, role="codex-reviewer", harness="codex", coaching=None):
        rules = {"coaching": {"value": coaching}} if coaching else {}
        return {"project": "p", "worktree": str(self.root), "targets": {"rev": {"harness": harness, "role": role}},
                "instructionSources": {"documentation": {"revision": "rev1", "blobs": blobs}, "rules": rules}}

    def test_role_and_coaching_files_are_written_read_only_with_their_published_identity(self):
        blobs = {".claude/agents/dev.md": self.blob["role.md"], "coaching/dev.md": self.blob["coach.md"]}
        write_grant(self.cfg(blobs, "dev", "claude", {"folder": "coaching", "changelog": "coaching/log.md"}), self.out, "rev")
        packet = json.loads((self.out / "instructions.json").read_text())
        self.assertEqual(packet["projectRole"], {"source": ".claude/agents/dev.md", "revision": "rev1",
                                                 "blob": self.blob["role.md"], "file": "project-role.md"})
        self.assertEqual(packet["projectCoaching"]["file"], "project-coaching.md")
        self.assertEqual((self.out / "project-role.md").read_text(), "claude role")
        self.assertEqual((self.out / "project-coaching.md").read_text(), "coach note")
        self.assertEqual((self.out / "instructions.json").stat().st_mode & 0o777, 0o444)
        # A coaching note that is the changelog, a missing blob and an unsafe role are skipped.
        other = Path(tempfile.mkdtemp(dir=self.out))
        write_grant(self.cfg({".claude/agents/dev.md": self.blob["role.md"]}, "dev", "claude",
                             {"folder": "coaching", "changelog": "coaching/dev.md"}), other, "rev")
        self.assertNotIn("projectCoaching", json.loads((other / "instructions.json").read_text()))
        unsafe = Path(tempfile.mkdtemp(dir=self.out))
        write_grant(self.cfg({}, "../x"), unsafe, "rev")
        self.assertEqual(sorted(p.name for p in unsafe.iterdir()), ["instructions.json"])

    def test_specialist_roles_fall_back_to_the_unprefixed_agent_file(self):
        blobs = {".github/agents/reviewer.agent.md": self.blob["role.md"]}
        write_grant(self.cfg(blobs), self.out, "rev")
        packet = json.loads((self.out / "instructions.json").read_text())
        self.assertEqual(packet["projectRole"]["source"], ".github/agents/reviewer.agent.md")
        plain = Path(tempfile.mkdtemp(dir=self.out))
        write_grant(self.cfg(blobs, "codex-dev"), plain, "rev")
        self.assertNotIn("projectRole", json.loads((plain / "instructions.json").read_text()))

    def test_invalid_or_unreadable_role_blobs_are_refused(self):
        path = ".github/agents/codex-reviewer.agent.md"
        with self.assertRaisesRegex(Refused, "invalid project role instruction identity"):
            write_grant(self.cfg({path: "not-a-hash"}), self.out, "rev")
        with self.assertRaisesRegex(Refused, "role instructions are unavailable"):
            write_grant(self.cfg({path: "0" * 40}), self.out, "rev")


class ProtectedPathTests(unittest.TestCase):
    def test_registered_patterns_are_validated_and_matched_against_every_parent(self):
        def cfg(value):
            return {"instructionSources": {"rules": {"protectedPaths": {"value": value}}}}
        self.assertEqual(protected_files({}), ())
        self.assertEqual(protected_files(cfg(["./a/*", "/abs/host", "b"])), ("a/*", "b"))
        for bad in ("a", ["../x"], [""], [3], ["."], ["./"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refused, "invalid registered protected"):
                protected_files(cfg(bad))
        self.assertTrue(protected_path("a/b/c.txt", ("a/*",)))
        self.assertTrue(protected_path("b", ("b",)))
        self.assertFalse(protected_path("c/d", ("a/*", "b")))


class CoachingFolderTests(unittest.TestCase):
    def test_coaching_folders_outside_the_project_are_refused_and_valid_ones_are_published(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            git = lambda *a: subprocess.check_output(["git", "-C", root, *a], text=True).strip()
            (root / "notes").mkdir()
            (root / "notes/a.md").write_text("n")
            (root / "notes/b.txt").write_text("n")
            git("init", "-q")
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text("{}")
            git("add", ".")
            git("-c", "user.name=T", "-c", "user.email=t@e.x", "-c", "commit.gpgSign=false", "commit", "-qm", "x")
            git("update-ref", "refs/remotes/origin/main", git("rev-parse", "HEAD"))

            def run(folder_value):
                project = project_settings({"coaching": {"folder": folder_value, "changelog": "notes/log.md"}})
                return registered_rules({"branch": "main", "root": root, "project": project})
            published = run("notes/")
            self.assertEqual(list(published["documentation"]["blobs"]), ["notes/a.md"])
            self.assertEqual(published["rules"]["coaching"]["value"]["folder"], "notes/")
            for bad in ("../up", "/abs", ".", "a//b"):
                with self.subTest(bad=bad), self.assertRaises(Refused):
                    run(bad)


if __name__ == "__main__":
    unittest.main()
