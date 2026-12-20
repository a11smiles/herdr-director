import json
import tempfile
import unittest
from pathlib import Path

from kit.runtime import defects, hosted_validator


class StaleCopy(unittest.TestCase):
    def test_an_older_hosted_validator_is_said_once_per_kit_release_and_shown_until_the_default_branch_carries_the_kits(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = dict(witness=str(Path(root) / "head"))
            binding = dict(slug="o/r", branch="main", root=root)
            said, seen, answers, heads = [], {}, [[".github/process-validator/pr-metadata.py"]], ["h1"]
            def check(release):
                return hosted_validator.check(cfg, binding, seen, release=release, find=lambda binding: answers[0],
                                              tip=lambda binding: heads[0], clock=lambda: 1000, out=said.append)
            self.assertEqual(check("k1"), answers[0])
            self.assertIsNone(check("k1"), "the same release and default-branch head are compared once")
            line = ("Hosted validator on o/r main is older than the kit: .github/process-validator/pr-metadata.py; trains may "
                    "need re-runs until it is updated (process-broker init-project in a checkout, delivered as a pull request)")
            self.assertEqual(said, [line])
            self.assertEqual([defects.line(row) for row in defects.open_defects(cfg)], ["Process defect: " + line])
            # a broker start begins a new memory: the same release is recorded again but not said again
            seen.clear()
            check("k1")
            self.assertEqual(len(said), 1)
            # a new kit release says it again
            check("k2")
            self.assertEqual(len(said), 2)
            # an unreadable default branch decides nothing and is read again
            answers[0], heads[0] = None, "h2"
            self.assertIsNone(check("k2"))
            self.assertEqual(len(defects.open_defects(cfg)), 1)
            # the default branch carries the kit's files: the record ends
            answers[0] = []
            self.assertEqual(check("k2"), [])
            self.assertEqual(defects.open_defects(cfg), [])

    def test_the_default_branch_copy_is_compared_with_the_kits_files(self):
        def read(binding, root):
            (root / "same.py").write_bytes(b"kit")
            (root / "old.py").write_bytes(b"older")
            return True
        files = lambda root, strict=True: {root / "same.py": b"kit", root / "old.py": b"kit", root / "missing.yml": b"kit"}
        self.assertEqual(hosted_validator.older(dict(), read=read, files=files), ["missing.yml", "old.py"])
        self.assertIsNone(hosted_validator.older(dict(), read=lambda binding, root: False, files=files))


class AdoptedReviews(unittest.TestCase):
    def test_the_default_branch_copy_is_read_once_per_head_for_the_adopted_review_lookup(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        binding = dict(slug="o/r", branch="main", root="/checkout")
        shown = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"for work in state.get('tasks')"))
        with patch.dict(hosted_validator._CAPABLE, clear=True):
            self.assertFalse(hosted_validator.reads_adopted(binding, run=shown, tip=lambda binding: "h1"))
            self.assertFalse(hosted_validator.reads_adopted(binding, run=shown, tip=lambda binding: "h1"))
            self.assertEqual(shown.call_count, 1)
            self.assertEqual(shown.call_args.args[0][-1], "refs/remotes/origin/main:.github/process-validator/pr-metadata.py")
            shown.return_value = SimpleNamespace(returncode=0, stdout=b"state.get('migrationInventory', {})")
            self.assertTrue(hosted_validator.reads_adopted(binding, run=shown, tip=lambda binding: "h2"))
            # a copy that cannot be read holds nothing
            shown.return_value = SimpleNamespace(returncode=128, stdout=b"")
            self.assertTrue(hosted_validator.reads_adopted(binding, run=shown, tip=lambda binding: "h3"))
        kit = Path(hosted_validator.__file__).resolve().parents[1] / "scripts/pr-metadata.py"
        self.assertIn(hosted_validator.READS_ADOPTED, kit.read_bytes(), "the kit's own validator has the lookup the hold tests for")


