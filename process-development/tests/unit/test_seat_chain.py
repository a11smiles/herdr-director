"""A queued Task that holds up others takes a free seat first (inside its iteration and after the train corrections):
Task #345 of project glory held #794, #826, #792, #346, #347 and #818 for two days while Tasks nothing waits on held the seats."""
import random
import re
import unittest

from unittest.mock import patch

from kit.runtime import director, foresee, seat_chain

SOON = "2026-11-30"


def parked(*blockers, **more):
    return dict(dict(stage="owner-decision", ownerDecision=dict(waitsOnTasks=list(blockers), stage="plan", resume="plan"),
                     answerBlockers=list(blockers), iterationStart=SOON), **more)


def queued(since, **more):
    return dict(dict(stage="development", active=None, slotWait=since, iterationStart=SOON), **more)


def glory(**extra):
    """The live shape: #345 is queued behind older queued Tasks nothing waits on; #794 and #826 wait for #345 (the files
    its work writes), #792 for #826, #346 for #792, #793 (delivered) and #794, #347 for #346, #818 for all three."""
    tasks = {"345": queued(900), "366": queued(100), "483": queued(200), "433": queued(300),
             "794": parked(345), "826": parked(345), "792": parked(826), "346": parked(792, 793, 794),
             "347": parked(346), "818": parked(345, 346, 347)}
    return dict(project="o/r", epoch=1, tasks=tasks, migrationInventory={}, landedTasks={"793": {}}, actions={}, issueTeams={},
                slotLent={}, **extra)


def line(state):
    """The queued Tasks in the order the control panel numbers them (position N of M)."""
    rows = [row for row in foresee.waiting(state, 5000) if row["place"] == "queued"]
    return [row["issue"] for row in sorted(rows, key=lambda row: int(re.search(r"position (\d+)", row["reason"]).group(1)))]


class SeatChainTests(unittest.TestCase):
    def test_a_chain_is_counted_through_every_wait_and_a_delivered_blocker_counts_for_nothing(self):
        counts = seat_chain.held_up(glory())
        self.assertEqual(counts[345], 6)
        self.assertEqual((counts[826], counts[794], counts[346], counts[347]), (4, 3, 2, 1))
        self.assertNotIn(793, counts)
        self.assertNotIn(366, counts)

    def test_the_queue_is_first_in_first_out_and_says_who_waits_on_each(self):
        state = glory()
        self.assertEqual(line(state), [366, 483, 433, 345])
        with patch.object(foresee, "seats_taken", return_value=3):
            rows = {row["issue"]: row for row in foresee.waiting(state, 5000, 3)}
        self.assertIn("position 4: 6 Tasks wait on it", rows[345]["reason"])
        self.assertNotIn("wait on it", rows[366]["reason"])

    def test_the_train_corrections_stay_first_and_an_earlier_iteration_stays_ahead_of_the_rest(self):
        state = glory()
        state["tasks"]["433"]["publication"] = dict(pr=7)
        state["tasks"]["483"]["iterationStart"] = "2026-11-01"
        with patch("kit.runtime.review_threads.recorded", lambda s, pr: [dict(train=True)] if pr == 7 else []):
            self.assertEqual(line(state), [433, 483, 366, 345])

    def test_a_cycle_ends_and_counts_each_waiter_once(self):
        state = glory()
        state["tasks"]["345"] = queued(900, **{"ownerDecision": dict(waitsOnTasks=[818], stage="plan")})
        counts = seat_chain.held_up(state)
        self.assertEqual(counts[345], 6)
        self.assertEqual(counts[818], 6)

    def test_the_order_is_total_and_the_iteration_dominates_for_any_chains(self):
        rng = random.Random(7)
        for _ in range(60):
            n = 12
            tasks = {str(i): queued(rng.randrange(1000), iterationStart=rng.choice(["2026-11-01", SOON, "2026-12-14"]))
                     for i in range(1, n + 1)}
            for i in range(1, n + 1):
                if rng.random() < 0.5:
                    tasks["%d" % (100 + i)] = parked(*rng.sample(range(1, n + 1), rng.randrange(1, 4)), iterationStart=SOON)
            state = dict(project="o/r", epoch=1, tasks=tasks, migrationInventory={}, landedTasks={}, actions={}, issueTeams={}, slotLent={})
            held = seat_chain.held_up(state)
            keys = [director.seat_order(state, row, held) for row in director.slot_rows(state)]
            self.assertEqual(len(set(keys)), len(keys))
            order = line(state)
            starts = [tasks[str(n)]["iterationStart"] for n in order]
            self.assertEqual(starts, sorted(starts))
            self.assertEqual(sorted(order), sorted(int(k) for k, t in tasks.items() if t.get("slotWait")))


