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

    def test_the_queue_takes_the_longest_chain_first_and_says_why(self):
        state = glory()
        self.assertEqual(line(state), [345, 366, 483, 433])
        with patch.object(foresee, "seats_taken", return_value=3):
            rows = {row["issue"]: row for row in foresee.waiting(state, 5000, 3)}
        self.assertIn("position 1: 6 Tasks wait on it", rows[345]["reason"])
        self.assertNotIn("wait on it", rows[366]["reason"])

    def test_the_train_corrections_stay_first_and_an_earlier_iteration_stays_ahead_of_a_longer_chain(self):
        state = glory()
        state["tasks"]["433"]["publication"] = dict(pr=7)
        state["tasks"]["483"]["iterationStart"] = "2026-11-01"
        with patch("kit.runtime.review_threads.recorded", lambda s, pr: [dict(train=True)] if pr == 7 else []):
            self.assertEqual(line(state), [433, 483, 345, 366])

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
        return state

    def test_a_registered_task_with_no_lead_that_waits_for_files_holds_no_seat_and_the_chain_task_takes_it(self):
        state = self.shape()
        self.assertEqual(foresee.seats_taken(state), 2)
        rows = {row["issue"]: row for row in foresee.waiting(state, 5000, 3)}
        self.assertEqual(rows[345]["place"], "queued")
        self.assertEqual(rows[433]["who"], "Task #366")


if __name__ == "__main__":
    unittest.main()
