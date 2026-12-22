"""A pull request read for review lists each hosted check by name with its conclusion, so a completion packet can say what
every check concluded."""
import unittest

from kit.runtime.pull_review import inspect_pull

from test_pull_review import BINDING,page


class CheckListTests(unittest.TestCase):
    def test_each_check_run_and_status_context_is_listed_with_its_name_and_conclusion(self):
        data = page([],count=0)
        rollup = data["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
        rollup["state"] = "SUCCESS"
        rollup["contexts"].update(totalCount=2,nodes=[
            dict(__typename="CheckRun",id="a",databaseId=1,name="build",status="COMPLETED",conclusion="SUCCESS"),
            dict(__typename="StatusContext",id="b",context="ci/legacy",state="SUCCESS",createdAt="2026-12-01")])
        pull = inspect_pull(BINDING,8,"a"*40,read=lambda _:data)
        self.assertEqual(pull["checks"],[dict(name="build",conclusion="SUCCESS"),dict(name="ci/legacy",conclusion="SUCCESS")])
