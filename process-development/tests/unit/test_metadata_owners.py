"""Every reason the validator can refuse a metadata block for has an owner.

The refusal wordings are read from the validator's source (scripts/pr-metadata.py): each message of the functions
that refuse a Task pull request's block is matched against the owner table. A refusal the validator gains therefore
fails this test until metadata_owners.KINDS names its owner."""
import ast
import json
from pathlib import Path
import re
import runpy
import sys
import unittest
import unittest.mock

import kit
from kit.runtime import metadata_owners

SCRIPT = Path(list(kit.__path__)[0]) / "scripts" / "pr-metadata.py"
# The functions that word a refusal of a Task pull request's block, and the constants two of them return.
REFUSING = {"block_failures", "compliance_failures", "lane_failures", "blocks", "check_description", "validate"}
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


# -- the writer repairs every refusal the table gives to the process --

with unittest.mock.patch.object(sys, "path", sys.path.copy()), unittest.mock.patch.dict(sys.modules):
    META = runpy.run_path(str(SCRIPT))
REVIEWER = dict(id="codex-plan-reviewer-codex-m", role="codex-plan-reviewer", harness="Codex", model="m")
ANALYST = dict(id="codex-qa-analyst-codex-m", role="codex-qa-analyst", harness="Codex", model="m")
SETTINGS = dict(enforceAttribution=True, security=dict(recordAtLevel="R3", blockAtLevel="R3"))
AGENT = dict(id="dev-a", role="developer", harness="Claude Code", model="x", sessions=["s"], commits=1, lines=dict(added=3, removed=0))
def assess(risk="R1"):
    return dict(risk=dict(level=risk, rationale="logic only", assessor=REVIEWER), confidence=dict(level="C3", assessor=ANALYST))
def computed(body, floor="R1"):
    lanes = [m.group(1) for m in META["LANE"].finditer(body)]
    return dict(number=7, floor=floor, lane=lanes[0] if lanes else None, bodyLanes=lanes, domains=["tests"], agents={"dev-a": dict(AGENT, wallSeconds=None, activeSeconds=None, tokens=None)}, ceilings={"dev-a": 100},
                attribution=dict(contributionBand="100%", contributionScope=META["SCOPE"], basis="notes", limitations="none", retained={}),
                confidence=dict(ceiling="C3", basis=["suite passed"], limitations=[], phrases=[], securityReview="not-performed"))
def refusals(body, floor="R1"):
    try:
        _, value = META["blocks"](body, META["PR_BLOCK"], "pr-metadata")
    except META["BadInput"] as error:
        return [str(error)]
    if value is None:
        return ["the description has no pr-metadata block"]
    found = computed(body, floor)
    stale = META["differences"](value, found["agents"], found["attribution"], found["ceilings"])
    return META["block_failures"](value, found, SETTINGS)[0] + (["#7's pr-metadata block is stale at x: "+", ".join(stale)] if stale else [])
def rewritten(body, floor="R1", risk="R1"):
    pr = dict(number=7, body=body, headRefOid="a"*40)
    with unittest.mock.patch.dict(META["pr_description"].__globals__, evaluate=lambda *a, lane=None: computed(body, floor)):
        return META["pr_description"]("o/n", pr, "main", {}, SETTINGS, True, assess(risk))[1]
def body_of(block, lane="Lane: Standard\n\n"):
    return "Text.\n\n"+lane+META["render"]("pr-metadata:", block)+"\n"
GOOD = rewritten("Text.\n\nLane: Standard\n")
def block():
    return json.loads(json.dumps(META["blocks"](GOOD, META["PR_BLOCK"], "pr-metadata")[1]))
def change(path, value=None, drop=False):
    b = block(); at = b
    *head, last = path.split(".")
    for key in head: at = at[key]
    if drop: del at[last]
    else: at[last] = value
    return body_of(b)


def with_entry(**fields):
    """GOOD's block with one more agent entry that the notes credit nothing to."""
    b = block()
    entry = dict(id="ghost", role="developer", harness="codex", model="m1", sessions=[], commits=0, wallSeconds=None,
                 activeSeconds=None, tokens=None, lines={"added": 0, "removed": 0})
    b["agents"].append(dict(entry, **fields))
    return body_of(b)


