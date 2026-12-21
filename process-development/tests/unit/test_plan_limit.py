from concurrent.futures import ThreadPoolExecutor
from threading import Barrier,BrokenBarrierError
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import BudgetExhausted,Refused,acknowledge,new_state,reserve
from kit.runtime.migration import history_baseline
from kit.runtime.plan_history import progress
from kit.runtime.plan_limit import FEEDBACK_LIMIT,publish_limit,stopped
from kit.runtime.workflow import begin_task,finish_stage
from test_effects import MemoryStore


class PlanLimitTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg=dict(machine="m",witness=str(Path(tmp.name)/"journal"))
        self.binding=dict(slug="o/r",project=dict(review=dict(queue=dict(needsReviewStatus="Needs Review"))))
        self.store=MemoryStore()
        self.store.state.update(project="o/r",owner=dict(machine="m"))
        self.store.state["planHistory"]={"5":dict(initial="a"*64,completed=[s*64 for s in "abcde"],turns=5,
             latest=dict(result="rejected",candidate="e"*64,feedback="Criterion 4 needs a run from the documented directory."))}
        self.notes=[]
        self.board="Planned"
        self.status_writes=0
        self.drop_comment=False
        self.drop_status=False

    def read(self,args):
        if args[-1]=="repos/o/r/issues/5":
            return dict(number=5,state="open",url="https://api.github.com/repos/o/r/issues/5")
        if args==["api","user"]:
            return dict(login="broker")
        if "--slurp" in args:
            return [list(self.notes)]
        if args[-1]=="repos/o/r/issues/comments/17":
            return self.notes[0]
        if "PATCH" in args:
            self.notes[0]["body"]=args[-1][5:]
            return self.notes[0]
        self.assertEqual(args[2],"POST")
        self.notes.append(dict(id=42,user=dict(login="broker"),body=args[-1][5:]))
        if self.drop_comment:
            self.drop_comment=False
            raise OSError("lost comment reply")

    def write(self,b,n,target,fence):
        fence()
        self.status_writes+=1
        if self.drop_status:
            self.drop_status=False
            raise OSError("unavailable status writer")
        self.board=target

    def run_handoff(self):
        return publish_limit(self.cfg,self.store,self.binding,5,lambda:True,read=self.read,
                             status=lambda *_:self.board,write=self.write)

    def test_concurrent_restart_finishes_status_after_lost_comment_reply_and_failed_status_write(self):
        self.drop_comment=True
        self.drop_status=True
        with self.assertRaisesRegex(OSError,"comment"):
            self.run_handoff()
        with self.assertRaisesRegex(OSError,"status"):
            self.run_handoff()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([r["comment"] for r in pool.map(lambda _:self.run_handoff(),range(2))],[42,42])
        self.assertEqual(self.board,"Needs Review")
        self.assertEqual(self.status_writes,2)
        self.assertEqual(len(self.notes),1)
        self.assertEqual(self.notes[0]["body"].splitlines()[0],"<!-- plan-review-escalation: #5 -->")
        self.assertIn("4 distinct changed revisions",self.notes[0]["body"])
        self.assertIn("documented directory",self.notes[0]["body"])
        self.assertEqual(self.store.state["actions"],{})

    def test_approval_on_final_turn_advances_while_rejection_cannot_reserve_a_sixth(self):
        for verdict in ("approved","revision-required"):
            state=new_state("o/r")
            state.update(epoch=1,owner=dict(machine="m",terminal="fixture"))
            begin_task(state,5,["Record the first signal"])
            task=state["tasks"]["5"]
            native=self.store.state["planHistory"]["5"]
            state["planHistory"]={"5":dict(native,turns=4,completed=native["completed"][:4],
                                           latest=dict(result="rejected",candidate="d"*64,feedback="Original finding."))}
            task["historyBaseline"]=history_baseline(dict(plan=dict(receipts=list("abcd"),lastRejected=True,
                                                                     stopped=False,complete=True)))
            self.assertIsNone(stopped(state,5))
            a=reserve(state,5,"plan","initial",state["epoch"])
            self.assertEqual(a["ordinal"],5)
            task["active"]=a["id"]
            a["plan"]="e"*64
            a["finding"]="f"*64
            acknowledge(state,a["id"],state["epoch"],"test")
            finish_stage(state,5,a["id"],state["epoch"],verdict)
            self.assertEqual(progress(state,5)["changedRevisions"],4)
            if verdict=="approved":
                self.assertIsNone(stopped(state,5))
                self.assertEqual(task["stage"],"development")
            else:
                self.assertEqual(stopped(state,5)["turnsUsed"],5)
                from kit.runtime.plan_limit import owed
                self.assertFalse(owed(state,5), "a registered Task out of plan turns is the Governor's, never the owner's board")
                state["tasks"].pop("5")
                self.assertTrue(owed(state,5), "a history no Task carries is still handed to the board")
                begin_task(state,5,["Record the first signal"])
                with self.assertRaises(BudgetExhausted):
                    reserve(state,5,"plan","another",state["epoch"])

    def test_broker_service_publishes_existing_over_limit_plan_before_any_new_review(self):
        from kit.runtime.adjudication import ReviewService
        self.cfg.update(worktree="fixture",project="o/r")
        self.store.state["planHistory"]["5"]["turns"]=20
        service=ReviewService(self.cfg,self.store,None,lambda:True)
        self.addCleanup(service.close)
        with patch("kit.runtime.config.project_binding",return_value=self.binding), \
                patch("kit.runtime.plan_limit.publish_limit",side_effect=lambda *_:self.run_handoff()) as publish, \
                patch("kit.runtime.adjudication.invoke",side_effect=AssertionError("no reviewer required")):
            service.run()
            service.run()
        publish.assert_called_once()
        self.assertEqual(len(self.notes),1)
        self.assertIn("20 consumed turns",self.notes[0]["body"])
        self.assertEqual(self.store.state["actions"],{})

    def check_feedback_is_bounded_inert_and_contains_no_local_paths(self):
        latest=self.store.state["planHistory"]["5"]["latest"]
        latest["feedback"]=("Criterion 4 fails. See https://example.org/path, ask @example/team, "
                            "view '/Users/test/Private Folder/file.txt' or C:\\Mocks\\fixture.txt.\n"
                            "```\n</details>\n"+("record " * FEEDBACK_LIMIT))
        self.run_handoff()
        body=self.notes[0]["body"]
        self.assertEqual(body.splitlines()[0],"<!-- plan-review-escalation: #5 -->")
        self.assertIn("4 distinct changed revisions",body)
        block=body.split("unresolved feedback.\n\n",1)[1].splitlines()
        self.assertTrue(all(line.startswith("    ") for line in block))
        text="\n".join(line[4:] for line in block)
        self.assertLessEqual(len(text),FEEDBACK_LIMIT)
        self.assertTrue(text.endswith("…"))
        for item in ("https://","@example","/Users/","Private Folder","Mocks"):
            self.assertNotIn(item,body)
        self.assertIn("Criterion 4 fails.",text)

    def check_pre_cutover_marker_is_updated_in_place_with_the_current_feedback(self):
        self.notes.append(dict(id=17,user=dict(login="broker"),body="<!-- plan-review-escalation: #5 -->\n"
                          "plan-review stopped automatic review of #5: earlier feedback"))
        self.assertEqual(self.run_handoff()["comment"],17)
        self.assertEqual(len(self.notes),1)
        self.assertIn("documented directory",self.notes[0]["body"])

    def check_registered_second_author_recovers_original_comment_after_lost_write(self):
        self.binding["project"]["review"]["queue"]["escalationAuthors"]=["broker","second"]
        foreign=dict(id=8,user=dict(login="reader"),body="<!-- plan-review-escalation: #5 -->\nUntrusted marker")
        self.notes.append(foreign.copy())
        self.drop_comment=True
        with self.assertRaises(OSError):
            self.run_handoff()
        original=self.read
        self.read=lambda args:dict(login="second") if args==["api","user"] else original(args)
        self.assertEqual(self.run_handoff()["comment"],42)
        self.assertEqual([n["id"] for n in self.notes],[8,42])
        self.assertEqual(self.notes[0],foreign)

    def check_two_registered_accounts_escalating_together_leave_one_comment(self):
        self.binding["project"]["review"]["queue"]["escalationAuthors"]=["broker","second"]
        original,gate=self.read,Barrier(2,timeout=.3)
        def as_account(login):
            def read(args):
                if args==["api","user"]:
                    return dict(login=login)
                if "POST" in args:
                    try:
                        gate.wait()
                    except BrokenBarrierError:
                        pass
                return original(args)
            return read
        def escalate(login):
            return publish_limit(self.cfg,self.store,self.binding,5,lambda:True,read=as_account(login),
                                 status=lambda *_:self.board,write=self.write)
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts=list(pool.map(escalate,["broker","second"]))
        self.assertEqual(len(self.notes),1)
        self.assertEqual({r["comment"] for r in receipts},{42})

    def test_published_note_is_bounded_updated_in_place_and_recovered_by_registered_author(self):
        for check in (self.check_feedback_is_bounded_inert_and_contains_no_local_paths,
                      self.check_pre_cutover_marker_is_updated_in_place_with_the_current_feedback,
                      self.check_registered_second_author_recovers_original_comment_after_lost_write,
                      self.check_two_registered_accounts_escalating_together_leave_one_comment):
            with self.subTest(check=check.__name__):
                self.setUp()
                check()

    def test_refusals_and_early_returns_leave_the_tracker_untouched_or_unfinished(self):
        self.run_handoff()
        done=self.store.state["planLimitHandoffs"]["5"]
        self.assertEqual(self.run_handoff(),done)
        self.setUp()
        self.assertIsNone(publish_limit(self.cfg,self.store,self.binding,6,lambda:True,read=self.read))
        self.binding["project"]["review"]["queue"]["needsReviewStatus"]=""
        with self.assertRaisesRegex(Refused,"owner-review status"):
            self.run_handoff()
        self.setUp()
        self.binding["project"]["tracker"]=dict(completion=dict(finished=["Done"]))
        self.board="Done"
        self.assertIsNone(self.run_handoff())
        self.assertEqual(self.notes,[])
        read=self.read
        self.read=lambda args:dict(read(args),state="closed") if args[-1]=="repos/o/r/issues/5" else read(args)
        self.binding["project"]["tracker"]=dict()
        self.assertIsNone(self.run_handoff())
        self.assertEqual(self.notes,[])
        self.read=read
        self.write=lambda b,n,target,fence:None
        with self.assertRaisesRegex(Refused,"status awaits native readback"):
            self.run_handoff()
        self.assertEqual(self.store.state["planLimitHandoffs"]["5"]["status"],"comment-confirmed")
