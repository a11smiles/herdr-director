"""Cold Director sessions recover rules from the project's published revision."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.instruction_sources import registered_rules
from kit.runtime.settings import project_settings


class RegisteredInstructionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.published = {"director": {"settings": {"sessionCap": 4}}}
        (self.root / ".process").mkdir()
        (self.root / ".process/project.json").write_text(json.dumps(self.published))
        (self.root / "AGENTS.md").write_text("Published project instructions")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "-c", "commit.gpgSign=false", "commit", "-qm", "Published project rules")
        self.head = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.head)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()

    def registered(self, project):
        return registered_rules({"branch": "main", "root": self.root, "project": project_settings(project)})

    def test_context_recovery_uses_the_published_instructions_and_project_issue_cap(self):
        blob = self.git("rev-parse", "HEAD:AGENTS.md")
        (self.root / "AGENTS.md").write_text("Unpublished edit")
        (self.root / ".coaching").mkdir()
        (self.root / ".coaching/draft.md").write_text("Private draft")
        rules = self.registered(self.published)
        self.assertEqual(rules["documentation"], {"revision": self.head, "blobs": {"AGENTS.md": blob}})
        cap = rules["rules"]["sessionCap"]
        self.assertEqual(cap["value"], 4)
        self.assertEqual(cap["source"]["revision"], self.head)
        self.assertEqual(cap["source"]["field"], "director.settings.sessionCap")

    def test_unpublished_cap_override_cannot_claim_provenance_from_main(self):
        override = {"director": {"settings": {"sessionCap": 2}}}
        rules = self.registered(override)
        self.assertEqual(rules["rules"]["sessionCap"]["value"], 2)
        self.assertNotIn("revision", rules["rules"]["sessionCap"]["source"])
        self.assertEqual(rules["documentation"]["revision"], self.head)