class LeadlessTests(unittest.TestCase):
    def shape(self):
        """13:45Z: #366 and #483 have leads open, #433 (back at development by its gate decision) is registered with no lead
        and writes the files #366 writes, #345 is queued and six Tasks wait on it."""
        state = glory()
        lead = lambda key, issue: dict(id=key, issue=issue, stage="issue-team", epoch=1, status="acknowledged", terminal="t" + key)
        files = lambda *names: dict(launchAdmission=dict(writeFiles=list(names)))
        for key in ("366", "483"):
            state["tasks"][key] = dict(stage="conformance", active=None, slotEpoch=1, iterationStart=SOON, **files("a.html"))
        state["tasks"]["366"]["launchAdmission"] = dict(writeFiles=["x.html"])
        state["tasks"]["433"] = dict(stage="development", active=None, slotEpoch=1, iterationStart=SOON, **files("x.html"))
        state["actions"] = dict(a=lead("a", 366), b=lead("b", 483),
                                old=dict(id="old", issue=433, stage="issue-team", epoch=1, status="settled", disposition="interrupted"))
        state["issueTeams"] = {"366": "a", "483": "b", "433": "old"}
        # #366 writes x.html now: a claim holds files against another Task only while a turn of its own writes them.
        state["actions"]["dev366"] = dict(id="dev366", issue=366, stage="development", epoch=1, status="sent")
        return state

    def test_a_registered_task_with_no_lead_that_waits_for_files_holds_no_seat_and_the_chain_task_takes_it(self):
        state = self.shape()
        self.assertEqual(foresee.seats_taken(state), 2)
        rows = {row["issue"]: row for row in foresee.waiting(state, 5000, 3)}
        self.assertEqual(rows[345]["place"], "queued")
        self.assertEqual(rows[433]["who"], "Task #366")


def claimed(state, key, files, first, writing=False, **more):
    """A started Task with its recorded claim and the time its first turn was reserved; `writing` leaves that turn out."""
    state["tasks"][str(key)] = dict(dict(stage="development", active=None, iterationStart=SOON, launchAdmission=dict(writeFiles=files)), **more)
    state["actions"]["t%s" % key] = dict(id="t%s" % key, issue=key, stage="development", status="sent" if writing else "settled", reservedAt=first)


