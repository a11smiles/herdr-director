import unittest

from kit.runtime.pull_review import inspect_pull, hosted_checks_failed
from kit.runtime.task_completion import check_validation
from test_pull_review import BINDING, HEAD, page


class HostedBillingCompletionTests(unittest.TestCase):
    def observation(self, *, enabled=True, extra=None, rest_id=17):
        binding = dict(BINDING, project=dict(BINDING["project"], codeScanningBillingException=enabled))
        graph = page([], count=0)
        rollup = graph["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
        check = dict(__typename="CheckRun", id="scan", databaseId=17, name="CodeQL",
                     status="COMPLETED", conclusion="FAILURE")
        rows = [check] if extra is None else [check, extra]
        rollup.update(state="FAILURE", contexts=dict(totalCount=len(rows), nodes=rows,
                     pageInfo=dict(hasNextPage=False)))
        def read(args):
            if args[1]=="graphql":
                return graph
            if "/annotations" in args[1]:
                return [dict(annotation_level="failure", message="The job was not started because recent account payments have failed or your spending limit needs to be increased")]
            self.assertIn("commits/"+HEAD+"/check-runs", args[1])
            return dict(total_count=1, check_runs=[dict(id=rest_id, name="CodeQL", head_sha=HEAD,
                status="completed", conclusion="failure", app=dict(slug="github-advanced-security"),
                output=dict(annotations_count=1))])
        return inspect_pull(binding,8,HEAD,read=read)

    def test_verified_billing_refusal_is_reported_without_losing_the_raw_hosted_result(self):
        observed = self.observation()
        report = dict(issue=7)
        self.assertIsNone(check_validation(report, observed, 8, HEAD))
        self.assertEqual(report["checkRollup"], "FAILURE")
        self.assertEqual(report["verifiedBillingChecks"], observed["verifiedBillingChecks"])
        self.assertFalse(hosted_checks_failed(observed))

    def test_a_genuine_failed_context_a_different_run_or_an_unconfigured_project_cannot_borrow_the_billing_exception(self):
        other = dict(__typename="StatusContext", id="another", context="CodeQL", state="FAILURE")
        for name, kwargs in (("same-name status context", dict(extra=other)), ("different run", dict(rest_id=99)),
                             ("unconfigured project", dict(enabled=False))):
            with self.subTest(name):
                self.assertTrue(hosted_checks_failed(self.observation(**kwargs)))
