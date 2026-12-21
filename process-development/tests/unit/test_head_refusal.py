"""A queued Task whose lead cannot be launched this pass never holds the free seat from the Task behind it, whatever the
refusal, and an interrupted development with no lead stands in the slot queue."""
import contextlib
import io
import random
import subprocess
import unittest
from unittest.mock import Mock,patch

from kit.runtime import director,head_refusal,seat_chain,task_recovery as tr
from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import NoSeat,Refused
from kit.runtime.issue_team import assign_or_hold,service_lead
from kit.runtime.journal import Conflict
from test_effects import MemoryStore


def live_shape():
    """The live shape of 18:25Z: #769 heads the queue under a Governor stop with its first lead ended (interrupted), #488 was
    interrupted by a crash at recover-development and has no lead, #433 waits for #488's files, #366 and #794 hold seats."""
    lead=dict(id="L769",issue=769,stage="issue-team",epoch=11,status="settled",disposition="interrupted",terminal="t6rz")
    old=dict(id="L488",issue=488,stage="issue-team",epoch=11,status="settled",disposition="interrupted",terminal="t6s4")
    tasks={"769":dict(stage="development",slotWait=100,iterationStart="2026-11-30",slotEpoch=11,scope_evidence="e"),
           "367":dict(stage="development",slotWait=200,iterationStart="2026-11-30",slotEpoch=11,scope_evidence="e"),
           "488":dict(stage="recover-development",active=None,slotEpoch=11,scope_evidence="e",iterationStart="2026-11-30",
                      interruptedWorker="w",slotYielded=50),
           "433":dict(stage="owner-decision",slotEpoch=11,scope_evidence="e",ownerDecision=dict(waitsOnTasks=[488],reason="files")),
           "366":dict(stage="qa",slotEpoch=11,scope_evidence="e"),"794":dict(stage="qa",slotEpoch=11,scope_evidence="e")}
    return dict(project="r",epoch=11,landedTasks={},migrationInventory={},stages={},actions={"L769":lead,"L488":old},
                issueTeams={"769":"L769","488":"L488"},tasks=tasks)


def line(state,now=None,*,hidden=True):
    """The slot queue in order, without the Tasks held back from the free seat unless `hidden` is False."""
    return director.launchable_queue(state,None,now) if hidden else director.slot_queue(state,now or 1e12)


