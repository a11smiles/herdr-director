"""A step the process owns runs in its own lane, nearest the merge first, and a Task at it takes no seat until its
completion check of the published head says a team is owed."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import director, foresee, seat_yield, task_publication as tp, task_start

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
                if check:
                    self.assertIn("last recorded measurement is of 999999999999 (complete)", seat_yield.gates_measured(state, 601))
                self.assertEqual(line(state), [])
                standing = foresee.standing(state, 601, 1000, None)
                self.assertEqual(standing[0], "process")
                self.assertNotIn("team slot", standing[1])

    def test_the_check_that_says_a_team_is_owed_queues_the_task_ahead_of_unpublished_work(self):
        # #433's shape: its check of the published head asks for the security review
        state = world(**{"433": task(check=dict(head=NEW, next="review-task-security", pr=706), slotWait=100, **YIELD),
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
                patch.object(job, "_review_comments", side_effect=lambda turn: seen.append(turn.key)), \
                patch.object(job, "_follow_up") as follow, patch.object(job, "_host_refusal"):
            job.advance()
        return seen, follow.called

    def test_each_lane_serves_its_own_tasks_the_nearest_to_the_merge_first_and_only_the_main_lane_follows_up(self):
        start = dict(stage="development", active=None, launchAdmission=dict(requiresStart=True), approvedPlan="p", started={})
        self.store.state["tasks"] = {"3": dict(stage="publish-task-pr", active=None),
                                     "5": dict(stage="verify-task-completion", active=None),
                                     "7": dict(start), "9": dict(stage="development", active=None),
                                     "8": dict(stage="verify-task-completion", active=None)}
        seen, followed = self.served("steps")
        # every Task of the lane has a worker of its own now, so no order of finishing is promised
        self.assertEqual((sorted(seen), followed), (["3", "5", "8"], False))
        self.assertEqual(self.served("starts"), (["7"], False))
        main, followed = self.served("main")
        self.assertEqual(main, ["9"])
        self.assertTrue(followed)
        # a start already made is a Task for the main lane again
        self.store.state["tasks"]["7"]["started"] = dict(plan="p")
        self.assertEqual(self.served("starts")[0], [])


class StartTimingTests(unittest.TestCase):
    def test_a_start_over_a_minute_or_timed_out_names_its_slowest_step(self):
        import io
        from contextlib import redirect_stderr
        steps = [("cap read", 3.0), ("plan-review gate", 241.0), ("status write", 2.0)]
        with redirect_stderr(io.StringIO()) as said:
            quick = task_start.say_slow(5, 100.0, steps, now=lambda: 130.0)
            slow = task_start.say_slow(5, 100.0, steps, now=lambda: 360.0)
            out = task_start.say_slow(6, 100.0, steps, timed_out=True, now=lambda: 400.0)
        self.assertIsNone(quick)
        self.assertEqual(slow, "Task #5 start took 260 s: slowest plan-review gate 241 s")
        self.assertEqual(out, "Task #6 start timed out after 300 s: slowest plan-review gate 241 s (tried again on the next pass)")
        self.assertEqual(said.getvalue().count("slowest"), 2)

    def test_the_steps_the_start_command_wrote_and_the_rest_of_its_time_are_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            marks = Path(folder) / "marks"
            marks.write_text("cap read\t3.0\nplan-review gate\t200.5\nnot a row\n")
            found = task_start.command_steps(str(marks), 210.0)
            self.assertEqual(found[:2], [("cap read", 3.0), ("plan-review gate", 200.5)])
            self.assertEqual(found[2], ("reads outside the timed steps", 6.5))
            self.assertEqual(task_start.command_steps(str(Path(folder) / "none"), 4.0), [("reads outside the timed steps", 4.0)])


class SharedGitTests(unittest.TestCase):
    """The lanes run git only in their own scratch clones. What they share is the owner's checkout, which a step reads
    (its origin, its objects as alternates): reads take none of its locks, so an owner mid-commit never refuses one."""

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)

    def test_lanes_clone_from_one_checkout_at_once_while_its_index_is_locked(self):
        import threading
        from kit.runtime import pull_review
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            origin, root = base / "origin.git", base / "root"
            self.git("init", "-q", "--bare", "-b", "main", str(origin))
            self.git("clone", "-q", str(origin), str(root))
            (root / "f").write_text("x")
            self.git("add", "f", cwd=root)
            self.git("commit", "-qm", "one", cwd=root)
            self.git("push", "-q", "origin", "HEAD:main", cwd=root)
            (root / ".git" / "index.lock").write_text("")   # the owner is in the middle of a commit
            binding = dict(root=str(root), branch="main", slug="o/r")
            seen, errors = [], []

            def lane():
                try:
                    with pull_review.review_checkout(binding) as source:
                        seen.append(source["root"])
                except Exception as error:   # noqa: BLE001  (the test reports every failure)
                    errors.append(repr(error))
            threads = [threading.Thread(target=lane) for _ in range(4)]
            with patch.object(pull_review, "project_binding", return_value=dict(slug="o/r", branch="main", root="c")):
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
            self.assertEqual((errors, len(seen)), ([], 4))
