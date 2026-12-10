import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.issue_ownership import other_owners


class IssueOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.slug="org/repo"
        self.url="https://api.github.com/repos/"+self.slug
        self.proposal=dict(title="Return the stored reason",body="### Outcome\nRead the reason.\n\n### Acceptance criteria\n- [ ] 1. "
                           "Given a stored reason, when queried, then return that reason.")
        self.row=dict(self.proposal,number=17,type=dict(name="Task"),state="closed",url=self.url+"/issues/17",repository_url=self.url)
        self.count=1
        self.searched=[]

    def observe(self,args):
        if "search/issues" in args:
            self.searched.append(next(a for a in args if a.startswith("q=")))
            return dict(total_count=self.count,items=[self.row],incomplete_results=False)
        if args[-1].endswith("/parent"):
            return dict(number=7,url=self.url+"/issues/7")
        return self.row

    def check(self,parent):
        return other_owners(dict(slug=self.slug),"Task",parent,self.proposal,read=self.observe)

    def test_closed_matching_task_elsewhere_is_identified_but_its_parent_gets_no_blocker(self):
        self.assertEqual(self.check(3),[dict(issue=17,parent=7,state="closed")])
        self.assertTrue(all("is:open" not in q and "is:closed" not in q for q in self.searched))
        self.assertEqual(self.check(7),[])
        self.row["body"]=self.row["body"].replace("then return that reason","then delete that reason")
        self.assertEqual(self.check(3),[])

    def test_incomplete_results_never_establish_absent_ownership(self):
        self.count=2
        with self.assertRaisesRegex(Refused,"during repository search"):
            self.check(3)
        self.count=1
        self.row["repository_url"]="https://api.github.com/repos/other/repo"
        with self.assertRaisesRegex(Refused,"inconsistent identities"):
            self.check(3)

    def test_sibling_with_several_criteria_recognizes_an_existing_owner_of_the_second(self):
        self.proposal["body"]+="\n- [ ] 2. Preserve the reason across restarts."
        self.row["body"]=self.row["body"].split("- [ ]")[0]+"- [ ] 1. Preserve the reason across restarts."
        self.assertEqual(self.check(3),[dict(issue=17,parent=7,state="closed")])
