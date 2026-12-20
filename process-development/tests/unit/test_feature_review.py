import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime import feature_review
from kit.runtime.feature_review import feature_packet,review_feature,verify_feature,verify_proposals


class FeatureReviewTests(unittest.TestCase):
    def setUp(self):
        self.binding=dict(slug="org/repo")
        def issue(n,kind,text):
            return dict(number=n,type=dict(name=kind),url=f"https://api.github.com/repos/org/repo/issues/{n}",state="open",
                        title=text,body="### Outcome\n\n"+text+"\n\n### Acceptance criteria\n\n- [ ] 1. "+text)
        self.root=issue(1,"Feature","Return the first stored value.")
        self.children=[[issue(2,"Requirement","Persist the first value.")],[issue(3,"Requirement","Read the persisted value.")]]
        self.packet=self.observe()
        self.action=dict(issue=1,contextDigest=self.packet["digest"],inputHead="a"*40)
        self.report=dict(feature=1,digest=self.packet["digest"],mappings=[dict(number=i,text="Return the first stored value.",
                         owners=[dict(requirement=2,criterion=1,quote="Persist the first"),dict(requirement=3,criterion=1,quote="Read the persisted")],
                         missing=None) for i in (1,2)])

    def observe(self):
        return feature_packet(self.binding,1,"a"*40,read=Mock(side_effect=[self.root,self.children]))

    def test_a_feature_without_criteria_maps_its_outcome_and_carries_its_scope(self):
        self.root["body"]="### Outcome\n\nReturn the first stored value.\n\n### Scope\n\n- In: reads\n- Out: writes\n\n### Area\n\ncore"
        packet=self.observe()
        self.assertEqual([s["text"] for s in packet["statements"]],["Return the first stored value."])
        self.assertEqual(packet["scope"]["featureScope"],"- In: reads\n- Out: writes")

    def test_all_native_requirements_can_own_an_outcome_and_missing_scope_remains_explicit(self):
        verify_feature(self.packet,self.action,self.report,"approved")
        row=self.report["mappings"][1]
        row.update(owners=[],missing="No Requirement owns retrieving a value.")
        verify_feature(self.packet,self.action,self.report,"approved")
        row["missing"]=None
        with self.assertRaisesRegex(Refused,"specific missing scope"):
            verify_feature(self.packet,self.action,self.report,"approved")
        row["missing"]="No Requirement owns retrieving a value."
        with self.assertRaisesRegex(Refused,"differs from the reserved scope"):
            verify_feature(self.packet,self.action,self.report,"rejected")

    def test_moved_criterion_or_foreign_parentage_cannot_supply_feature_coverage(self):
        owner=self.report["mappings"][0]["owners"][0]
        self.report["mappings"][0]["owners"][0]=dict(requirement=2)
        with self.assertRaisesRegex(Refused,"must name a native Requirement criterion"):
            verify_feature(self.packet,self.action,self.report,"approved")
        self.report["mappings"][0]["owners"][0]=owner
        owner["requirement"]=99
        with self.assertRaisesRegex(Refused,"current native Requirement"):
            verify_feature(self.packet,self.action,self.report,"approved")
        owner["requirement"]=2
        for name,change in (("quote not written in the criterion",dict(quote="Persist the second")),
                            ("criterion beyond the Requirement",dict(criterion=2)),
                            ("empty quote",dict(quote=" "))):
            with self.subTest(name),self.assertRaisesRegex(Refused,"current native Requirement"):
                self.report["mappings"][0]["owners"][0]=dict(owner,**change)
                verify_feature(self.packet,self.action,self.report,"approved")
        self.report["mappings"][0]["owners"][0]=owner
        with self.subTest("the same criterion owned twice"),self.assertRaisesRegex(Refused,"current native Requirement"):
            self.report["mappings"][0]["owners"].append(dict(owner))
            verify_feature(self.packet,self.action,self.report,"approved")
        self.report["mappings"][0]["owners"].pop()
        for name,action in (("another head",dict(self.action,inputHead="b"*40)),("another context",dict(self.action,contextDigest="0"*64)),
                            ("another Feature",dict(self.action,issue=7))):
            with self.subTest(name),self.assertRaisesRegex(Refused,"differs from the reserved scope"):
                verify_feature(self.packet,action,self.report,"approved")
        self.children[0][0]["body"]+="\n- [ ] 2. Retrieve the value."
        self.assertNotEqual(self.observe()["digest"],self.packet["digest"])
        self.children[0][0]["url"]="https://api.github.com/repos/other/repo/issues/2"
        with self.assertRaisesRegex(Refused,"native issue identity"):
            self.observe()

    def test_existing_feature_question_blocks_only_its_affected_proposal_until_the_owner_answer_is_incorporated(self):
        from kit.runtime.feature_review import feature_questions
        self.binding["project"]=dict(productOwnerLogin="owner",labels=dict(area=["tooling"]))
        self.root.update(milestone=dict(title="M"),labels=[dict(name="tooling")])
        url="https://api.github.com/repos/org/repo/issues/4"
        self.children[0].append(dict(number=4,url=url,state="open",type=dict(name="Question"),title="Which value?",body="First or last?"))
        comment=dict(issue_url=url,user=dict(login="owner"),id=46,body="Use the first value.")
        packet=feature_packet(self.binding,1,"a"*40,read=Mock(side_effect=[self.root,self.children,[[comment]]]))
        action=dict(self.action,contextDigest=packet["digest"])
        self.report.update(digest=packet["digest"],questions=[dict(issue=4,criteria=[2],reason="Selects the value.",answer=None)])
        self.report["mappings"][0]["missing"]="The return value is missing."
        def body(parent):
            return "### Outcome\nReturn the stored value.\n\n### Acceptance criteria\n- [ ] 1. Return the stored value.\n\n### Context\nParent: #"+parent
        self.report["newRequirements"]=[dict(statements=[1],title="Return the value",body=body("1"),
                                       tasks=[dict(title="Return the stored value",body=body("{{requirement}}"))])]
        verify_feature(packet,action,self.report,"approved")
        self.assertEqual(feature_questions(packet,self.report)[0]["next"],"reconcile-owner-response")
        self.report["newRequirements"][0]["statements"]=[2]
        self.report["mappings"][1]["missing"]="The return value is missing."
        with self.assertRaisesRegex(Refused,"unresolved Feature decision"):
            verify_feature(packet,action,self.report,"approved")

    def test_unreadable_feature_inventories_and_question_threads_are_refused(self):
        self.binding["project"]=dict(productOwnerLogin="owner",labels={})
        url="https://api.github.com/repos/org/repo/issues/4"
        question=dict(number=4,url=url,state="open",type=dict(name="Question"),title="Which?",body="First or last?")
        good=dict(issue_url=url,user=dict(login="owner"),id=1,body="Use the first.")
        def packet(root=None,pages=None,thread=None):
            return feature_packet(self.binding,1,"a"*40,read=Mock(side_effect=[self.root if root is None else root,[[question]] if pages is None else pages,[[good]] if thread is None else thread]))
        with self.subTest("a skipped native issue type is not scope"):
            other=dict(self.children[0][0],number=9,url=url.replace("4","9"),type=dict(name="Task"))
            self.assertEqual(packet(pages=[[other]])["requirements"],[])
        refusals={
            "registered repository or native issue type":dict(root=dict(self.root,type=dict(name="Task"))),
            "child inventory is incomplete":dict(pages=[]),
            "incomplete decision thread":dict(thread=[]),
            "inconsistent decision provenance":dict(thread=[[good,dict(good)]]),
        }
        for message,change in refusals.items():
            with self.subTest(message),self.assertRaisesRegex(Refused,message):
                packet(**change)
        with self.subTest("a comment from another issue breaks decision provenance"):
            with self.assertRaisesRegex(Refused,"inconsistent decision provenance"):
                packet(thread=[[dict(good,issue_url=url.replace("4","5"))]])

    def test_proposed_requirements_must_own_one_atomic_missing_outcome_with_supporting_tasks(self):
        def body(text,parent="1"):
            return f"### Outcome\n{text}.\n\n### Acceptance criteria\n- [ ] 1. {text}.\n\n### Context\nParent: #{parent}"
        task=lambda text="Store the value":dict(title=text,body=body(text,"{{requirement}}"))
        proposal=lambda **change:dict(dict(statements=[1],title="Return the value",body=body("Return the value"),tasks=[task()]),**change)
        packet=deepcopy(self.packet)
        packet["filing"]=dict(milestone="M",labels=["tooling"])
        report=lambda *rows:dict(mappings=[dict(number=1,missing="Gap."),dict(number=2,missing=None)],newRequirements=list(rows))
        self.assertEqual(len(verify_proposals(packet,report(proposal()))),1)
        self.assertEqual(verify_proposals(packet,dict(mappings=[])),[])
        bad_filing=dict(packet,filing=dict(milestone=None,labels=[]))
        refusals=[
            ("individual missing outcomes",packet,dict(mappings=[],newRequirements="x")),
            ("placement metadata",bad_filing,report(proposal())),
            ("name its missing statements",packet,report(dict(proposal(),extra=1))),
            ("exactly once",packet,report(proposal(statements=[2]))),
            ("exactly once",packet,report(proposal(statements=[1,1]))),
            ("exactly once",packet,report(proposal(statements=[]))),
            ("exactly once",packet,report(proposal(),proposal(title="Another value"))),
            ("reuse the existing Requirement",dict(packet,requirements=[dict(number=2,criteria=["Return the value."])]),report(proposal())),
            ("one to ten supporting Tasks",packet,report(proposal(tasks=[]))),
            ("title and native body",packet,report(proposal(tasks=[dict(title="x")]))),
            ("unique coverage",packet,report(proposal(tasks=[task(),task()]))),
            ("direct parent",packet,report(proposal(tasks=[dict(task(),body=body("Store the value","1"))]))),
        ]
        for message,source,assessment in refusals:
            with self.subTest(message),self.assertRaisesRegex(Refused,message):
                verify_proposals(source,assessment)

    def test_a_feature_review_routes_its_questions_and_records_them_with_the_receipt(self):
        review=dict(feature=1,receipt="r1",next="reviewed",questions=[dict(issue=4)],mappings=[])
        with patch.object(feature_review,"planning_review",return_value=review) as planned, \
                patch.object(feature_review,"feature_questions",return_value=[dict(next="route")]), \
                patch("kit.runtime.planning_questions.record_routes") as record:
            result=review_feature("cfg","store","binding",self.packet,"enabled","capacity",send="sender")
        self.assertEqual((result["questionRoutes"],"questions" in result),([dict(next="route")],False))
        record.assert_called_once_with("cfg","store","binding","enabled",1,"r1",[dict(next="route")])
        self.assertEqual(planned.call_args.kwargs["send"],"sender")
        with patch.object(feature_review,"planning_review",return_value=dict(feature=1,receipt=None,next="wait")), \
                patch("kit.runtime.planning_questions.record_routes") as record:
            self.assertEqual(review_feature("cfg","store","binding",self.packet,"enabled","capacity")["next"],"wait")
        record.assert_not_called()
