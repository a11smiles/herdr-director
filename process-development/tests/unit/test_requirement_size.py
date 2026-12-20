import json
from datetime import date, timedelta
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.requirement_size import requirement_size,task_sizing
from kit.runtime.cli import main
from kit.runtime.tracker import ready_in_checkout,Refused,task_readiness


class RequirementSizeTests(unittest.TestCase):
    def setUp(self):
        self.binding=dict(slug="o/r",project=dict(tracker=dict(owner="o",number=2,iterationField="Sprint",requirementSizing=True)))
        self.children=[]
        self.proposed=None

    def page(self,rows,total=None,cursor=None):
        return dict(nodes=rows,totalCount=len(rows) if total is None else total,pageInfo=dict(hasNextPage=cursor is not None,endCursor=cursor))

    def issue(self,n,kind,iteration="current"):
        item=dict(id=f"I{n}",isArchived=False,project=dict(id="P"),iteration=dict(iterationId=iteration,startDate="2020-01-01",duration=14))
        return dict(number=n,id=f"N{n}",issueType=dict(name=kind),repository=dict(nameWithOwner="o/r"),
                    projectItems=self.page([item]))

    def read(self,args):
        if args[0]=="project":
            return dict(id="P")
        document=args[3]
        if "subIssues(first:" in document:
            node=self.issue(1,"Requirement")
            end="after=next" in args
            split=len(self.children)>5
            rows=self.children[5:] if end else self.children[:5]
            node["subIssues"]=self.page(rows,len(self.children),"next" if split and not end else None)
        elif "parent{number" in document:
            node=dict(self.issue(2,"Task"),parent=self.issue(1,"Requirement"))
        else:
            node=self.proposed
        return dict(data=dict(repository=dict(nameWithOwner="o/r",issue=node)))

    def test_eleventh_task_refused_while_question_and_repeated_link_do_not_use_a_slot(self):
        self.children=[self.issue(n,"Task") for n in range(2,12)]+[self.issue(13,"Question")]
        self.children[1]["state"]="CLOSED"
        def size(adding=None):
            return requirement_size(self.binding,1,adding=adding,read=self.read)
        self.assertTrue(size(2)["ready"])
        self.assertEqual(size()["questions"],1)
        self.assertEqual((size("new")["proposedCount"],size("new")["overLimit"],size("new")["ready"]),(11,True,False))
        self.proposed=self.issue(14,"Task","later")
        self.assertEqual(size(14)["otherIteration"],[14])
        self.children[-1]=self.children[0]
        with self.assertRaisesRegex(Refused,"incomplete"):
            size()

    def test_a_requirement_the_owner_made_larger_still_measures_ready_but_agents_cannot_add_to_it(self):
        self.children=[self.issue(n,"Task") for n in range(2,14)]
        def size(adding=None):
            return requirement_size(self.binding,1,adding=adding,read=self.read)
        self.assertEqual((size()["proposedCount"],size()["overLimit"],size()["ready"]),(12,True,True))
        self.assertTrue(size(2)["ready"])
        self.assertEqual((size("new")["proposedCount"],size("new")["ready"]),(13,False))

    def test_current_scope_comes_from_native_parent_only_within_the_hosted_iteration_window(self):
        def measure(start):
            def read(args):
                result=self.read(args)
                if "data" in result:
                    parent=result["data"]["repository"]["issue"]
                    parent["projectItems"]["nodes"][0]["iteration"].update(startDate=start.isoformat(),duration=1)
                    parent["body"]="### Acceptance criteria\n- [ ] 1. Retain the checkpoint."
                return result
            return requirement_size(self.binding,1,adding="new",read=read)
        day=date.today()
        self.assertEqual(measure(day)["currentParentCriteria"],["Retain the checkpoint."])
        for start in (day-timedelta(days=1),day+timedelta(days=1)):
            self.assertNotIn("currentParentCriteria",measure(start))

    def test_normal_prestart_uses_the_same_iteration_and_task_inventory_as_sizing(self):
        self.children=[self.issue(2,"Task"),self.issue(3,"Task","later")]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(self.binding["project"]))
            native=Mock(returncode=0,stdout=b"Ready: every checked condition holds.\n")
            def measure(binding,n):
                return task_sizing(binding,n,read=self.read)
            with patch("kit.runtime.tracker.subprocess.run",return_value=native), \
                    patch("kit.runtime.config.project_binding",return_value=self.binding), \
                    patch("kit.runtime.blockers.blocker_report",return_value=dict(relationships=[])) as dependencies, \
                    patch("kit.runtime.ancestor_blockers.task_reason",return_value=""), \
                    patch("kit.runtime.requirement_size.task_sizing",side_effect=measure):
                # An oversized Requirement is a note for the analyst. It never holds its Tasks back.
                self.assertTrue(ready_in_checkout(root,2))
                self.assertIn("Requirement sizing failed",task_readiness(root,2)["notes"][0]["reason"])
                self.children[1]=self.issue(3,"Task")
                self.assertTrue(ready_in_checkout(root,2))
                dependencies.return_value=dict(relationships=[dict(state="open",rule="same-parent-peer")])
                self.assertFalse(ready_in_checkout(root,2))
                dependencies.return_value=dict(relationships=[dict(state="open",rule="different-type"),
                                                               dict(state="closed",rule="same-parent-peer")])
                self.assertTrue(ready_in_checkout(root,2))
                dependencies.return_value=dict(relationships=[dict(state="open",rule="unverified-parent")])
                with self.assertRaisesRegex(Refused,"native dependency"):
                    ready_in_checkout(root,2)

    def test_native_parent_capacity_counts_every_child_but_existing_tasks_remain_eligible(self):
        self.children=[self.issue(2,"Task")]+[self.issue(n,"Question") for n in range(3,102)]
        size=lambda addition:requirement_size(self.binding,1,adding=addition,read=self.read)
        self.assertTrue(size(None)["ready"])
        self.assertIsNone(size(2)["placementDecision"])
        self.assertEqual(size("new")["placementDecision"],
                         dict(parent=1,children=100,limit=100,owner="product-owner"))
        self.proposed=self.issue(123,"Task","later")
        result=size(123)
        self.assertEqual((result["placementDecision"]["parent"],result["otherIteration"]),(1,[123]))
        self.children.pop()
        self.assertIsNone(size("new")["placementDecision"])

    def test_preparation_uses_the_same_signed_scope_assessment_as_task_start(self):
        self.binding["project"]["tracker"]["requirementCoverage"]=True
        self.children=[self.issue(2,"Task")]
        measured=requirement_size(self.binding,1,read=self.read)
        review=dict(requirement=1,ready=False,next="correct-requirement",gaps=[dict(issue=2,reason="split independent outcomes")])
        args=["requirement-size","--project",".","--requirement","1","--check"]
        with patch("kit.runtime.cli.project_binding",return_value=self.binding), \
                patch("kit.runtime.cli.requirement_size",return_value=measured), \
                patch("kit.runtime.cli.broker_request",return_value=review) as broker:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(args+["ready"]),1)
            self.assertEqual(json.loads(out.getvalue())["assessment"],review)
            review.update(ready=True,gaps=[],next="ready")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args+["ready"]),0)
                self.assertEqual(main(args+["link"]),0)
            self.assertEqual(broker.call_count,2)
