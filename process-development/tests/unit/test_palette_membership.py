import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


spec=importlib.util.spec_from_file_location("palette_fixture",Path(__file__).resolve().parents[1]/"live/palette_fixture.py")
fixture=importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class PaletteMembershipTests(unittest.TestCase):
    def test_seed_exercises_each_delivery_lane(self):
        f=fixture.PaletteFixture.__new__(fixture.PaletteFixture)
        f.run,f.expected,f.lanes="test",{},{}
        f.project,f.status="board",dict(field="status",value="planned")
        with patch.object(f,"issue",side_effect=[(n,str(n)) for n in range(1,6)]) as issue, \
                patch.object(f,"assign_iteration"),patch.object(fixture,"gh"):
            f.seed()
        self.assertEqual(set(f.lanes.values()),{"Trivial","Standard","High"})
        for number,call in enumerate(issue.call_args_list[2:],3):
            self.assertIn("- Lane: "+f.lanes[number]+"\n",call.args[2])

    def test_hosted_fixture_rejects_base_without_native_closing_references(self):
        with patch.object(fixture,"gh",side_effect=[
            '{"id":"board","title":"Disposable Director test","public":false}',
            "true","main"
        ]):
            with self.assertRaisesRegex(ValueError,"GitHub default branch"):
                fixture.PaletteFixture(dict(project="test/herdr-process-vetting-private",
                    board=1,iteration={},status={},base="temporary"),unittest.TestCase())

    def test_interrupted_observation_preserves_issue_until_verified_release(self):
        case=unittest.TestCase()
        with patch.object(fixture,"gh",side_effect=[
            '{"id":"board","title":"Disposable Director test","public":false}',
            "true","main","https://github.com/test/issues/42",""
        ]) as github:
            project=fixture.PaletteFixture(dict(project="test/herdr-process-vetting-private",
                board=1,iteration={},status={},base="main"),case)
            project.issue("Task","Test","Verification")
            case.doCleanups()
            self.assertEqual(github.call_count,4)
            project.release()
            github.assert_called_with("issue","close","42","-R",project.repo)

    def test_project_auto_add_before_fixture_assignment_reuses_membership_of_the_right_board(self):
        f=fixture.PaletteFixture.__new__(fixture.PaletteFixture)
        f.board,f.owner,f.project=68,"owner","board-node"
        f.iteration={"field":"iteration","value":"week"}
        url="https://github.com/owner/repo/issues/652"
        calls=[]
        def gh(*args):
            calls.append(args)
            if args[:2]==("project","item-add"):
                raise subprocess.CalledProcessError(1,args,stderr="GraphQL: Content already exists in this project (addProjectV2ItemById)")
            if args[:2]==("api","graphql"):
                return json.dumps({"data":{"resource":{"projectItems":{"nodes":[
                    {"id":"wrong","project":{"id":"other"}},{"id":"correct","project":{"id":"board-node"}}],
                    "pageInfo":{"hasNextPage":False}}}}})
            return ""
        with patch.object(fixture,"gh",side_effect=gh):
            self.assertEqual(f.assign_iteration(url),"correct")
        self.assertIn("correct",calls[-1])
