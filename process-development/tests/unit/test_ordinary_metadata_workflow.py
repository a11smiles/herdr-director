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
            self.assertIn("ref: ${{ github.event.pull_request.base.sha }}",validation)
            self.assertIn("pull-requests: read",validation)
            self.assertNotIn(": write",validation)
            self.assertNotIn("actions/checkout",publish)
            self.assertIn("pull-requests: write",publish)
            self.assertIn("statuses: write",publish)
