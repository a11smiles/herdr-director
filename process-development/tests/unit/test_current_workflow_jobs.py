import unittest
from unittest.mock import Mock

from kit.runtime.pull_review import pending_checks
from test_pull_review import BINDING, HEAD


class CurrentWorkflowJobsTests(unittest.TestCase):
    def inventory(self, attempt, current_jobs):
        workflow = dict(id="workflow", databaseId=91, runAttempt=attempt)
        rows = [{"__typename": "CheckRun", "id": str(number), "databaseId": number,
                 "name": "test", "status": "COMPLETED", "conclusion": result,
                 "checkSuite": {"id": "suite", "workflowRun": workflow}}
                for number, result in [(1, "FAILURE"), (2, "SUCCESS")]]
        rollup = dict(state="FAILURE", contexts=dict(totalCount=2, nodes=rows, pageInfo=dict(hasNextPage=False)))
        read = Mock(return_value=dict(total_count=len(current_jobs), jobs=[
            dict(id=n, run_id=91, head_sha=HEAD) for n in current_jobs]))
        current = {}
        pending_checks(BINDING, HEAD, rollup, read, current=current)
        return {row["databaseId"] for row in current.values()}, read

    def test_first_attempt_retains_both_same_name_siblings(self):
        ids, read = self.inventory(1, [1, 2])
        self.assertEqual(ids, {1, 2})
        read.assert_not_called()

    def test_rerun_uses_current_hosted_jobs_to_identify_superseded_result(self):
        ids, read = self.inventory(2, [2])
        self.assertEqual(ids, {2})
        self.assertIn("actions/runs/91/jobs?filter=latest", read.call_args.args[0][1])

    def test_rerun_retains_same_name_siblings_still_in_current_inventory(self):
        ids, _ = self.inventory(2, [1, 2])
        self.assertEqual(ids, {1, 2})