class SecurityStandsForItsHead(unittest.TestCase):
    def test_the_default_branch_copy_is_read_for_the_pass_that_stands_and_the_kits_own_has_it(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        binding = dict(slug="o/r", branch="main", root="/checkout")
        shown = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"if action.get('reviewBase') != live_base"))
        with patch.dict(hosted_validator._STANDS, clear=True):
            self.assertFalse(hosted_validator.reads_standing(binding, run=shown, tip=lambda binding: "h1"))
            self.assertFalse(hosted_validator.reads_standing(binding, run=shown, tip=lambda binding: "h1"))
            self.assertEqual(shown.call_count, 1)
            shown.return_value = SimpleNamespace(returncode=0, stdout=b"SECURITY_STANDS_FOR_HEAD = True")
            self.assertTrue(hosted_validator.reads_standing(binding, run=shown, tip=lambda binding: "h2"))
            shown.return_value = SimpleNamespace(returncode=128, stdout=b"")
            self.assertTrue(hosted_validator.reads_standing(binding, run=shown, tip=lambda binding: "h3"), "an unreadable copy holds nothing")
        kit = Path(hosted_validator.__file__).resolve().parents[1] / "scripts/pr-metadata.py"
        self.assertIn(hosted_validator.STANDS_FOR_HEAD, kit.read_bytes(), "the kit's own validator carries the marker the hold tests for")
        # only the validator script differs from a copy made before: the workflow and the helpers do not mention the base
        for name in ("templates/trusted-train.yml", "scripts/train_project.py", "scripts/agent_logs.py"):
            self.assertNotIn(b"reviewBase", (kit.parents[1] / name).read_bytes(), name)


class PrincipalCoverage(unittest.TestCase):
    """The one definition of which PRs the train's principal review covers, shared by the kit and the hosted copy."""
    def test_a_pr_is_covered_only_when_a_known_floor_reaches_a_known_principal_level_and_whatever_is_unknown_is_not(self):
        import runpy
        from kit.runtime import review_coverage
        kit = Path(hosted_validator.__file__).resolve().parents[1] / "scripts/pr-metadata.py"
        covers = runpy.run_path(str(kit))["principal_covers"]
        self.assertTrue(covers("R2", {}))                                   # the defaults: R2
        self.assertFalse(covers("R1", {}))
        self.assertTrue(covers("R3", {"principalMinLevel": "R3"}))
        self.assertFalse(covers("R2", {"principalMinLevel": "R3"}))
        self.assertTrue(covers("R3", None))
        for floor, security in ((None, {}), ("unknown", {}), ("R1", None)):
            self.assertFalse(covers(floor, security), (floor, security))
        self.assertFalse(covers("R3", {"principalMinLevel": "R9"}))
        self.assertFalse(covers(None, {}))
        # the kit reads the validator's own answer, and an answer it cannot read is not covered
        self.assertTrue(review_coverage.from_evidence({"risk": {"principalCovered": True}}))
        for evidence in ({}, None, {"risk": {}}, {"risk": {"principalCovered": "yes"}}, {"risk": {"principalCovered": False}}):
            self.assertFalse(review_coverage.from_evidence(evidence))
        from unittest.mock import Mock
        run = Mock(return_value=type("R", (), dict(returncode=0, stdout='{"head": "%s", "risk": {"principalCovered": true}}' % ("a" * 40)))())
        self.assertTrue(review_coverage.covered(dict(root="/r"), 4, "a" * 40, run=run))
        self.assertFalse(review_coverage.covered(dict(root="/r"), 4, "b" * 40, run=run), "another head's evidence")
        run.side_effect = OSError("gone")
        self.assertFalse(review_coverage.covered(dict(root="/r"), 4, "a" * 40, run=run))
        self.assertFalse(review_coverage.covered(dict(), 4, "a" * 40, run=run), "no checkout to ask")


if __name__ == "__main__":
    unittest.main()
