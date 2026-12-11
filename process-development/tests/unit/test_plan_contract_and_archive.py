import json
import os
import tempfile
import unittest
from pathlib import Path

from kit.runtime.plans import Refused, extract_scope, read_plan, review_contract, save_bytes, save_plan


def block(contract):
    return "# Plan\n```process-review-contract\n" + (contract if isinstance(contract, str) else json.dumps(contract)) + "\n```\n"


GOOD = dict(expected=["a", "b"], producer=dict(a="x", b="y"), rendered=dict(a="x", b="y"), consumer=dict(a="x", b="y"))


class ReviewContractTests(unittest.TestCase):
    def test_declared_reference_set_is_returned_sorted_and_absence_is_only_allowed_without_a_baseline(self):
        self.assertEqual(review_contract(block(dict(GOOD, expected=["b", "a"])), ["a", "b"]), ["a", "b"])
        self.assertIsNone(review_contract("# Plan\nno contract\n", None))
        with self.assertRaisesRegex(Refused, "single registered"):
            review_contract("# Plan\nno contract\n", ["a"])
        with self.assertRaisesRegex(Refused, "single registered"):
            review_contract(block(GOOD) + block(GOOD), None)

    def test_malformed_contract_blocks_are_refused_with_the_specific_reason(self):
        cases = {
            "invalid review contract JSON": block("{not json"),
            "invalid review contract JSON ": "# P\n```process-review-contract\n{}\n",
            # Refused is a ValueError, so the duplicate-key refusal surfaces under the JSON-block message.
            "invalid review contract JSON  ": block('{"expected":["a"],"expected":["a"]}'),
            "three representations": block(dict(GOOD, extra=1)),
            "three representations ": block([1]),
            "distinct entries": block(dict(GOOD, expected=["a", "a"])),
            "distinct entries ": block(dict(GOOD, expected=[])),
            "distinct entries  ": block(dict(GOOD, expected=["a", " "])),
        }
        for label, text in cases.items():
            with self.subTest(label), self.assertRaisesRegex(Refused, label.strip()):
                review_contract(text, None)

    def test_each_representation_must_cover_and_agree_with_the_signed_baseline(self):
        with self.assertRaisesRegex(Refused, "signed baseline"):
            review_contract(block(GOOD), ["a", "c"])
        with self.assertRaisesRegex(Refused, "producer must cover"):
            review_contract(block(dict(GOOD, producer=dict(a="x"))), ["a", "b"])
        with self.assertRaisesRegex(Refused, "rendered must cover"):
            review_contract(block(dict(GOOD, rendered=dict(a="x", b=" "))), None)
        with self.assertRaisesRegex(Refused, "consumer disagrees with the producer"):
            review_contract(block(dict(GOOD, consumer=dict(a="x", b="z"))), None)


class ScopeAndArchiveTests(unittest.TestCase):
    plan = "## Criterion 1\n> First result\nRun the test.\n## Scope\n- `web/component.ts`\n"

    def test_plan_shape_violations_are_each_refused(self):
        cases = {
            "duplicate plan section": self.plan + "## Scope\n- `x`\n",
            "missing or ambiguous Criterion 1": self.plan.replace("Criterion 1", "Criterion 2"),
            "malformed plan scope": self.plan.replace("- `web/component.ts`", "web/component.ts"),
            "repository-relative": self.plan.replace("web/component.ts", "/abs/file"),
            "repository-relative ": self.plan.replace("web/component.ts", "a/.GIT/config"),
            "repository-relative  ": self.plan.replace("web/component.ts", "a/./b"),
            "missing plan scope": self.plan.replace("- `web/component.ts`\n", "\n"),
        }
        for label, text in cases.items():
            with self.subTest(label), self.assertRaisesRegex(Refused, label.strip()):
                extract_scope(text, ["First result"])
        self.assertEqual(extract_scope(self.plan.replace("\n## Scope", "\n> noise\n## Scope").replace(
            "- `web/component.ts`", "- `b.ts`\n\n- `a.ts`"), ["First result"]), ["a.ts", "b.ts"])
        with self.assertRaisesRegex(Refused, "invalid plan length"):
            save_plan(tempfile.gettempdir(), "", ["First result"])

    def test_archive_requires_an_owner_private_real_directory_and_reads_validate_digest_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            digest = save_bytes(root, b"data")
            self.assertEqual(read_plan(root, digest), b"data")
            self.assertEqual(sorted(p.name for p in root.iterdir()), [digest])
            os.chmod(root, 0o755)
            with self.assertRaisesRegex(Refused, "owner-private"):
                save_bytes(root, b"more")
            link = Path(tmp) / "link"
            link.symlink_to(root)
            os.chmod(root, 0o700)
            with self.assertRaisesRegex(Refused, "owner-private"):
                save_bytes(link, b"more")
            with self.assertRaisesRegex(Refused, "invalid plan digest"):
                read_plan(root, "../x")


if __name__ == "__main__":
    unittest.main()
