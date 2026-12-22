from pathlib import Path
import json
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    META = runpy.run_path(str(Path(settings.__file__).resolve().parents[1] / "scripts/pr-metadata.py"))

REVIEWER = dict(id="codex-plan-reviewer-codex-gpt-6.2-astra", role="codex-plan-reviewer", harness="Codex",
                model="gpt-6.2-astra")
ANALYST = dict(id="codex-qa-analyst-codex-gpt-6.2-astra", role="codex-qa-analyst", harness="Codex", model="gpt-6.2-astra")
ASSESS = dict(risk=dict(level="R1", rationale="logic only", assessor=REVIEWER),
              confidence=dict(level="C4", assessor=ANALYST))


def computed(floor="R0", ceiling="C3", lane="Standard"):
    return dict(floor=floor, lane=lane, domains=["tests"], agents={}, attribution=dict(contributionBand="100%"),
                confidence=dict(ceiling=ceiling, basis=["suite passed"], limitations=[], phrases=[],
                                securityReview="not-performed"))


def settled(block=None, assess=None, **evidence):
    meta = json.loads(json.dumps(META["PLACEHOLDER"])) if block is None else block
    META["settle_levels"](meta, computed(**evidence), assess)
    return meta


def described(body, assess=None, **evidence):
    pr = dict(number=7, body=body, headRefOid="a" * 40)
    with patch.dict(META["pr_description"].__globals__, evaluate=lambda *a, lane=None: computed(**evidence)):
        return META["pr_description"]("o/n", pr, "main", {}, {}, True, assess)


def assessment_file(value):
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "assess.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        return META["read_assessment"](str(path))


