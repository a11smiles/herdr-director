from pathlib import Path
import tempfile
import unittest

from kit.runtime.registration import project_validator_files


class OrdinaryMetadataWorkflowTests(unittest.TestCase):
    def test_known_legacy_workflow_is_replaced_with_base_validation_and_separate_publication(self):
        original=Path(__file__).resolve().parents[1]/"fixtures/hosted/pr-metadata.workflow.txt"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            workflow=root/".github/workflows/pr-metadata.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_bytes(original.read_bytes())
            result=project_validator_files(root)[workflow].decode()
            validation,publish=result.split("\n  publish:\n",1)
            self.assertIn("pull_request_target:",validation)
            self.assertIn("ref: ${{ github.sha }}",validation)
            self.assertIn('os.environ["GITHUB_REF"] != "refs/heads/" + branch',validation)
            self.assertIn("pull-requests: read",validation)
            self.assertNotIn(": write",validation)
            self.assertNotIn("actions/checkout",publish)
            self.assertIn("pull-requests: write",publish)
            self.assertIn("statuses: write",publish)

    def test_pinned_commands_keep_the_same_release_and_digest_across_reinstall(self):
        original = Path(__file__).resolve().parents[1] / "fixtures/hosted/pr-metadata-pinned.workflow.txt"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            workflow = root / ".github/workflows/pr-metadata.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_bytes(original.read_bytes())
            assets = project_validator_files(root)
            self.assertFalse(any(path.parent.name == "commands" for path in assets))
            self.assertIn(b'KIT_TAG: "process-kit-6dffa286"', assets[workflow])
            self.assertIn(b'KIT_SHA256: "6e809a59f5ddae83155cc017c82835df57737890ad90a26aea873659d6597a8c"', assets[workflow])
            workflow.write_bytes(assets[workflow])
            self.assertEqual(assets, project_validator_files(root))
