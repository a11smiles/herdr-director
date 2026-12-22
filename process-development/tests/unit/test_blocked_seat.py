"""A Task that waits on another open Task never holds a seat (Task #433 of project glory took a seat and the files that Task #488,
which Task #480 waits on, had to have first: its developer could not work and the Task was parked for the Governor)."""
import copy
import random
import unittest
from unittest.mock import patch

from kit.runtime import admission, blocked_seat, director, foresee, review_wait, seat_chain, wait_faults
from kit.runtime.admission import FilesHeld

SOON = "2026-11-30"
FILES = ["infra/README.md", "infra/main.tf", "infra/modules/data/outputs.tf"]


def task(stage="development", files=(), **more):
    return dict(dict(stage=stage, active=None, iterationStart=SOON, slotEpoch=1, launchAdmission=dict(writeFiles=list(files))), **more)


def live():
    """The journal of 19:47Z: #433 (started first) and #488 write the same files; #480 waits on #488; #433 holds a free seat
    with its lead; #488 is interrupted at recover-development; #483 waits for its seat."""
    state = dict(project="o/r", epoch=1, tasks={}, migrationInventory={}, landedTasks={}, actions={}, issueTeams={}, slotLent={},
                 fileWaits={}, stages={})
    state["tasks"]["433"] = task(files=FILES, publication=dict(pr=700, head="h433"))
    state["tasks"]["488"] = task("recover-development", files=FILES + ["infra/modules/data/sql.tf"], publication=dict(pr=888, head="h488"))
    state["tasks"]["483"] = task(files=["infra/outputs.tf"], slotWait=100)
    state["tasks"]["480"] = dict(stage="owner-decision", iterationStart=SOON, ownerDecision=dict(waitsOnTasks=[488], stage="development", resume="development"),
                                 answerBlockers=[488])
    for number, first in ((433, 10), (488, 20)):
        # a claim holds files only while a turn of its Task writes: #488's recovery turn is out, #433's is settled
        state["actions"]["a%d" % number] = dict(id="a%d" % number, issue=number, stage="development", reservedAt=first,
                                                status="sent" if number == 488 else "settled")
    return state


def queued_line(state, now):
    return director.launchable_queue(state, None, now)


def take_seat(state, occupied, cap, issue):
    """The seat a lead is launched into: the broker's capacity check (which counts the occupied seats itself)."""
    from kit.runtime import broker
    return broker.require_capacity(state, lambda: (cap, set(occupied)), issue)


def files_for(state, issue):
    """The refusal the dispatch of this Task's development meets for its files, or None."""
    from kit.runtime.admission import overlap_holder
    holder = overlap_holder(state, issue)
    if holder:
        raise FilesHeld("write scope overlaps task #%d" % holder, [])


def seat(state, number, status="acknowledged"):
    state["actions"]["lead%d" % number] = dict(id="lead%d" % number, issue=number, stage="issue-team", status=status, epoch=1)
    state["issueTeams"][str(number)] = "lead%d" % number