class HeadRefusalTests(unittest.TestCase):
    def setUp(self):
        director.HEADS_REFUSED.clear()
        head_refusal.REASONS.clear()
        self.addCleanup(director.HEADS_REFUSED.clear)
        self.addCleanup(head_refusal.REASONS.clear)

    def test_a_crashed_development_with_no_lead_stands_in_the_slot_queue_by_what_waits_on_it(self):
        state=live_shape()
        self.assertTrue(seat_chain.leadless(state,488))
        queue=line(state,hidden=False)
        self.assertIn(488,queue)
        # #433 waits on #488: it goes ahead of #367, which nothing waits on
        self.assertLess(queue.index(488),queue.index(367))
        # a lead reserved for it takes it out of the queue
        state["actions"]["new"]=dict(id="new",issue=488,stage="issue-team",epoch=11,status="reserved")
        self.assertFalse(seat_chain.leadless(state,488))

    def test_the_refusal_of_the_lead_is_said_with_its_words_and_hides_the_head_from_the_free_seat(self):
        state=live_shape()
        channel=Mock()
        channel.enabled.return_value=True
        channel.assign_team.side_effect=Refused("Task #769 requires restore-readiness-evidence")
        lead=state["actions"]["L769"]
        said=io.StringIO()
        with contextlib.redirect_stderr(said):
            service_lead(channel,state,lead)
        self.assertIn("Refused: Task #769 requires restore-readiness-evidence",said.getvalue())
        self.assertNotIn(769,line(state))
        self.assertIn(769,line(state,hidden=False))
        self.assertIn("requires restore-readiness-evidence",head_refusal.reason(state,769))
        # a refusal that cleared: the Task is counted again once the hold has lapsed
        self.assertIn(769,line(state,head_refusal.time.time()+director.REFUSED_HEAD_HOLD+1))

    def test_every_kind_of_refusal_of_a_lead_hides_the_head_but_a_full_seat_and_a_busy_journal_do_not(self):
        state=live_shape()
        channel=Mock()
        for number,error in enumerate((Refused("a"),LaunchHeld("b"),subprocess.SubprocessError("c"),OSError("d"),KeyError("e"))):
            director.HEADS_REFUSED.clear()
            channel.assign_team.side_effect=error
            with self.subTest(error=type(error).__name__),self.assertRaises(type(error)):
                assign_or_hold(channel,769,state)
            self.assertEqual(list(director.HEADS_REFUSED),[("r",769)])
        for error in (CapacityFull("full"),Conflict("busy"),NoSeat("no step")):
            director.HEADS_REFUSED.clear()
            channel.assign_team.side_effect=error
            with self.subTest(error=type(error).__name__),self.assertRaises(type(error)):
                assign_or_hold(channel,769,state)
            self.assertEqual(director.HEADS_REFUSED,{})
        channel.assign_team.side_effect=None
        channel.assign_team.return_value="lead"
        self.assertEqual(assign_or_hold(channel,769,state),"lead")

    def test_words_and_reason_name_the_refusal_while_it_stands(self):
        self.assertEqual(head_refusal.words(Refused("a  b\n c")),"Refused: a b c")
        self.assertEqual(head_refusal.words(Refused()),"Refused")
        state=live_shape()
        self.assertIsNone(head_refusal.reason(state,769))
        head_refusal.refuse(state,769,LaunchHeld("gate"))
        self.assertEqual(head_refusal.reason(state,769),"LaunchHeld: gate")
        head_refusal.refuse(state,367)
        self.assertEqual(head_refusal.reason(state,367),head_refusal.UNLAUNCHED)

    def test_a_head_offered_the_free_seat_with_no_lead_is_held_back_whatever_the_reason(self):
        state=live_shape()
        channel=Mock()
        channel.broker.capacity.return_value=(3,{366,794})
        # one free seat, the queue is [488, 769, 367 ...]: nobody has a lead
        self.assertEqual(head_refusal.offered(state,{366,794},3),line(state)[:1])
        first=head_refusal.hold_unlaunched(channel,state)
        self.assertEqual(first,[first[0]])
        self.assertNotIn(first[0],line(state))
        # the Task behind it now stands at the seat; a lead reserved for it ends the matter
        second=head_refusal.hold_unlaunched(channel,state)
        self.assertEqual(len(second),1)
        state["actions"]["x"]=dict(id="x",issue=second[0],stage="issue-team",epoch=11,status="reserved")
        self.assertEqual(head_refusal.hold_unlaunched(channel,state),[])
        self.assertTrue(head_refusal.led(state,second[0]))
        channel.broker.capacity.side_effect=OSError("down")
        self.assertEqual(head_refusal.hold_unlaunched(channel,state),[])

    def test_free_seats_are_always_filled_when_any_launchable_task_exists_whatever_refuses_the_others(self):
        # Property: random queues, a random refusal kind on random positions (a raised refusal that is noted, a refusal
        # nobody noted, a launch that returns having launched nothing): after one pass the free seats hold min(free,
        # launchable) leads.
        rng=random.Random(11)
        for round_ in range(120):
            director.HEADS_REFUSED.clear()
            head_refusal.REASONS.clear()
            store=MemoryStore()
            state=store.state
            state.setdefault("tasks",{})
            state.update(project="r",epoch=1,owner=dict(machine="m",terminal="d"),landedTasks={},issueTeams={},migrationInventory={})
            numbers=rng.sample(range(100,160),rng.randint(1,9))
            for position,number in enumerate(numbers):
                state["tasks"][str(number)]=dict(stage=rng.choice(("development","qa","plan")),slotWait=10+position,slotEpoch=1,
                                                 scope_evidence="e",iterationStart="2026-11-30")
            seated=[1,2][:rng.randint(0,2)]
            for number in seated:
                state["tasks"][str(number)]=dict(stage="development",slotEpoch=1,scope_evidence="e",active="t%d"%number)
                state["actions"]["t%d"%number]=dict(id="t%d"%number,issue=number,stage="development",epoch=1,status="launched",terminal="x%d"%number)
            cap=rng.randint(3,4)
            kinds={number:rng.choice(("ok","refused","held","oserror","silent","nothing","journal")) for number in numbers}
            free=cap-len(seated)
            launchable=[n for n in numbers if kinds[n]=="ok"]
            channel=Mock(store=store,cfg=dict(machine="m"))
            state["directorBootstrap"]=dict(epoch=1)
            channel.enabled.return_value=True
            channel.broker.capacity.return_value=(cap,{"x%d"%n for n in seated})
            def launch(_channel,_area,_owner,_epoch,key,row):
                _,live=store.read()
                number=row["issue"]
                if head_refusal.led(live,number):
                    return False
                kind=kinds[number]
                try:
                    director.require_slot(live,director.occupied_issues(live,{"x%d"%n for n in seated}|{n for n in numbers if head_refusal.led(live,n)}),cap,number)
                except CapacityFull:
                    return True
                if kind=="ok":
                    live["actions"]["l%d"%number]=dict(id="l%d"%number,issue=number,stage="issue-team",epoch=1,status="reserved")
                    live["issueTeams"][str(number)]="l%d"%number
                    live["tasks"][str(number)].pop("slotWait",None)
                    store.append(store.tip,live)
                    return True
                if kind=="refused":
                    head_refusal.refuse(live,number,Refused("gate"))
                elif kind=="held":
                    head_refusal.refuse(live,number,LaunchHeld("stop"))
                elif kind=="oserror":
                    head_refusal.refuse(live,number,OSError("read"))
                return kind=="silent"
            pending={str(n):dict(issue=n,next="dispatch",source="s%d"%n) for n in numbers}
            with patch.object(tr,"launch_pending",side_effect=launch),contextlib.redirect_stderr(io.StringIO()):
                _,live=store.read()
                for number in line(live,hidden=False):
                    launch(None,None,None,None,str(number),pending[str(number)])
                tr.serve_behind_refused(channel,None,state["owner"],1,pending,head_refusal.time.time())
            _,after=store.read()
            filled=[n for n in numbers if head_refusal.led(after,n)]
            self.assertEqual(len(filled),min(free,len(launchable)),(numbers,kinds,seated,cap,filled))

    def test_the_wait_reason_of_a_queued_task_names_the_refusal(self):
        from kit.runtime.foresee import standing
        state=live_shape()
        kind,text=standing(state,769,1e12,set())
        self.assertEqual(kind,"queued")
        self.assertNotIn("refused",text)
        head_refusal.refuse(state,769,Refused("Task #769 requires restore-readiness-evidence"))
        kind,text=standing(state,769,head_refusal.time.time(),set())
        self.assertEqual(kind,"queued")
        self.assertIn("requires restore-readiness-evidence",text)
        self.assertIn("takes the free seat",text)


if __name__=="__main__":
    unittest.main()
