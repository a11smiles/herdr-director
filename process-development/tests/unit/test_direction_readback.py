from pathlib import Path
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.directions import direction_text
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes


class DirectionReadbackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        witness = Path(temp.name) / "head"
        self.cfg = dict(witness=str(witness), project="org/project")
        self.payload = dict(project=self.cfg["project"], instruction="Hold QA on this issue",
                            scope=dict(issue=413, action="qa"), supersedes=None, effect="hold")
        digest = save_bytes(witness.with_suffix(".directions"), canonical(self.payload))
        self.row = dict(id=digest, order=3, scope=self.payload["scope"], supersedes=None, effect="hold")

    def test_recovered_direction_preserves_the_exact_owner_instruction_and_its_order(self):
        self.assertEqual(direction_text(self.cfg, self.row), dict(self.payload, id=self.row["id"], order=3))

    def test_a_direction_for_one_project_cannot_be_reused_by_another_director(self):
        with self.assertRaisesRegex(Refused, "does not match"):
            direction_text(dict(self.cfg, project="another/project"), self.row)

    def test_a_stage_specific_hold_cannot_be_widened_or_reinterpreted_on_readback(self):
        for change in ({"scope": "project"}, {"effect": "release"}):
            with self.subTest(change=change), self.assertRaisesRegex(Refused, "does not match"):
                direction_text(self.cfg, dict(self.row, **change))
