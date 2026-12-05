import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.feature_review import feature_packet,verify_feature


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

    def test_all_native_requirements_can_own_an_outcome_and_missing_scope_remains_explicit(self):
        verify_feature(self.packet,self.action,self.report,"approved")
        row=self.report["mappings"][1]
        row.update(owners=[],missing="No Requirement owns retrieving a value.")
        verify_feature(self.packet,self.action,self.report,"approved")
        row["missing"]=None
        with self.assertRaisesRegex(Refused,"specific missing scope"):
            verify_feature(self.packet,self.action,self.report,"approved")

    def test_moved_criterion_or_foreign_parentage_cannot_supply_feature_coverage(self):
        self.report["mappings"][0]["owners"][0]["requirement"]=99
        with self.assertRaisesRegex(Refused,"current native Requirement"):
            verify_feature(self.packet,self.action,self.report,"approved")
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
