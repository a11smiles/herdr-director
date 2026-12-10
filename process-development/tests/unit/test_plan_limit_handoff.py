import copy
import hashlib
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plan_limit import Handoff,authorized_authors,handoff_body,marker_for,review_target
from test_effects import MemoryStore

LATEST=dict(result="rejected",candidate="e"*64,feedback="x")


def info(**extra):
    return dict(turnsUsed=5,changedRevisions=4,completeHistory=True,latest=LATEST,**extra)


class PlanLimitHandoffTests(unittest.TestCase):
    def setUp(self):
        self.cfg=dict(machine="m",witness="unused")
        self.binding=dict(slug="o/r",project=dict(review=dict(queue=dict(needsReviewStatus="Needs Review"))))
        self.store=MemoryStore()
        self.store.state.update(project="o/r",owner=dict(machine="m"))
        self.store.state["planHistory"]={"5":dict(initial="a"*64,completed=[s*64 for s in "abcde"],turns=5,latest=dict(LATEST))}
        self.calls=[]
        self.replies=[]
        self.stop=info()

    def read(self,args):
        self.calls.append(args)
        return self.replies.pop(0)

    def job(self,prior=None,body="body"):
        from kit.runtime import plan_limit
        self.addCleanup(setattr,plan_limit,"stopped",plan_limit.stopped)
        plan_limit.stopped=lambda state,issue:self.stop
        return Handoff(self.cfg,self.store,self.binding,5,lambda:True,self.read,self.stop,prior or {},body)

    def test_body_states_turns_revisions_and_hedges_incomplete_history(self):
        for complete,phrase in ((True,"contains 4 distinct"),(False,"contains at least 4 distinct")):
            with self.subTest(complete=complete):
                body=handoff_body(5,dict(info(),completeHistory=complete),"line one\nline two")
                self.assertEqual(body.splitlines()[0],marker_for(5))
                self.assertIn("ended after 5 consumed turns",body)
                self.assertIn(phrase,body)
                self.assertIn("Plan `"+"e"*64+"`",body)
                self.assertTrue(body.endswith("    line one\n    line two"))

    def test_review_target_and_authors_refuse_unregistered_configuration(self):
        self.assertEqual(review_target(self.binding),"Needs Review")
        self.binding["project"]["review"]["queue"]["needsReviewStatus"]=""
        with self.assertRaisesRegex(Refused,"owner-review status"):
            review_target(self.binding)
        queue=self.binding["project"]["review"]["queue"]
        self.assertEqual(authorized_authors(self.binding,"Broker"),{"broker"})
        for authors,author,message in ((["broker",""],"broker","invalid"),("broker","broker","invalid"),
                                       ([3],"broker","invalid"),(["other"],"broker","not a registered")):
            with self.subTest(authors=authors):
                queue["escalationAuthors"]=authors
                with self.assertRaisesRegex(Refused,message):
                    authorized_authors(self.binding,author)
        queue["escalationAuthors"]=["Second","broker"]
        self.assertEqual(authorized_authors(self.binding,"second"),{"second","broker"})

    def test_current_refuses_changed_ownership_and_save_journals_with_conflict_retry(self):
        job=self.job()
        self.assertEqual(job.current()[0],0)
        self.assertTrue(job.save("comment-intent"))
        self.assertFalse(job.save("comment-intent"))
        row=self.store.state["planLimitHandoffs"]["5"]
        self.assertEqual(row,dict(status="comment-intent",digest=job.digest,comment=None))
        job.digest="0"*64
        with self.assertRaisesRegex(Refused,"evidence changed"):
            job.save("complete",1)
        job.digest=hashlib.sha256(b"body").hexdigest()
        real=self.store.append
        def always_conflict(base,state):
            raise Conflict()
        self.store.append=always_conflict
        with self.assertRaisesRegex(Conflict,"reconciliation"):
            job.save("comment-confirmed",1)
        self.store.append=real
        for mutate,message in ((lambda s:s.update(epoch=9),"ownership"),(lambda s:s.update(retirement=1),"ownership")):
            with self.subTest(message=message):
                state=copy.deepcopy(self.store.state)
                mutate(self.store.state)
                with self.assertRaisesRegex(Refused,message):
                    job.current()
                self.store.state=state
        self.stop=None
        with self.assertRaisesRegex(Refused,"ownership or evidence"):
            job.current()

    def test_open_issue_requires_the_same_native_issue(self):
        job=self.job()
        good="https://api.github.com/repos/o/r/issues/5"
        for reply,expected in ((dict(number=5,url=good.upper().replace("HTTPS","https").replace("API.GITHUB.COM","api.github.com"),state="open"),True),
                               (dict(number=5,url=good,state="closed"),False),
                               (dict(number=6,url=good,state="open"),Refused),
                               (dict(number=5,url="https://elsewhere/repos/o/r/issues/5",state="open"),Refused)):
            with self.subTest(reply=reply):
                self.replies=[reply]
                if expected is Refused:
                    with self.assertRaisesRegex(Refused,"different native issue"):
                        job.open_issue()
                else:
                    self.assertIs(job.open_issue(),expected)
        self.assertEqual(self.calls[0],["api","repos/o/r/issues/5"])

    def note(self,ident,body,login="broker"):
        return dict(id=ident,user=dict(login=login),body=body)

    def test_find_selects_the_single_authorized_marker_note_and_refuses_ambiguity(self):
        job=self.job(prior=dict(comment=7))
        marker=marker_for(5)
        cases=[([[self.note(1,"plain"),self.note(2,marker+"\nx","stranger")]],None,None),
               ([[self.note(7,"body"),self.note(8,"other")]],7,None),
               ([[self.note(7,"body")],[self.note(8,"body")]],None,"differs from its journaled"),
               ([[self.note(9,"body")]],None,"original native identity")]
        for pages,want,message in cases:
            # only notes carrying the marker count: add it to the bodies that stand for handoffs
            pages=[[dict(n,body=marker+"\n"+n["body"]) if n["body"]=="body" else n for n in page] for page in pages]
            job.body=marker+"\nbody"
            with self.subTest(want=want,message=message):
                self.replies=[pages]
                if message:
                    with self.assertRaisesRegex(Refused,message):
                        job.find({"broker"})
                else:
                    self.assertEqual(job.find({"broker"}),want)

    def test_revise_updates_only_earlier_review_notes_and_requires_readback(self):
        job=self.job(body=marker_for(5)+"\nnew")
        old=self.note(7,marker_for(5)+"\nplan-review stopped automatic review of #5: old")
        patch=["api","--method","PATCH","repos/o/r/issues/comments/7","-f","body="+job.body]
        self.replies=[None,dict(id=7,body=job.body,user=dict(login="broker"))]
        job.revise(old)
        self.assertEqual(self.calls,[patch,["api","repos/o/r/issues/comments/7"]])
        for reply in (dict(id=8,body=job.body,user=dict(login="broker")),dict(id=7,body="stale",user=dict(login="broker")),
                      dict(id=7,body=job.body,user=dict(login="other"))):
            with self.subTest(reply=reply):
                self.replies=[None,reply]
                with self.assertRaisesRegex(Refused,"native readback"):
                    job.revise(old)
        with self.assertRaisesRegex(Refused,"outside the recorded review"):
            job.revise(self.note(7,marker_for(5)+"\nhand edited"))

    def test_ensure_comment_posts_once_then_reads_back_and_refuses_when_absent(self):
        job=self.job(body=marker_for(5)+"\nnew")
        posted=self.note(42,job.body)
        self.replies=[[[]],None,[[posted]]]
        self.assertEqual(job.ensure_comment({"broker"}),42)
        self.assertEqual(self.calls[1][:3],["api","--method","POST"])
        self.assertEqual(self.store.state["planLimitHandoffs"]["5"]["status"],"comment-intent")
        retry=self.job(prior=dict(status="comment-intent"),body=job.body)
        self.calls.clear()
        self.replies=[[[]]]
        with self.assertRaisesRegex(Refused,"awaits native readback"):
            retry.ensure_comment({"broker"})
        self.assertEqual(len(self.calls),1)
