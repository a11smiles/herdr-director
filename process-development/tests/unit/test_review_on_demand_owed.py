"""Which finished Tasks are owed a delivery review on demand: exactly those the :00/:30 job would take at its next slot, by the
same decision. A Task a Governor ruling released, a Task returned to Complete on a head already reviewed, and an adopted pull
request are owed the moment they are, not at the half hour."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime.review_on_demand import owed_reviews
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import HEAD, complete

RERUNS = 2
BUILD = "o/r/train-build/2026-12-22T06:00:00+00:00"
LATER = "o/r/train-build/2026-12-22T06:30:00+00:00"


def run(state, issue, number, *, head=HEAD, disposition="exhausted", at=100):
    """A delivery review of this head that ended: by default without a verdict, the kind the process runs again."""
    name = f"r{issue}-{number}"
    state["actions"][name] = dict(id=name, issue=issue, stage="delivery-review", head=head, status="settled",
                                  disposition=disposition, settledAt=at + number, cause=f"review/{issue + 100}/{head}")
    state.setdefault("stages", {}).setdefault(f"{issue}/delivery-review", []).append(name)


def left_out(state, slot, issue, head=HEAD, reason="head-moved"):
    state.setdefault("jobs", {})[slot] = dict(job="train-build", excluded=[dict(issue=issue, pr=issue + 100, head=head, reason=reason)])


def adopted(state, issue, head=HEAD):
    pr = issue + 100
    state.setdefault("migrationInventory", {})[str(issue)] = dict(
        pr=pr, head=head, verifyCompletion=True, completionSource="e", evidence="e", completionCheck=dict(next="complete", pr=pr, head=head))


class OwedTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryStore()
        self.db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"), actions={})
        self.db.state.setdefault("tasks", {})
        self.state = self.db.state

    def owed(self):
        return owed_reviews(self.state)

    def made(self, issue):
        self.state["reviewRequests"] = {str(issue): dict(mark=self.owed()[str(issue)], made=True)}

    def test_runs_before_a_governor_ruling_are_not_counted_so_the_released_task_is_owed_its_review(self):
        complete(self.state, 19)
        for number in range(RERUNS + 2):
            run(self.state, 19, number)
        self.assertEqual(self.owed(), {})
        self.state["tasks"]["19"]["governorRulings"] = [dict(stage="stop", choice="resume", at=500)]
        self.assertEqual(list(self.owed()), ["19"])

    def test_a_ruling_that_came_before_the_runs_does_not_release_them(self):
        complete(self.state, 19)
        self.state["tasks"]["19"]["governorRulings"] = [dict(stage="stop", choice="resume", at=1)]
        for number in range(RERUNS + 2):
            run(self.state, 19, number)
        self.assertEqual(self.owed(), {})

    def test_a_task_returned_to_complete_on_the_head_its_last_review_called_ready_is_owed_with_a_mark_of_its_own(self):
        complete(self.state, 19)
        run(self.state, 19, 1, disposition="approved")
        self.assertEqual(self.owed(), {})
        left_out(self.state, BUILD, 19)
        first = self.owed()
        self.assertEqual(list(first), ["19"])
        self.made(19)
        self.assertEqual(self.owed(), {})
        left_out(self.state, LATER, 19)
        second = self.owed()
        self.assertEqual(list(second), ["19"])
        self.assertNotEqual(second["19"], first["19"])

    def test_a_task_left_out_for_a_reason_the_completion_check_alone_clears_is_not_returned_to_its_review(self):
        complete(self.state, 19)
        run(self.state, 19, 1, disposition="approved")
        left_out(self.state, BUILD, 19, reason="security-review-owed")
        self.assertEqual(self.owed(), {})

    def test_an_adopted_pull_request_whose_completion_is_checked_is_owed_its_review(self):
        adopted(self.state, 20)
        self.assertEqual(list(self.owed()), ["20"])
        self.made(20)
        self.assertEqual(self.owed(), {})

    def test_an_adopted_pull_request_whose_completion_is_not_checked_is_not_owed(self):
        adopted(self.state, 20)
        self.state["migrationInventory"]["20"]["completionCheck"] = dict(next="verify", pr=120, head=HEAD)
        self.assertEqual(self.owed(), {})


class ParityTests(unittest.TestCase):
    """The set owed on demand is the set the half-hour job takes: launches a review, runs it again, or publishes the verdict of a
    Task returned to Complete."""
    def worlds(self):
        worlds = []
        def world(build):
            db = MemoryStore()
            db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"), actions={})
            db.state.setdefault("tasks", {})
            build(db.state)
            worlds.append(db.state)
        def fresh(state):
            complete(state, 1)
        def reran(state):
            complete(state, 2)
            for number in range(RERUNS + 2):
                run(state, 2, number)
        def ruled(state):
            reran(state)
            state["tasks"]["2"]["governorRulings"] = [dict(stage="stop", choice="resume", at=500)]
        def first_rerun(state):
            complete(state, 3)
            run(state, 3, 1)
        def reviewed(state):
            complete(state, 4)
            run(state, 4, 1, disposition="approved")
        def returned(state):
            reviewed(state)
            left_out(state, BUILD, 4)
        def adopt(state):
            adopted(state, 5)
        def mixed(state):
            for build in (fresh, ruled, reviewed, returned, adopt, first_rerun):
                build(state)
        for build in (fresh, reran, ruled, first_rerun, reviewed, returned, adopt, mixed):
            world(build)
        return worlds

    def taken(self, state):
        """The Tasks the half-hour job launches or publishes for, through its own continue_prepared."""
        seen = set()
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor"):
            job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), MemoryStore(), lambda: True,
                                  launch=Mock(), publish=Mock())
        job.launch_review = lambda s, slot, jb, row, prepared, key, cause, history: seen.add(str(row["issue"])) or True
        job.publish_verdict = lambda s, slot, jb, row, prepared, key, admitted: seen.add(str(row["issue"])) or True
        job.stop_spent = lambda *args: False
        rows = [(key, entry) for key, entry in {**state["tasks"], **state.get("migrationInventory", {})}.items()]
        for key, entry in rows:
            head = (entry.get("publication") or entry)["head"]
            pr = (entry.get("publication") or entry)["pr"]
            row = dict(issue=int(key), pr=pr, head=head)
            job.continue_prepared(state, "slot", dict(verdicts={}), row, dict(next="review-evidence", pr=pr, head=head, evidence="e"), (None, key))
        return seen

    def reviewed_only(self, state, taken):
        """The half-hour job also publishes again the settled Ready of a Task that was never returned; only a return is owed now."""
        left = {str(row["issue"]) for job in state.get("jobs", {}).values() for row in job.get("excluded", [])}
        return {key for key in taken if state["actions"].get(f"r{key}-1", {}).get("disposition") != "approved" or key in left}

    def test_the_tasks_owed_on_demand_are_the_tasks_the_scheduled_job_takes_in_every_world(self):
        for state in self.worlds():
            self.assertEqual(set(owed_reviews(state)), self.reviewed_only(state, self.taken(state)), sorted(state["tasks"]))


if __name__ == "__main__":
    unittest.main()