class OrderTests(unittest.TestCase):
    def test_the_task_that_others_wait_on_claims_the_files_first_whoever_started_first(self):
        state = live()
        self.assertEqual(seat_chain.waiting(state), {433: {488}, 480: {488}})

    def test_the_task_that_waits_for_a_blocker_is_neither_queued_nor_seated_and_the_free_seat_goes_to_the_blocker(self):
        state = live()
        state["tasks"]["433"]["slotWait"] = 50
        with patch.object(director, "queue_rank", lambda st, issue: 0 if issue == 433 else 1):
            queue = queued_line(state, 1000)
        self.assertEqual(queue, [488, 483])
        from kit.runtime.broker import CapacityFull
        with self.assertRaises(CapacityFull) as refused:
            take_seat(state, set(), 3, 433)
        self.assertIn("waits for Task #488", str(refused.exception))
        take_seat(state, set(), 3, 488)

    def test_only_blocked_tasks_waiting_leave_the_seat_to_new_work(self):
        state = live()
        del state["tasks"]["488"], state["tasks"]["483"]
        state["tasks"]["433"]["slotWait"] = 50
        state["tasks"]["433"]["ownerDecision"] = dict(waitsOnTasks=[488], stage="development", resume="development")
        state["tasks"]["488"] = task("development", files=FILES, active="turn")
        self.assertEqual(queued_line(state, 1000), [])

    def test_a_ring_of_waits_is_broken_once_and_one_of_the_tasks_stays_launchable(self):
        state = live()
        state["tasks"]["488"]["ownerDecision"] = dict(waitsOnTasks=[433], stage="development", resume="development")
        state["tasks"]["488"]["stage"] = "owner-decision"
        graph = seat_chain.edges(state)
        self.assertFalse(seat_chain.reaches(seat_chain.waiting(state), 488, 488))
        said = []
        blocked_seat.SAID.clear()
        state["slotLent"] = {"433": dict(reason="blockers not merged: #488")}
        blocked_seat.said_rings(state, said.append)
        blocked_seat.said_rings(state, said.append)
        self.assertEqual(len(said), 1, (graph, said))
        self.assertTrue(any(not seat_chain.waiting(state).get(n) for n in (433, 488)))


class ClaimTests(unittest.TestCase):
    def test_the_dependent_dispatch_is_never_sent_while_its_blocker_still_needs_the_files(self):
        state = live()
        for number in (433, 488):
            seat(state, number)
        with self.assertRaises(FilesHeld) as held:
            files_for(state, 433)
        self.assertIn("overlaps task #488", str(held.exception))
        state["tasks"]["488"]["slotWait"] = 5      # the blocker has no seat yet and its claim is released: still not free
        with self.assertRaises(FilesHeld):
            files_for(state, 433)

    def test_two_waiting_dispatches_never_each_wait_on_the_other_and_the_blocker_goes_first(self):
        state = live()
        for number in (433, 488):
            seat(state, number)
            state["fileWaits"][str(number)] = dict(lead="lead%d" % number, role="developer", files=FILES, since=100 + number)
        self.assertLess(admission.line_key(state, 488), admission.line_key(state, 433))
        self.assertTrue(admission.behind_by_order(state, 433, 488))
        files_for(state, 488)
        with self.assertRaises(FilesHeld):
            files_for(state, 433)
        self.assertEqual(admission.wait_cycles(state), [])


class SeatedTests(unittest.TestCase):
    def test_a_seated_lead_whose_task_cannot_work_gives_the_seat_back_at_once_with_no_turn_spent(self):
        state = live()
        seat(state, 433)
        state["fileWaits"]["433"] = dict(lead="lead433", role="developer", files=FILES, since=1)
        self.assertTrue(blocked_seat.holds_seat(state, "433", state["tasks"]["433"]))
        said = []
        def write(store, snapshot, enabled, key, task, change):
            change(store.state, store.state["tasks"][key])
            return True
        store = type("S", (), {"state": state})
        self.assertTrue(review_wait.sweep(store, copy.deepcopy(state), lambda: True, write=write, clock=lambda: 200, out=said.append))
        self.assertEqual(state["actions"]["lead433"]["disposition"], review_wait.STOOD_DOWN)
        self.assertNotIn("433", state["fileWaits"])
        self.assertEqual([row["id"] for row in state["actions"].values() if row["issue"] == 433 and row["status"] != "settled"], [])
        self.assertTrue(any("#433 waits for Task #488" in line for line in said), said)
        # the next pass queues it behind its blocker; the queue holds it back and the foresee row names the wait
        review_wait.sweep(store, copy.deepcopy(state), lambda: True, write=write, clock=lambda: 201, out=said.append)
        self.assertTrue(state["tasks"]["433"].get("slotWait"))
        self.assertNotIn(433, queued_line(state, 1000))
        row = next(row for row in foresee.waiting(state, 1000, 3) if row["issue"] == 433)
        self.assertEqual((row["place"], row["who"]), ("claimant-wait", "Task #488"))
        # and it resumes by itself: once #488 is delivered it is launchable again
        state["landedTasks"]["488"] = {}
        self.assertIn(433, queued_line(state, 1000))

    def test_a_seat_that_stays_held_by_a_blocked_task_is_a_fault_after_one_pass(self):
        state = live()
        seat(state, 433)
        self.assertEqual(wait_faults.seat_faults(state, 1000, {}), [])
        self.assertEqual(wait_faults.seat_faults(state, 1000, {"blocked|433": 1000 - 30}), [])
        found = wait_faults.seat_faults(state, 1000, {"blocked|433": 1000 - 120})
        self.assertEqual(len(found), 1)
        self.assertIn("seat held by a Task that cannot work: Task #433 waits for Task #488", found[0]["text"])
        state["tasks"]["433"]["active"] = "turn"
        self.assertEqual(wait_faults.seat_faults(state, 1000, {"blocked|433": 1}), [])