class ClaimOrderTests(unittest.TestCase):
    def live(self):
        """Task #345 (started first) is queued; #794 and #826, started later, write files it writes and are queued too; the
        rest of the chain is parked; three older Tasks nothing waits on are queued. Nobody holds #345's files now."""
        state = glory()
        state["actions"] = {}
        claimed(state, 345, ["site.js", "features.html", "_base.scss"], 10, slotWait=900)
        claimed(state, 794, ["_base.scss", "athletes.html"], 20, slotWait=500)
        claimed(state, 826, ["features.html", "main.scss"], 30, slotWait=400)
        for key in (792, 346, 347):
            # Every Task of the chain waits on #345 itself: it is the one they wait for, so it claims the files first.
            state["tasks"][str(key)] = parked(345)
        state["tasks"]["794"]["slotWait"], state["tasks"]["826"]["slotWait"] = 500, 400
        for key in ("794", "826"):
            state["tasks"][key].pop("ownerDecision", None)
        state["tasks"]["818"] = dict(parked(345), stage="owner-decision")
        return state

    def test_a_task_that_started_first_is_waited_on_by_the_later_claimants_of_its_files_only_while_it_writes_them(self):
        state = self.live()
        counts = seat_chain.held_up(state)
        self.assertEqual(counts[345], 4)   # the parked chain only: queued for a seat, it writes nothing and nobody waits for its files
        self.assertIn(345, line(state))

    def test_a_later_claimant_waits_in_the_line_for_a_seat_and_not_for_the_files_of_an_earlier_claimant_that_is_queued(self):
        state = self.live()
        with patch.object(foresee, "seats_taken", return_value=3):
            rows = {row["issue"]: row for row in foresee.waiting(state, 5000, 3)}
        self.assertEqual((rows[345]["place"], rows[794]["place"], rows[826]["place"]), ("queued", "queued", "queued"))
        self.assertIn(794, line(state))
        self.assertIn(826, line(state))


class LaterClaimantTests(unittest.TestCase):
    def live(self, first_stage):
        """Task #367 (development, queued since 1797855568) claims files Task #366 claimed first; #366 is queued at
        `first_stage` since 1797864828."""
        state = dict(project="o/r", epoch=1, tasks={}, migrationInventory={}, landedTasks={}, actions={}, issueTeams={}, slotLent={})
        claimed(state, 366, ["ci.yml", "package.json"], 10, writing=(first_stage == "development"), stage=first_stage, slotWait=1797864828)
        claimed(state, 367, ["package.json", "ios.sh"], 20, slotWait=1797855568)
        return state

    def view(self, state, now=1797865000 + 3600):
        from kit.runtime import wait_faults
        with patch.object(foresee, "seats_taken", return_value=3):
            rows = {row["issue"]: row for row in foresee.waiting(state, now, 3)}
        return rows, [f for f in wait_faults.faults(state, list(rows.values()), now, 3) if f["issue"] == 367]

    def test_a_task_whose_work_is_published_holds_no_later_claimant_back(self):
        state = self.live("verify-task-completion")
        self.assertNotIn(367, seat_chain.claim_edges(state))
        self.assertEqual(self.view(state)[0][367]["place"], "queued")

    def test_an_earlier_claimant_that_writes_goes_first_and_the_later_one_reads_true_without_a_fault(self):
        state = self.live("development")
        rows, faults = self.view(state)
        self.assertEqual((rows[367]["place"], rows[367]["who"]), ("claimant-wait", "Task #366"))
        self.assertIn("waits for Task #366, which claimed the same files first", rows[367]["reason"])
        self.assertEqual(faults, [])
        self.assertEqual(rows[366]["place"], "queued")


class FakeStore:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 1, self.state

    def append(self, tip, state):
        self.state = state


class ReleaseTests(LeadlessTests):
    def test_a_leadless_task_is_queued_in_the_pass_that_sees_it_and_stays_queued_when_the_files_are_released(self):
        from types import SimpleNamespace
        state = self.shape()
        channel = SimpleNamespace(store=FakeStore(state))
        self.assertEqual(seat_chain.queue_leadless(channel, lambda: 777), ["433"])
        self.assertEqual(state["tasks"]["433"]["slotWait"], 777)
        self.assertEqual(seat_chain.queue_leadless(channel, lambda: 888), [])
        del state["tasks"]["366"]["launchAdmission"]
        with patch.object(foresee, "seats_taken", return_value=2):
            rows = {row["issue"]: row for row in foresee.waiting(state, 5000, 3)}
        self.assertEqual(rows[433]["place"], "queued")
        self.assertEqual(foresee.seats_taken(state), 2)


if __name__ == "__main__":
    unittest.main()