class AssessedBlockTests(unittest.TestCase):
    def test_the_risk_level_comes_from_the_matrix_and_is_never_unknown_or_below_the_floor(self):
        self.assertEqual(settled(floor="R1")["assessments"]["risk"]["level"], "R1")
        low = json.loads(json.dumps(META["PLACEHOLDER"]))
        low["assessments"]["risk"]["level"] = "R0"
        self.assertEqual(settled(low, floor="R2")["assessments"]["risk"]["level"], "R2")
        high = json.loads(json.dumps(META["PLACEHOLDER"]))
        high["assessments"]["risk"]["level"] = "R3"
        high["assessments"]["confidence"]["level"] = "C4"
        kept = settled(high, floor="R1", ceiling="C2")["assessments"]
        self.assertEqual((kept["risk"]["level"], kept["confidence"]["level"]), ("R3", "C2"))
        self.assertEqual(settled(ceiling="unknown")["assessments"]["confidence"]["level"], "unknown")

    def test_recorded_verdicts_fill_the_assessed_fields_and_add_their_assessors_to_agents(self):
        meta = settled(assess=ASSESS, floor="R2", ceiling="C3")
        risk, confidence = meta["assessments"]["risk"], meta["assessments"]["confidence"]
        self.assertEqual((risk["level"], risk["assessor"], risk["rationale"]), ("R2", REVIEWER["id"], "logic only"))
        self.assertEqual((confidence["level"], confidence["assessor"]), ("C3", ANALYST["id"]))
        self.assertEqual([agent["id"] for agent in meta["agents"]], [REVIEWER["id"], ANALYST["id"]])
        self.assertEqual(meta["agents"][0], dict(REVIEWER, sessions=[], commits=0, wallSeconds=None, activeSeconds=None,
                                                 tokens=None, lines={"added": 0, "removed": 0}))
        again = settled(meta, assess=ASSESS, floor="R2")
        self.assertEqual(len(again["agents"]), 2)
        with self.subTest("a stated limitation, such as a Governor ruling that settled QA, is added once"):
            ruled = dict(ASSESS, confidence=dict(ASSESS["confidence"], limitations=["QA is settled by a Governor ruling."]))
            block = settled(settled(assess=ruled), assess=ruled)
            self.assertEqual(block["assessments"]["confidence"]["limitations"], ["QA is settled by a Governor ruling."])
        self.assertNotIn("unknown", [again["assessments"]["risk"][key] for key in ("level", "assessor", "rationale")])

    def test_an_assessor_reuses_an_agent_entry_only_on_a_unique_match_of_id_role_harness_and_model(self):
        entry = dict(ANALYST, sessions=[], commits=0, wallSeconds=None, activeSeconds=None, tokens=None,
                     lines={"added": 0, "removed": 0})
        for key, other in (("role", "developer"), ("harness", "Claude Code"), ("model", "other-model")):
            with self.subTest(differs=key):
                block = json.loads(json.dumps(META["PLACEHOLDER"]))
                block["agents"] = [dict(entry, **{key: other})]
                with self.assertRaises(META["BadInput"]) as refused:
                    settled(block, assess=ASSESS)
                self.assertIn(ANALYST["id"], str(refused.exception))
                # nothing is written: the refusal comes before the description is rendered
                with self.assertRaises(META["BadInput"]):
                    described("Closes #7\n\n<!-- pr-metadata:\n%s\n-->\n" % json.dumps(block), ASSESS)
        with self.subTest("a duplicated identity, even an identical one"):
            block = json.loads(json.dumps(META["PLACEHOLDER"]))
            block["agents"] = [dict(entry), dict(entry)]
            with self.assertRaises(META["BadInput"]):
                settled(block, assess=ASSESS)
        with self.subTest("one exact match is reused and not added again"):
            block = json.loads(json.dumps(META["PLACEHOLDER"]))
            block["agents"] = [dict(entry)]
            kept = settled(block, assess=ASSESS)
            self.assertEqual([a["id"] for a in kept["agents"]].count(ANALYST["id"]), 1)

    def test_the_whole_block_is_written_and_the_lane_raised_to_what_the_risk_requires(self):
        raised = dict(ASSESS, risk=dict(ASSESS["risk"], level="R2"))
        meta, body = described("Closes #7\n\nLane: Standard\n", raised, lane="Standard")
        self.assertIn("\nLane: High\n", body)
        self.assertNotIn("Lane: Standard", body)
        self.assertEqual(meta["assessments"]["risk"]["level"], "R2")
        self.assertEqual(json.loads(META["PR_BLOCK"].search(body).group(1)), meta)
        _, added = described("Closes #7\n", ASSESS, lane=None)
        self.assertEqual(added.count("Lane: Standard"), 1)
        self.assertLess(added.index("Lane: Standard"), added.index("<!-- pr-metadata:"))
        _, kept = described("Lane: High\n", ASSESS, lane="High")
        self.assertEqual([line for line in kept.splitlines() if line.startswith("Lane:")], ["Lane: High"])
        # Without recorded verdicts the body's lane is left as its author wrote it.
        _, untouched = described("Lane: Trivial\n", None, floor="R2", lane="Trivial")
        self.assertIn("Lane: Trivial", untouched)

    def test_a_security_review_is_recorded_for_the_lane_the_block_ends_with(self):
        raised = dict(ASSESS, risk=dict(ASSESS["risk"], level="R2"))

        def evaluate(*args, lane=None):
            # the review is owed, and found complete, only under the High lane
            found = computed(lane=lane or "Standard")
            found["confidence"]["securityReview"] = "completed" if (lane or "Standard") != "High" else "not-performed"
            return found
        pr = dict(number=7, body="Closes #7\n\nLane: Standard\n", headRefOid="a" * 40)
        with patch.dict(META["pr_description"].__globals__, evaluate=evaluate):
            meta, body = META["pr_description"]("o/n", pr, "main", {}, {}, True, raised)
            kept, _ = META["pr_description"]("o/n", pr, "main", {}, {}, True, ASSESS)
        self.assertIn("\nLane: High\n", body)
        self.assertEqual(meta["assessments"]["risk"]["securityReview"], "not-performed")
        self.assertEqual(kept["assessments"]["risk"]["securityReview"], "completed")

    def test_the_assess_file_and_its_argument_are_read_or_refused(self):
        self.assertEqual(assessment_file(ASSESS), ASSESS)
        self.assertEqual(assessment_file(dict(risk=ASSESS["risk"])), dict(risk=ASSESS["risk"]))
        bad = ("{", [], dict(other=1), dict(risk=dict(ASSESS["risk"], level="high")),
               dict(risk=dict(ASSESS["risk"], rationale=" ")), dict(risk=dict(ASSESS["risk"], assessor="x")),
               dict(confidence=dict(level="C2", assessor=dict(ANALYST, id="unknown"))),
               dict(confidence=dict(level="C2", assessor=ANALYST, rationale="x")),
               dict(confidence=dict(level="C2", assessor=ANALYST, limitations=[" "])),
               dict(risk=dict(ASSESS["risk"], limitations=["x"])))
        stated = dict(confidence=dict(level="C2", assessor=ANALYST, limitations=["settled by a ruling"]))
        self.assertEqual(assessment_file(stated), stated)
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(META["BadInput"]):
                    assessment_file(value)
        arguments = META["arguments"]
        self.assertEqual(arguments(["3", "--notes-only", "--assess", "a.json", "--write"])["assess"], "a.json")
        for argv in (["3", "--assess"], ["--train", "3", "--assess", "a"], ["3", "--assess", "a", "--validate"],
                     ["3", "--assess", "a", "--evidence"], ["3", "--notes-only", "--check", "--assess", "a"],
                     ["3", "--assess", "a", "--assess", "b"]):
            with self.subTest(argv=argv):
                with self.assertRaises(META["BadInput"]):
                    arguments(argv)


if __name__ == "__main__":
    unittest.main()