class ParkTests(unittest.TestCase):
    def parked(self):
        state = live()
        state["tasks"]["433"].update(stage="owner-decision", ownerDecision=dict(
            governor="stop", receipt="r1", resume="development", stage="development",
            stopped="the development worker referred it without delivering a change", reason="the development worker referred it without delivering a change, and the Governor decides how it goes on"))
        return state

    def test_a_referral_made_while_a_blocker_held_the_files_is_lifted_once_and_the_task_waits_for_it(self):
        state = self.parked()
        with patch("kit.runtime.owner_stop.recall_team", lambda *args: None):
            said = blocked_seat.lift(state, 433, state["tasks"]["433"], 500)
        self.assertIn("#488", said)
        record = state["tasks"]["433"]
        self.assertEqual((record["stage"], record.get("ownerDecision"), record["slotWait"], record["blockedLift"]), ("development", None, 500, "r1"))
        self.assertNotIn(433, queued_line(state, 1000))
        self.assertEqual(seat_chain.waiting(state)[433], {488})

    def test_a_referral_with_no_blocker_or_a_lift_already_made_is_left_to_the_governor(self):
        state = self.parked()
        state["landedTasks"]["488"] = {}
        self.assertIsNone(blocked_seat.lift(state, 433, state["tasks"]["433"], 500))
        state = self.parked()
        state["tasks"]["433"]["blockedLift"] = "r1"
        self.assertIsNone(blocked_seat.lift(state, 433, state["tasks"]["433"], 500))
        state = self.parked()
        state["tasks"]["433"]["ownerDecision"]["stopped"] = "the development turn budget is used up"
        state["tasks"]["433"]["ownerDecision"]["reason"] = "the development turn budget is used up"
        self.assertIsNone(blocked_seat.lift(state, 433, state["tasks"]["433"], 500))


