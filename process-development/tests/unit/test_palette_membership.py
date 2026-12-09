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
