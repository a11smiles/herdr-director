"""The Governor case of a held delivery gate carries what failed, and a Governor's Question carries its own options."""
import json
import unittest
from pathlib import Path

from kit.runtime import held_gate, product_questions, stop_rulings
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_stop_rulings import harness, stopped_task


class HeldGateCaseTests(unittest.TestCase):
    def test_the_case_of_a_held_gate_names_the_failed_gates_claims_and_the_checks_end(self):
        cfg, store = harness(self, stopped_task())
        storage = Path(cfg["witness"]).with_suffix(".pr-evidence")
        measured = dict(provenance=dict(exit=2, counts=dict(FAILED=1, UNVERIFIABLE=0, VERIFIED=56), claims=[
            dict(id="C1", verdict="VERIFIED", sentence="Closes #7", text="#7", reason=None),
            dict(id="C47", verdict="FAILED", sentence="Both trees are\ne5dc156ae7d3.", text="e5dc156ae7d3", reason="no such commit")]))
        packet = dict(gate="delivery-gates", failed=["provenance"], evidence=save_bytes(storage, canonical(measured)), problems=None,
                      owners=dict(provenance="qa: the report's failed claims return to the analyst"))
        task = store.state["tasks"]["7"]
        self.assertIsNone(held_gate.facts(cfg, task), "no held gate")
        task["gateDecision"] = dict(gate="provenance", head="h1", digest=save_bytes(storage, canonical(packet)),
                                    held="The delivery provenance gate failed", reason="delivery gates stayed failed: provenance")
        found = held_gate.facts(cfg, task)
        self.assertEqual(found["failed"], ["provenance"])
        self.assertEqual(found["failedClaims"], [dict(id="C47", verdict="FAILED", sentence="Both trees are e5dc156ae7d3.",
                                                      text="e5dc156ae7d3", reason="no such commit")])
        self.assertEqual(found["checkLastLine"], "provenance check exit 2: 1 FAILED, 0 UNVERIFIABLE, 56 VERIFIED")
        made = stop_rulings.case(cfg, store.state, 7, task, task["ownerDecision"])
        facts = json.loads(made["evidence"])
        self.assertEqual(facts["heldGate"], found)
        self.assertIn("criterion may be null", facts["question"])
        finding = dict(gate="threads", head="h1", checks=[], threads=[dict(path="a.ts", line=3, author="reviewer", body="Fix\nthis.", thread="T1")])
        task["gateFindings"] = [save_bytes(storage, canonical(finding))]
        self.assertEqual(held_gate.facts(cfg, task)["lastFinding"],
                         dict(checks=[], threads=[dict(path="a.ts", line=3, author="reviewer", comment="Fix this.")]))
        task["gateFindings"] = [save_bytes(storage, canonical(dict(finding, head="h0")))]
        self.assertNotIn("lastFinding", held_gate.facts(cfg, task), "a finding of another head")
        task["gateDecision"]["digest"] = "0" * 64
        self.assertEqual(held_gate.facts(cfg, task)["unread"], "the gate's recorded evidence could not be read")
        task["gateDecision"].pop("held")
        self.assertNotIn("heldGate", json.loads(stop_rulings.case(cfg, store.state, 7, task, task["ownerDecision"])["evidence"]))

    def test_a_governors_question_is_filed_with_the_options_it_wrote_and_never_with_fixed_ones(self):
        asked = "What must happen to the first athlete's unsent sets? Options: keep them per account | discard them at sign-out | something else"
        self.assertEqual(product_questions.ruled_question(asked),
                         ("What must happen to the first athlete's unsent sets?",
                          "1. keep them per account\n2. discard them at sign-out\n3. something else\n\nRecommended default: none."))
        plain = "Must unsent sets be kept? The options are (a) keep or (b) discard."
        self.assertEqual(product_questions.ruled_question(plain), (plain, product_questions.AS_ASKED + "\n\nRecommended default: none."))
        self.assertEqual(product_questions.ruled_question(plain + " Options: only one")[0], plain + " Options: only one")
        cfg, store = harness(self, stopped_task())
        for statement, options in ((asked, "1. keep them per account\n2. discard"), (plain, product_questions.AS_ASKED)):
            identity = stop_rulings.question_row(cfg, store.state, 7, 3, dict(statement=statement, case="stop/task/c1/0"), "it stopped")
            report = product_questions.report_for(cfg, store.state["productQuestions"][identity])
            self.assertIn("### Options\n" + options, report["body"])
            self.assertNotIn("separate backlog work", report["body"])
            self.assertNotIn("Options:", report["title"])
        # A Question an earlier release queued with its fixed options is filed without them.
        for fixed in product_questions.FIXED_OPTIONS:
            old = f"### Question\n{plain}\n\n### Why it matters\nWork stopped.\n\n### Options\n{fixed}"
            done = product_questions.complete_body(old, 3, 7)
            self.assertIn("### Options\n\n" + product_questions.AS_ASKED, done)
            self.assertNotIn("backlog work", done)
            self.assertIn("### What it blocks\n\n#7", done)


if __name__ == "__main__":
    unittest.main()