class PropertyTests(unittest.TestCase):
    def graph(self, rng):
        state = dict(project="o/r", epoch=1, tasks={}, migrationInventory={}, landedTasks={}, actions={}, issueTeams={}, slotLent={}, fileWaits={}, stages={})
        count = rng.randint(2, 7)
        pool = ["a", "b", "c", "d"]
        for number in range(1, count + 1):
            files = rng.sample(pool, rng.randint(0, 2))
            blockers = [n for n in range(1, count + 1) if n != number and rng.random() < 0.2]
            if blockers and rng.random() < 0.5:
                state["tasks"][str(number)] = dict(stage="owner-decision", iterationStart=SOON, ownerDecision=dict(waitsOnTasks=blockers, stage="development", resume="development"), answerBlockers=blockers)
            else:
                state["tasks"][str(number)] = task(files=files, slotWait=rng.randint(1, 50) if rng.random() < 0.7 else None)
                state["actions"]["a%d" % number] = dict(id="a%d" % number, issue=number, stage="development", status="settled", reservedAt=rng.randint(1, 30))
        for number in rng.sample(range(1, count + 1), rng.randint(0, count // 2)):
            state["landedTasks"][str(number)] = {}
        return state

    def test_no_seat_goes_to_a_blocked_task_and_a_free_seat_never_waits_while_a_launchable_task_does(self):
        from kit.runtime.broker import CapacityFull
        rng = random.Random(7)
        for _ in range(300):
            state = self.graph(rng)
            waits = seat_chain.waiting(state)
            queue = queued_line(state, 1000)
            for number in queue:
                self.assertFalse(waits.get(number), (state, queue))
            for key, record in state["tasks"].items():
                if record.get("slotWait") and key not in state["landedTasks"] and record.get("stage") == "development":
                    number = int(key)
                    if waits.get(number):
                        with self.assertRaises(CapacityFull):
                            take_seat(state, set(), 3, number)
                    else:
                        self.assertIn(number, queue)
            blocked = {n for n, found in waits.items() if found}
            launchable = [int(k) for k, r in state["tasks"].items() if r.get("slotWait") and k not in state["landedTasks"]
                          and r["stage"] == "development" and int(k) not in blocked]
            if launchable and queue == []:
                self.fail((state, launchable))
            # every ring is broken: some Task of the open graph is launchable
            open_graph = {w: {b for b in found} for w, found in waits.items() if found}
            for waiter in open_graph:
                self.assertFalse(seat_chain.reaches(waits, waiter, waiter))


HEADER = ["apps/site/src/js/site.js", "apps/site/src/partials/header.html", "apps/site/src/scss/_header.scss"]


def chain():
    """Task #793 is complete with its pull request open (not merged); #345 (published as PR #836, returned to development) is parked
    for the Governor; #794 (development, no head yet) was started later; all three rewrite the site header."""
    state = dict(project="o/r", epoch=1, tasks={}, migrationInventory={}, landedTasks={}, actions={}, issueTeams={}, slotLent={},
                 fileWaits={}, stages={})
    state["tasks"]["793"] = task("complete", files=HEADER, publication=dict(pr=830, head="h793"))
    state["tasks"]["345"] = task(files=HEADER, publication=dict(pr=836, head="h345"), slotWait=300, slotResumed=True)
    state["tasks"]["794"] = task(files=HEADER[:2] + ["apps/site/src/scss/_tokens.scss"], slotWait=100)
    for number, first in ((793, 1), (345, 10), (794, 20)):
        state["actions"]["a%d" % number] = dict(id="a%d" % number, issue=number, stage="development", status="settled", reservedAt=first)
    return state


class ChainTests(unittest.TestCase):
    def test_a_later_task_waits_for_the_files_of_an_earlier_task_only_while_that_task_writes_them(self):
        state = chain()
        # #793 is complete with its pull request open and #345 is queued for a seat: neither writes, so neither holds the files
        self.assertEqual(seat_chain.waiting(state), {})
        self.assertEqual(queued_line(state, 1000), [794, 345])
        state["actions"]["a345"]["status"] = "sent"
        self.assertEqual(seat_chain.waiting(state), {794: {345}})
        self.assertEqual(queued_line(state, 1000), [345])
        state["actions"]["a345"]["status"] = "settled"
        self.assertEqual(seat_chain.waiting(state), {})

    def test_the_task_parked_for_the_governor_holds_the_files_only_while_a_turn_of_its_own_writes_and_the_later_one_waits(self):
        state = chain()
        state["landedTasks"]["793"] = {}
        state["tasks"]["345"].update(stage="owner-decision", ownerDecision=dict(governor="stop", resume="development", stage="development"), slotWait=None)
        self.assertEqual(seat_chain.waiting(state), {})   # parked, it writes nothing: it holds no file
        files_for(state, 794)
        state["actions"]["a345"]["status"] = "sent"   # its turn is out: it holds the files and the later one waits
        self.assertEqual(seat_chain.waiting(state), {794: {345}})
        with self.assertRaises(FilesHeld) as held:
            files_for(state, 794)
        self.assertIn("overlaps task #345", str(held.exception))
        self.assertEqual(queued_line(state, 1000), [])
        state["actions"]["a345"]["status"] = "settled"
        # a Task parked for its owner's answer holds nothing
        state["tasks"]["345"]["ownerDecision"] = dict(waitsOn=[9], resume="development", stage="development")
        self.assertEqual(seat_chain.waiting(state), {})
        self.assertEqual(queued_line(state, 1000), [794])

    def test_seat_order_and_claim_order_put_the_published_task_before_the_one_without_a_head(self):
        state = chain()
        state["landedTasks"]["793"] = {}
        self.assertLess(seat_chain.precedence(state, 345), seat_chain.precedence(state, 794))
        self.assertEqual(seat_chain.goes_first(state, 345, 794), (True, True))
        self.assertLess(admission.line_key(state, 345), admission.line_key(state, 794))
        rows = sorted(((director.wait_order(state["tasks"][str(n)], state["tasks"][str(n)]["slotWait"], n), n) for n in (345, 794)),
                      key=lambda row: director.seat_order(state, row))
        self.assertEqual([n for _, n in rows], [794, 345])  # first in, first out


def worked(state, key, turns=0, rulings=0, leads=0, approved_at=None):
    state["tasks"][str(key)].update(governorRulings=[dict(at=100 + n, stage="stop", case="c/%d" % n) for n in range(rulings)])
    for n in range(turns):
        state["actions"]["t%d" % n] = dict(id="t%d" % n, issue=key, stage="development", status="settled", reservedAt=100 + n)
    for n in range(leads):
        state["actions"]["l%d" % n] = dict(id="l%d" % n, issue=key, stage="issue-team", status="settled", reservedAt=100 + n)
    if approved_at:
        state["actions"]["ok"] = dict(id="ok", issue=key, stage="qa", status="settled", disposition="approved", settledAt=approved_at)


class BrakeTests(unittest.TestCase):
    def test_a_task_whose_turns_rulings_or_lead_restarts_repeat_past_the_bound_is_braked_with_the_cause_in_words(self):
        from kit.runtime import spend_brake
        for kind, args in (("worker turns", dict(turns=40)), ("Governor rulings", dict(rulings=12)), ("lead restarts", dict(leads=15))):
            state = chain()
            worked(state, 345, **args)
            found = spend_brake.cause(state, "345")
            self.assertIn(kind, found)
            self.assertIn("at development on head h345", found)
        state = chain()
        worked(state, 345, turns=38, rulings=11, leads=14)
        self.assertIsNone(spend_brake.cause(state, "345"))

    def test_a_turn_that_delivered_an_approved_head_resets_the_count_and_a_turn_out_is_never_braked(self):
        from kit.runtime import spend_brake
        state = chain()
        worked(state, 345, turns=50, rulings=20, leads=30, approved_at=1000)
        self.assertEqual(spend_brake.spent(state, "345"), dict(turns=0, rulings=0, leads=0))
        self.assertIsNone(spend_brake.cause(state, "345"))
        state = chain()
        worked(state, 345, turns=50)
        self.assertTrue(spend_brake.holds(state, "345", state["tasks"]["345"]))
        state["actions"]["out"] = dict(id="out", issue=345, stage="development", status="acknowledged", reservedAt=500)
        self.assertFalse(spend_brake.holds(state, "345", state["tasks"]["345"]))

    def test_the_sweep_parks_it_as_a_process_defect_stands_the_lead_down_says_it_once_and_a_further_half_bound_is_needed_to_brake_again(self):
        from kit.runtime import spend_brake
        state = chain()
        state["landedTasks"]["793"] = {}
        worked(state, 345, turns=45, rulings=2)
        seat(state, 345)
        state["tasks"]["345"]["slotWait"] = None
        said = []
        def write(store, snapshot, enabled, key, task, change):
            change(store.state, store.state["tasks"][key])
            return True
        store = type("S", (), {"state": state})
        review_wait.sweep(store, copy.deepcopy(state), lambda: True, write=write, clock=lambda: 900, out=said.append)
        self.assertEqual(state["tasks"]["345"]["stage"], "owner-decision")
        own = state["tasks"]["345"]["ownerDecision"]
        self.assertTrue(own["defect"] and own["process"] and not own["ask"])
        self.assertIn("worker turns since its last approved turn", own["reason"])
        self.assertEqual(state["actions"]["lead345"]["disposition"], "owner-decision")
        self.assertEqual(len([line for line in said if "braked" in line]), 1)
        review_wait.sweep(store, copy.deepcopy(state), lambda: True, write=write, clock=lambda: 901, out=said.append)
        self.assertEqual(len([line for line in said if "braked" in line]), 1)
        # resumed by a release: braked again only after a further half bound
        state["tasks"]["345"].update(stage="development", ownerDecision=None)
        self.assertIsNone(spend_brake.cause(state, "345"))
        worked(state, 345, turns=45 + 20)
        self.assertIn("worker turns", spend_brake.cause(state, "345") or "")


class NearestToMergeTests(unittest.TestCase):
    def live(self):
        """20:53Z: #345 (PR #836 published, owes a base-conflict resolution) and #794 (no head) develop the header files; #792, which has
        not developed anything, is parked on #826 and #346 waits on it; #793 is complete with its pull request open."""
        state = chain()
        state["tasks"]["792"] = dict(stage="owner-decision", iterationStart=SOON, launchAdmission=dict(writeFiles=HEADER),
                                     ownerDecision=dict(waitsOnTasks=[826], stage="development", resume="development"), answerBlockers=[826])
        state["tasks"]["826"] = task("complete", files=["x"], publication=dict(pr=826, head="h826"))
        state["tasks"]["346"] = dict(stage="owner-decision", iterationStart=SOON, ownerDecision=dict(waitsOnTasks=[792], stage="development", resume="development"),
                                     launchAdmission=dict(writeFiles=HEADER))
        state["actions"]["a792"] = dict(id="a792", issue=792, stage="development", status="settled", reservedAt=2)
        state["tasks"]["345"].update(slotResumed=True)
        state["landedTasks"]["793"] = {}
        return state

    def test_a_task_that_cannot_start_holds_no_files_and_having_dependents_is_no_rank(self):
        state = self.live()
        state["actions"]["a345"]["status"] = "sent"   # #345 writes: a claim holds only while a turn writes
        self.assertEqual(seat_chain.waiting(state)[794], {345})
        self.assertNotIn(345, seat_chain.waiting(state))
        self.assertFalse(seat_chain.can_hold(state, 792))
        self.assertTrue(seat_chain.can_hold(state, 345))
        row = next(row for row in foresee.waiting(state, 1000, 3) if row["issue"] == 345)
        self.assertNotEqual(row["place"], "claimant-wait")

    def test_a_blocker_goes_first_only_of_the_two_tasks_it_blocks_and_published_work_goes_before_the_rest(self):
        state = self.live()
        state["tasks"]["792"].update(stage="development", ownerDecision=None, slotWait=5)
        state["tasks"]["826"]["stage"] = "development"
        state["tasks"]["792"]["ownerDecision"] = dict(waitsOnTasks=[826], stage="development", resume="development")
        self.assertEqual(seat_chain.goes_first(state, 826, 792), (True, True))
        self.assertEqual(seat_chain.goes_first(state, 345, 794), (True, True))
        state["tasks"]["361"] = task("complete", files=FILES, publication=dict(pr=1, head="h"))
        self.assertEqual(seat_chain.goes_first(state, 361, 433), (True, True))

    def test_a_claimant_that_has_not_moved_for_half_an_hour_is_said_with_its_own_wait_and_the_files_pass_when_it_cannot_start(self):
        state = self.live()
        state["actions"]["a345"].update(settledAt=100, status="sent")
        state["tasks"]["345"].update(stage="owner-decision", slotWait=None, ownerDecision=dict(governor="stop", stage="development", resume="development"))
        self.assertEqual(seat_chain.stalled_claims(state, 100 + 1900), [(794, 345, 31)])
        self.assertEqual(seat_chain.stalled_claims(state, 100 + 600), [])
        found = wait_faults.claim_faults(state, foresee.waiting(state, 2000, 3), 100 + 1900)
        self.assertEqual(len(found), 1)
        self.assertIn("Task #794 waits for the files of Task #345, which has not moved for 31 min", found[0]["text"])
        state["tasks"]["345"]["ownerDecision"] = dict(waitsOn=[9], stage="development", resume="development")
        state["actions"]["a345"]["status"] = "settled"
        self.assertNotIn(794, seat_chain.waiting(state))