def over_span():
    """GOOD's block whose developer entry records more time than its notes allow."""
    b = block()
    next(row for row in b["agents"] if row["id"] == "dev-a")["wallSeconds"] = 5000
    return body_of(b)


def defects():
    """One description per refusal the process owns: {kind: [(what, body, how it is measured)]}."""
    lower = dict(floor="R1", risk="R1")
    found = {
        "no-block": [("no block", "Text.\n\nLane: Standard\n", {})],
        "stale-block": [("an agent the notes give is missing", change("agents", []), {})],
        "missing-key": [(name, change(name, drop=True), {}) for name in META["required_keys"]("", META["PLACEHOLDER"])
                        if name != "schemaVersion"],
        "value-not-allowed": [(name, change(name, "nonsense"), {}) for name in (
            "attribution.contributionBand", "assessments.confidence.level", "assessments.risk.level",
            "assessments.risk.securityReview")],
        "unearned": [("the old writer kept the time of a zeroed entry", with_entry(wallSeconds=50, sessions=["s"]), {})],
        "time-beyond-notes": [("wall time over the notes' span", over_span(), {})],
        "notes-do-not-credit": [("an entry still counting commits the notes lack", with_entry(commits=3), {})],
        "domain-unknown": [("bogus", change("assessments.risk.domains", ["tests", "bogus"]), {})],
        "domain-missing": [("none", change("assessments.risk.domains", []), {})],
        "domain-extra": [("secrets", change("assessments.risk.domains", ["tests", "secrets"]), {})],
        "risk-below-floor": [("R0 under R1", change("assessments.risk.level", "R0"), {})],
        "confidence-above-ceiling": [("C4 over C3", change("assessments.confidence.level", "C4"), {})],
        "band-differs": [("50-74%", change("attribution.contributionBand", "50-74%"), {})],
        "assessor-unnamed": [("nobody", change("assessments.risk.assessor", "nobody"), {})],
        "confidence-unknown": [("nobody assessed it", change("assessments.confidence.level", "unknown"), {})],
        "band-unknown": [("a block written before its notes", change("attribution.contributionBand", "unknown"), {})],
        "lane-unknown": [("no Lane line", body_of(block(), lane=""), {})],
        "lane-below-risk": [("Trivial under R1", body_of(block(), lane="Lane: Trivial\n\n"), lower)],
    }
    return found


class WriterRepairs(unittest.TestCase):
    def test_the_writer_output_validates_for_every_refusal_the_process_owns(self):
        self.assertEqual(refusals(GOOD), [])
        cases = defects()
        owned = {name for name, _, owner in metadata_owners.KINDS if owner == metadata_owners.PROCESS}
        self.assertEqual(owned - set(cases), set())        # a kind given to the process needs its proof here
        self.assertEqual(set(cases) - owned, set())
        for name, rows in sorted(cases.items()):
            for what, body, how in rows:
                with self.subTest(kind=name, defect=what):
                    floor = how.get("floor", "R1")
                    before = refusals(body, floor)
                    self.assertIn(name, [(metadata_owners.kind(line) or ("unowned",))[0] for line in before])
                    self.assertEqual(metadata_owners.owner(before), metadata_owners.PROCESS)
                    self.assertEqual(refusals(rewritten(body, **how), floor), [])

    def test_what_the_writer_leaves_as_it_is_belongs_to_the_author(self):
        # The writer keeps a stated schema version, cannot parse a broken block, and keeps every Lane line but one.
        wrong = change("schemaVersion", 2)
        self.assertEqual(refusals(rewritten(wrong)), ["schemaVersion is 2, not 1"])
        absent = change("schemaVersion", drop=True)
        self.assertEqual(refusals(rewritten(absent)), ["schemaVersion is null, not 1", "the key schemaVersion is missing"])
        twice = body_of(block(), lane="Lane: Standard\n\nLane: High\n\n")
        self.assertEqual([metadata_owners.kind(line)[0] for line in refusals(rewritten(twice))], ["several-lanes"])
        broken = "Text.\n\nLane: Standard\n\n<!-- pr-metadata:\n{not json\n-->\n"
        with self.assertRaises(META["BadInput"]):
            rewritten(broken)
        for body in (wrong, absent, twice, broken):
            self.assertEqual(metadata_owners.owner(refusals(body)), metadata_owners.DROP)
