import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import unittest
from types import SimpleNamespace

from kit.runtime.dispatch import new_state
from kit.runtime.issue_team import admit_team


class LeadAfterReturnTests(unittest.TestCase):
    def setUp(self):
        self.state=new_state("org/repo")
        self.state.update(epoch=2,owner=dict(machine="local",terminal="director"))
        self.channel=SimpleNamespace(cfg=dict(machine="local"),enabled=lambda:True,broker=SimpleNamespace(capacity=None))

    def register(self,issue=792):
        self.state.setdefault("tasks",{})[str(issue)]=dict(scope_evidence=["criterion"])
        return self.admit(issue)

    def admit(self,issue=792):
        return admit_team(self.channel,self.state,issue,2)

    def settle(self,action,disposition):
        action.update(status="settled",disposition=disposition,transport="sent")

    def send_back(self,issue=792):
        from kit.runtime.backlog_structure import withdraw
        withdraw(self.state,str(issue))

    def test_a_task_returned_after_its_lead_was_interrupted_gets_a_new_lead(self):
        self.assert_new_lead_after("interrupted")

    def test_a_task_returned_to_the_backlog_with_its_lead_settled_gets_a_new_lead(self):
        self.assert_new_lead_after("returned-to-backlog")

    def assert_new_lead_after(self,disposition):
        first=self.register()
        self.settle(first,disposition)
        self.send_back()
        self.assertNotIn("792",self.state.get("issueTeams",{}))
        self.state.setdefault("tasks",{})["792"]=dict(scope_evidence=["criterion"])
        again=self.admit()
        self.assertEqual(again["status"],"reserved")
        self.assertNotEqual(again["id"],first["id"])
        self.assertEqual(self.state["issueTeams"]["792"],again["id"])
        count=len(self.state["actions"])
        self.assertEqual(self.admit()["id"],again["id"])
        self.assertEqual(len(self.state["actions"]),count)

    def test_a_task_returned_twice_gets_a_third_distinct_lead(self):
        ids=[]
        action=self.register()
        for turn in range(2):
            ids.append(action["id"])
            self.settle(action,"returned-to-backlog")
            self.send_back()
            self.state.setdefault("tasks",{})["792"]=dict(scope_evidence=["criterion"])
            action=self.admit()
        ids.append(action["id"])
        self.assertEqual(len(set(ids)),3)
        self.assertEqual(self.state["issueTeams"]["792"],ids[2])

    def test_a_live_lead_and_a_first_lead_keep_their_keys(self):
        import hashlib
        from kit.runtime.authority import canonical
        first=self.register()
        self.assertEqual(first["id"],hashlib.sha256(canonical(["org/repo",2,792,"issue-team"])).hexdigest())
        first["status"]="acknowledged"
        self.assertEqual(self.admit()["id"],first["id"])
        self.assertEqual(len(self.state["actions"]),1)

    def test_a_settled_lead_that_launches_nothing_is_said_aloud(self):
        from kit.runtime.issue_team import assign
        first=self.register()
        self.settle(first,"returned-to-backlog")
        class Store:
            def __init__(inner):
                inner.revision=0
            def read(inner):
                return inner.revision,self.state
            def append(inner,revision,state):
                inner.revision+=1
        # the pointer names a settled lead of this epoch: deliver hands back a settled action and launches nothing
        self.channel.store=Store()
        self.channel.team_transport=lambda action:self.fail("nothing may be sent for a settled action")
        err=io.StringIO()
        with contextlib.redirect_stderr(err):
            result=assign(self.channel,792,self.state)
        self.assertEqual(result["status"],"settled")
        self.assertIn("#792",err.getvalue())
        self.assertIn("settled lead",err.getvalue())
