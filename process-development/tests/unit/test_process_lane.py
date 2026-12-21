"""A step the process owns runs in its own lane, nearest the merge first, and a Task at it takes no seat until its
completion check of the published head says a team is owed."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import director, foresee, seat_yield, task_publication as tp

NEW, OLD = "a" * 40, "9" * 40


def task(stage="verify-task-completion", check=None, **extra):
    return dict(dict(stage=stage, slotEpoch=3, slotWait=100, active=None, publication=dict(pr=706, head=NEW),
                     completionCheck=check), **extra)


def world(**tasks):
    return dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={}, issueTeams={}, actions={},
                tasks={str(key): value for key, value in tasks.items()})


def line(state):
    return director.seat_line(state, 1000)


YIELD = dict(slotYielded=100, seatYields=[dict(kind="process", mark="old", at=100, reason="r")])


class SeatTests(unittest.TestCase):
    def test_a_check_missing_or_of_an_older_head_is_the_process_to_measure_and_takes_no_seat(self):
        # #601 (a check of an older head), #481 and #760 (no check yet)
        for label, check in (("older head", dict(head=OLD, next="complete", pr=706, status="Complete")),
                             ("no check", None), ("empty check", {})):
            with self.subTest(label):
                state = world(**{"601": task(check=check, **YIELD)})
                self.assertIn("measures the completion of PR #706 on aaaaaaaaaaaa", seat_yield.gates_measured(state, 601))
                self.assertEqual(line(state), [])
                standing = foresee.standing(state, 601, 1000, None)
                self.assertEqual(standing[0], "process")
                self.assertNotIn("team slot", standing[1])

    def test_the_check_that_says_a_team_is_owed_queues_the_task_ahead_of_unpublished_work(self):
        # #433's shape: its check of the published head asks for the security review
        state = world(**{"433": task(check=dict(head=NEW, next="review-task-security", pr=706), slotWait=200, **YIELD),
                         "9": task("development", slotWait=200, correction="c")})
        self.assertIsNone(seat_yield.gates_measured(state, 433))
        self.assertEqual(foresee.standing(state, 433, 1000, None), ("queued", "position 1 of 2 in the slot queue"))
        self.assertEqual(foresee.standing(state, 9, 1000, None), ("queued", "position 2 of 2 in the slot queue"))


class LaneTests(unittest.TestCase):
    def setUp(self):
        from test_effects import MemoryStore
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = scratch.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r", tasks={})
        self.cfg = dict(machine="m", witness=self.dir + "/head", worktree=self.dir, targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp, "link_task"), patch.object(tp, "check_iteration")):
            p.start()
            self.addCleanup(p.stop)

    def served(self, lane):
        seen = []
        job = tp.TaskPublication(self.cfg, self.store, lambda: True, lane=lane)
        self.addCleanup(job.close)
        with patch.object(job, "_changes", side_effect=lambda turn: seen.append(turn.key)), \
                patch.object(job, "_follow_up") as follow, patch.object(job, "_host_refusal"):
            job.advance()
        return seen, follow.called

    def test_the_process_lane_serves_the_nearest_to_the_merge_first_and_leaves_starts_to_the_main_lane(self):
        self.store.state["tasks"] = {"3": dict(stage="publish-task-pr", active=None),
                                     "5": dict(stage="verify-task-completion", active=None),
                                     "7": dict(stage="development", active=None, launchAdmission=dict(requiresStart=True),
                                               approvedPlan="p", started={}),
                                     "8": dict(stage="verify-task-completion", active=None)}
        self.assertEqual(self.served("steps"), (["5", "8", "3"], False))
        main, followed = self.served("main")
        self.assertEqual(main, ["7"])
        self.assertTrue(followed)
