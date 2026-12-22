"""The inspected pull request names each hosted check with its conclusion, without changing its review-input digest."""
import unittest
from unittest.mock import Mock

from kit.runtime.pull_review import inspect_pull, pull_facts, review_inputs
from test_pull_review import BINDING, HEAD, page


def with_runs(data):
    rollup = data["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    rollup.update(state="SUCCESS")
    rollup["contexts"].update(totalCount=2,nodes=[
        {"__typename":"CheckRun","id":"q","name":"build","status":"COMPLETED","conclusion":"SUCCESS"},
        {"__typename":"StatusContext","id":"s","context":"license/check","state":"SUCCESS","createdAt":"2026-12-01"}])
    return data


class NamedChecksTests(unittest.TestCase):
    def test_each_hosted_check_is_named_with_its_conclusion(self):
        pull = inspect_pull(BINDING,8,HEAD,read=Mock(return_value=with_runs(page([],count=0))))
        self.assertEqual(pull["checks"],[dict(name="build",conclusion="SUCCESS"),dict(name="license/check",conclusion="SUCCESS")])

    def test_the_named_checks_are_not_a_review_input(self):
        pull = inspect_pull(BINDING,8,HEAD,read=Mock(return_value=with_runs(page([],count=0))))
        bare = {key:value for key,value in pull.items() if key != "checks"}
        self.assertEqual(pull_facts(pull),pull_facts(bare))
        self.assertEqual(review_inputs(dict(pull=pull)),review_inputs(dict(pull=bare)))
