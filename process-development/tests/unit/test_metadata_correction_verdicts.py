import json
import tempfile
import unittest
from copy import deepcopy

from kit.runtime.dispatch import Refused
from kit.runtime.metadata_correction import architect_identity, merge_correction, split_block, verify_correction
from kit.runtime.plans import save_bytes


def render(value):
    return "Summary\n<!-- pr-metadata:\n" + json.dumps(value) + "\n-->\nTail"


class CorrectionFixture(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = scratch.name
        self.architect = dict(id="architect", role="application-architect", model="m", harness="Codex")
        self.block = dict(agents=[], assessments=dict(confidence=dict(level="C2", assessor="human:@qa"),
                                                       risk=dict(level="R0", assessor="unknown", rationale="x")))
        self.validator = "- assessments.risk.level R0 is below the floor\n- the key assessments.risk.assessor is missing"

    def verify(self, corrected, *, original=None, validator=None, proposed=None, **action_changes):
        details = dict(issue=7, head="a" * 40, body=render(original or self.block),
                       validator=self.validator if validator is None else validator)
        action = dict(issue=7, inputHead=details["head"], metadataEvidence=save_bytes(self.store, json.dumps(details).encode()),
                      metadataArchitect=self.architect)
        action.update(action_changes)
        base = dict(issue=7, head=details["head"], qa="approval", branch="task", title="[api] change", body="old")
        return verify_correction(self.store, action, base, dict(base, body=render(corrected), **(proposed or {})))


class MetadataIdentityTests(CorrectionFixture):
    def test_new_architect_identity_must_own_a_corrected_assessment_and_not_collide(self):
        corrected = deepcopy(self.block)
        corrected["agents"] = [self.architect]
        corrected["assessments"]["risk"].update(level="R1", assessor="architect")
        self.verify(corrected)
        silent = deepcopy(corrected)
        silent["assessments"]["risk"]["assessor"] = "unknown"
        with self.assertRaisesRegex(Refused, "must own a corrected assessment"):
            self.verify(silent)
        taken = deepcopy(self.block)
        taken["agents"] = [dict(self.architect, model="other")]
        corrected["agents"] = taken["agents"] + [self.architect]
        with self.assertRaisesRegex(Refused, "conflicts with an existing participant"):
            self.verify(corrected, original=taken)

    def test_architect_identity_is_derived_from_the_target_for_each_harness(self):
        for harness, display in (("claude", "Claude Code"), ("copilot", "GitHub Copilot CLI"), ("codex", "Codex")):
            with self.subTest(harness):
                row = architect_identity(dict(role="Application-Architect", harness=harness, model="GPT 5.5"))
                self.assertEqual((row["harness"], row["model"]), (display, "GPT 5.5"))
                self.assertRegex(row["id"], r"^application-architect-[a-z-]+-gpt-5\.5$")
        self.assertEqual(architect_identity(dict(role="r", harness="codex"))["model"], "unknown")


class MetadataRefusalTests(CorrectionFixture):
    def test_each_unauthorized_or_unmeasured_edit_is_refused(self):
        owned = deepcopy(self.block)
        owned["agents"] = [self.architect]
        owned["assessments"]["risk"]["assessor"] = "architect"
        def change(**risk):
            value = deepcopy(owned)
            value["assessments"]["risk"].update(risk)
            return value
        cases = (
            ("evidence identifies a different", dict(corrected=change(level="R1"), original=owned, inputHead="b" * 40)),
            ("changed the approved handoff", dict(corrected=change(level="R1"), original=owned, proposed=dict(title="x"))),
            ("only the hosted metadata block", dict(corrected=owned, original=owned)),
            ("must be an object", dict(corrected=[], original=owned)),
            ("another assessor's judgment", dict(corrected=change(level="R1", assessor="human:@qa"), original=owned)),
            ("measured validator finding", dict(corrected=change(level="R2"), original=owned, validator="- unrelated")),
            ("outside the architect assessment", dict(corrected=dict(change(level="R1"), extra=1), original=owned)),
        )
        for message, args in cases:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.verify(args.pop("corrected"), **args)

    def test_merge_and_split_require_one_block_and_a_writer_that_did_not_move_it(self):
        base = render(dict(a=1))
        for body in ("no block", base + base):
            with self.subTest(body=body), self.assertRaisesRegex(Refused, "single identifiable"):
                split_block(body)
        before, raw, after = split_block(base)
        self.assertEqual((before, raw.strip(), after), ("Summary\n", json.dumps(dict(a=1)), "\nTail"))
        with self.assertRaisesRegex(Refused, "another writer"):
            merge_correction(render(dict(a=2)), base, render(dict(a=3)))


if __name__ == "__main__":
    unittest.main()
