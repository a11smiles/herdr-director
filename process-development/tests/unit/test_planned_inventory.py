import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from kit.runtime.planned_inventory import inspect_planned
from kit.runtime.dispatch import Refused


class PlannedInventoryTests(unittest.TestCase):
    def test_capped_search_empty_page_and_moving_status_are_reconciled_by_issue(self):
        binding=dict(slug="org/repo",project=dict(tracker=dict(kind="github-project",number=1,owner="org",
                                                              statusField="Status",iterationField="Iteration")))
        issues=[*range(1,501),2805,2806,2807]
        observations=[]
        def read(args):
            if args[0]=="project":
                observations.append([])
                return dict(id="P1")
            offset=next((int(x.split("=")[1]) for x in args if x.startswith("cursor=")),0)
            observations[-1].append(offset)
            rows=[]
            # First page intentionally has a continuation cursor but no nodes.
            for number in issues[max(0,offset-1):max(0,offset-1)+100] if offset else []:
                status="Complete" if number==2806 and len(observations)>1 else "Planned"
                rows.append(dict(id="item"+str(number),isArchived=False,status=dict(name=status),
                                 iteration=dict(iterationId="i"),content=dict(__typename="Issue",number=number,
                                 repository=dict(nameWithOwner="org/repo"))))
            following=1 if offset==0 else offset+len(rows)
            has=following<=len(issues)
            return {"data":{"node":{"iterationField":{"configuration":{"iterations":[{"id":"i"}],"completedIterations":[]}},
                    "items":{"totalCount":len(issues),"nodes":rows,"pageInfo":{"hasNextPage":has,
                    "endCursor":str(following) if has else None}}}}}
        replies=[]
        def record(args):
            reply=read(args)
            replies.append([args,reply])
            return reply
        result=inspect_planned(binding,"i",issues[:500],read=record)
        self.assertTrue(result["complete"])
        self.assertEqual(result["issues"],[n for n in issues if n!=2806])
        self.assertEqual(result["count"],len(result["issues"]))
        self.assertEqual(result["missingFromSearch"],[2805,2807])
        self.assertEqual(result["changes"],[dict(added=[],removed=[2806])])
        self.assertEqual(len(observations),3)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            project=root/".process"
            project.mkdir()
            (project/"project.json").write_text(json.dumps(dict(binding["project"],repository=dict(slug=binding["slug"],defaultBranch="main"))))
            (root/"search.json").write_text(json.dumps(issues[:500]))
            fixture=root/"replies.json"
            fixture.write_text(json.dumps(replies))
            gh=root/"gh"
            gh.write_text("""#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
path=Path(os.environ["VETTING_PLANNED_RESPONSES"])
rows=json.loads(path.read_text())
args,result=rows.pop(0)
if args!=sys.argv[1:]: sys.exit(1)
path.write_text(json.dumps(rows))
print(json.dumps(result))
""")
            gh.chmod(0o755)
            env=dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"],VETTING_PLANNED_RESPONSES=str(fixture))
            command=[Path(__file__).resolve().parents[2]/"kit/bin/process","audit-planned","--project",root,
                     "--iteration-id","i","--search-ids",root/"search.json"]
            before=json.loads((Path(__file__).resolve().parents[1]/"fixtures/planned-inventory-before.json").read_bytes())
            self.assertEqual((before["entry"],before["exit"],before["returnedIssueSet"]),("kit/bin/process audit-planned",2,None))
            self.assertEqual(before["searchCount"],len(json.loads((root/"search.json").read_text())))
            after=json.loads(subprocess.check_output(command,env=env,text=True))
            self.assertEqual(after,result)
            self.assertEqual((after["count"],set(after["issues"])),(502,set(issues)-{2806}))
            self.assertEqual(json.loads(fixture.read_text()),[])
            failed=subprocess.run(command,env=env,capture_output=True,text=True)
            self.assertEqual(failed.returncode,1)
            self.assertFalse(json.loads(failed.stdout)["complete"])

    def test_unavailable_board_never_claims_complete(self):
        binding=dict(slug="org/repo",project=dict(tracker=dict(kind="github-project",number=1,owner="org",
                                                              statusField="Status",iterationField="Iteration")))
        def unavailable(args):
            raise Refused("unreadable project")
        result=inspect_planned(binding,"id",[91],read=unavailable)
        self.assertFalse(result["complete"])
        self.assertIsNone(result["count"])

    def test_a_changing_board_never_reports_a_final_issue_count(self):
        from unittest.mock import patch
        binding = dict(slug="org/repo", project=dict(tracker=dict(iterationField="Iteration")))
        metadata = {"configuration": {"iterations": [{"id": "i"}], "completedIterations": []}}
        def observation(number):
            row = dict(content={"number": number}, status={"name": "Planned"}, iteration={"iterationId": "i"})
            return "project", 1, [row], metadata
        with patch("kit.runtime.planned_inventory.project_items", side_effect=map(observation, [1, 2, 3])):
            result = inspect_planned(binding, "i", [1])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["count"])
        self.assertEqual(result["changes"], [{"added": [2], "removed": [1]}, {"added": [3], "removed": [2]}])
        # unusable arguments are refused, and an unreliable observation is reported instead of a count
        for iteration, search in (("", [1]), (None, [1]), ("i", (1,)), ("i", [0]), ("i", [True])):
            with self.subTest(iteration=iteration, search=search), self.assertRaisesRegex(Refused, "positive repository issue"):
                inspect_planned(binding, iteration, search)
        row = lambda number: dict(content={"number": number}, status={"name": "Planned"}, iteration={"iterationId": "i"})
        for name, observations, message in (
                ("project changes", [("p1", 1, [row(1)], metadata), ("p2", 1, [row(1)], metadata)], "project identity changed"),
                ("iteration unknown", [("p", 1, [row(1)], {"configuration": {"iterations": [], "completedIterations": []}})],
                 "iteration ID missing or ambiguous"),
                ("iteration ambiguous", [("p", 1, [row(1)], {"configuration": {"iterations": [{"id": "i"}],
                                                                                "completedIterations": [{"id": "i"}]}})],
                 "iteration ID missing or ambiguous"),
                ("issue repeated", [("p", 2, [row(1), row(1)], metadata)], "duplicate or invalid"),
                ("issue number invalid", [("p", 1, [row(0)], metadata)], "duplicate or invalid")):
            with self.subTest(name), patch("kit.runtime.planned_inventory.project_items", side_effect=observations):
                result = inspect_planned(binding, "i", [1])
            self.assertFalse(result["complete"])
            self.assertRegex(result["error"], message)
