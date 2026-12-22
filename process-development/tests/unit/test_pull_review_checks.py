"""A pull request read for review lists each hosted check by name with its conclusion, so a completion packet can say what
every check concluded."""
import unittest

from kit.runtime.pull_review import inspect_pull,review_inputs

from test_pull_review import BINDING,page


class CheckListTests(unittest.TestCase):
    def read(self):
        data = page([],count=0)
        rollup = data["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
        rollup["state"] = "SUCCESS"
        rollup["contexts"].update(totalCount=2,nodes=[
            dict(__typename="CheckRun",id="a",databaseId=1,name="build",status="COMPLETED",conclusion="SUCCESS"),
            dict(__typename="StatusContext",id="b",context="ci/legacy",state="SUCCESS",createdAt="2026-12-01")])
        return inspect_pull(BINDING,8,"a"*40,read=lambda _:data)

    def test_each_check_run_and_status_context_is_listed_with_its_name_and_conclusion(self):
        data = page([],count=0)
        rollup = data["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
        rollup["state"] = "SUCCESS"
        rollup["contexts"].update(totalCount=2,nodes=[
            dict(__typename="CheckRun",id="a",databaseId=1,name="build",status="COMPLETED",conclusion="SUCCESS"),
            dict(__typename="StatusContext",id="b",context="ci/legacy",state="SUCCESS",createdAt="2026-12-01")])
        pull = inspect_pull(BINDING,8,"a"*40,read=lambda _:data)
        self.assertEqual(pull["checks"],[dict(name="build",conclusion="SUCCESS"),dict(name="ci/legacy",conclusion="SUCCESS")])

    def test_the_list_is_carried_beside_the_review_inputs_so_an_unchanged_pull_request_keeps_its_digest(self):
        # The digest below is what the installed code gives this pull request: a review already made on it stays its verdict.
        pull = self.read()
        self.assertIn("checks",pull)
        self.assertEqual(review_inputs({"pull":pull}),"8b840d44df55f18bade0c9f4ead8fa2fc19eb487a4203c68a7b53313c1f6d2e8")
        self.assertEqual(review_inputs({"pull":dict(pull,checks=[])}),review_inputs({"pull":pull}))
