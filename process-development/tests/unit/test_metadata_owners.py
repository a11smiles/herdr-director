"""Every reason the validator can refuse a metadata block for has an owner.

The refusal wordings are read from the validator's source (scripts/pr-metadata.py): each message of the functions
that refuse a Task pull request's block is matched against the owner table. A refusal the validator gains therefore
fails this test until metadata_owners.KINDS names its owner."""
import ast
from pathlib import Path
import re
import unittest
import unittest.mock

import kit
from kit.runtime import metadata_owners

SCRIPT = Path(list(kit.__path__)[0]) / "scripts" / "pr-metadata.py"
# The functions that word a refusal of a Task pull request's block, and the constants two of them return.
REFUSING = {"block_failures", "lane_failures", "blocks", "check_description", "validate"}
CONSTANTS = {"UNKNOWN_LANE", "LOWER_LANE"}
# Wordings in those functions that are no refusal: a warning, and the two report headings.
OTHER = ("warning: ", "pr-metadata: #%d's pr-metadata block is ")


def wordings():
    tree = ast.parse(SCRIPT.read_text())
    found = set()
    for node in tree.body:
        named = isinstance(node, ast.Assign) and {t.id for t in node.targets if isinstance(t, ast.Name)} & CONSTANTS
        if not named and not (isinstance(node, ast.FunctionDef) and node.name in REFUSING):
            continue
        doc = ast.get_docstring(node) if isinstance(node, ast.FunctionDef) else None
        for inner in ast.walk(node):
            if (isinstance(inner, ast.Constant) and isinstance(inner.value, str) and " " in inner.value.strip()
                    and len(inner.value) > 12 and inner.value.strip() != (doc or "").strip()
                    and not inner.value.startswith(OTHER)):
                found.add(inner.value)
    return found


def filled(template):
    return re.sub(r"%[sd]", lambda match: "7" if match[0] == "%d" else "x", template)


class RefusalKinds(unittest.TestCase):
    def test_every_refusal_the_validator_words_has_an_owner(self):
        found = wordings()
        self.assertGreaterEqual(len(found), 18)
        self.assertEqual({text for text in found if metadata_owners.kind(filled(text)) is None}, set())
        # every row is a wording the validator has, and names one of the three owners
        lines = [filled(text) for text in found]
        self.assertEqual([name for name, pattern, _ in metadata_owners.KINDS if not any(re.search(pattern, line) for line in lines)], [])
        self.assertEqual({owner for _, _, owner in metadata_owners.KINDS}, {"process", "role", "drop"})
        self.assertEqual(set(metadata_owners.ROLES) - {name for name, _, owner in metadata_owners.KINDS if owner == "role"}, set())

    def test_a_member_has_one_owner_and_a_wording_nobody_owns_drops_it(self):
        owed = "assessments.risk.level R3 needs a completed security review; securityReview is not-performed"
        self.assertEqual(metadata_owners.kind(owed), ("security-review-owed", "role"))
        self.assertEqual(metadata_owners.owner(["the key agents is missing"]), "process")
        self.assertEqual(metadata_owners.owner(["the key agents is missing", owed]), "role")
        self.assertEqual(metadata_owners.owner([owed, "the pr-metadata block isn't JSON"]), "drop")
        self.assertEqual(metadata_owners.owner(["a refusal nobody has seen"]), "drop")
        measured = dict(valid=False, current=True, validationReport="invalid:\n- "+owed+"\nwarning: x")
        self.assertEqual(metadata_owners.reasons(measured), [owed])
        stale = dict(valid=True, current=False, attributionReport="pr-metadata: #7's pr-metadata block is stale at x: missing agent a")
        self.assertEqual(metadata_owners.owner(metadata_owners.reasons(stale)), "process")
