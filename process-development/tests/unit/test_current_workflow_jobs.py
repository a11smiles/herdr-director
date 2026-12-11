import unittest
from unittest.mock import Mock

from kit.runtime.pull_review import Refused, current_job_ids, pending_checks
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


class HostedJobInventoryTests(unittest.TestCase):
    def batch(self, ids, **fields):
        return dict(total_count=101, jobs=[dict(dict(id=n, run_id=91, head_sha=HEAD), **fields) for n in ids])

    def test_every_page_is_read_for_the_assigned_run_and_head(self):
        read = Mock(side_effect=[self.batch(range(1,101)), self.batch([101])])
        self.assertEqual(current_job_ids("org/project", HEAD, 91, read), set(range(1,102)))
        self.assertEqual([call.args[0][1].split("page=")[-1] for call in read.call_args_list], ["1","2"])

    def test_duplicate_or_missing_jobs_do_not_verify_a_billing_exception(self):
        for last in ([100], []):
            with self.subTest(last=last), self.assertRaises(Refused):
                current_job_ids("org/project", HEAD, 91, Mock(side_effect=[self.batch(range(1,101)), self.batch(last)]))

    def test_another_head_or_workflow_run_cannot_supply_current_job_evidence(self):
        for changed in (dict(head_sha="b"*40), dict(run_id=92)):
            with self.subTest(changed=changed), self.assertRaises(Refused):
                current_job_ids("org/project", HEAD, 91, Mock(return_value=self.batch([1], **changed)))
