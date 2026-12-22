"""A Task whose published pull request conflicts with the moved base, and whose prepared merge touches only files it
already claims, is not made to wait in the file line behind Tasks that merely want those files. It still waits while
another Task has a turn out on them: two developers never write one file at once."""
import tempfile
import unittest
from copy import deepcopy

from kit.runtime import admission, director

FILES = ["src/a.txt", "src/b.txt", "src/c.txt"]
DIGEST, HEAD = "d" * 64, "h" * 40
LATER, EARLIER, NOW = "2026-11-30", "2026-11-01", 2000


def repairing(files=("src/a.txt",), **more):
    """The live shape of a published Task returned to development for a conflict with the moved base."""
    task = dict(stage="development", active=None, slotWait=1000, slotEpoch=1, iterationStart=LATER, ownerTurns={},
                publication=dict(pr=900, head=HEAD, merged=False, handoff="x"),
                baseMerge=dict(base="b" * 40, digest=DIGEST, files=list(files), head=HEAD, merge="m" * 40),
                gateCorrection=dict(digest=DIGEST, head=HEAD),
                completionCheck=dict(failed=["mergeable"], head=HEAD, next="resolve-task-gates"),
                launchAdmission=dict(hotFiles=[], policy="launch-rules", writeFiles=list(FILES)),
                resources=dict(files=list(FILES), heavy=False, sql=False))
    task.update(more)
    return task


def wanting(since, **more):
    task = dict(stage="development", active=None, slotWait=since, slotEpoch=1, iterationStart=EARLIER, ownerTurns={},
                launchAdmission=dict(hotFiles=[], policy="launch-rules", writeFiles=["src/a.txt", "src/b.txt"]),
                resources=dict(files=["src/a.txt", "src/b.txt"], heavy=False, sql=False))
    task.update(more)
    return task


def writing(**more):
    """A Task with a developer turn out on the shared files."""
    return wanting(None, active="turn", **more)


def world(mine=None, **others):
    tasks = {"101": mine or repairing()}
    tasks.update({name[1:]: task for name, task in others.items()})
    actions = {task["active"]: dict(id=task["active"], issue=int(key), stage="development", status="launched")
               for key, task in tasks.items() if task.get("active")}
    return dict(project="o/r", epoch=1, tasks=tasks, actions=actions, migrationInventory={}, landedTasks={}, issueTeams={},
                slotLent={}, fileWaits={}, reviewThreads={})


def answer(state, issue=101):
    """(whether the Task stands in the slot queue, what its dispatch gate answers: None when admitted)."""
    queued = issue in director.slot_queue(state, NOW)
    with tempfile.TemporaryDirectory() as root:
        binding = dict(root=root, project=dict(hotFiles=[]))
        try:
            admission.claim_conflict(state, issue)
            # The real dispatch hands the gate every file the Task claims.
            admission.check_files(binding, state, issue, admission.claimed_files(state["tasks"][str(issue)]))
            held = None
        except admission.FilesHeld as error:
            held = str(error)
    return queued, held


class BaseMergeSeatTests(unittest.TestCase):
    def test_a_conflicted_published_task_is_seated_and_admitted_though_others_that_want_its_files_stand_before_it(self):
        state = world(_102=wanting(100), _103=wanting(200))
        self.assertEqual(answer(state), (True, None))

    def test_it_still_waits_while_another_task_has_a_developer_turn_out_on_a_shared_file(self):
        state = world(_102=wanting(100), _103=writing())
        queued, held = answer(state)
        self.assertFalse(queued)
        self.assertIn("task #103", held)

    def test_a_turn_out_on_a_claimed_file_the_merge_does_not_touch_still_holds_the_repair_back(self):
        # The repair turn is accepted against the whole claim, so any claimed file is one it may write.
        other = writing(launchAdmission=dict(hotFiles=[], policy="launch-rules", writeFiles=["src/b.txt"]))
        queued, held = answer(world(_102=wanting(100), _103=other))
        self.assertFalse(queued)
        self.assertIn("task #103", held)

    def test_a_developer_out_under_launch_rules_with_no_recorded_write_files_is_a_writer_of_its_resources(self):
        other = writing(launchAdmission=dict(hotFiles=[], policy="launch-rules"))
        queued, held = answer(world(_103=other))
        self.assertFalse(queued)
        self.assertIn("task #103", held)

    def test_a_repair_action_with_no_recorded_files_is_a_writer_of_the_files_its_rejection_drops(self):
        state = world()
        state["actions"]["repair"] = dict(id="repair", issue=104, repairPr=7, status="launched", stage="review-repair",
                                          trainRejection=dict(drop=dict(files=["src/a.txt"])))
        queued, held = answer(state)
        self.assertFalse(queued)
        self.assertIn("repair for task #104", held)

    def test_a_merge_that_touches_a_file_it_does_not_claim_waits_as_before(self):
        mine = repairing(files=("src/a.txt", "src/z.txt"))
        state = world(mine, _102=wanting(100), _103=wanting(200))
        self.assertEqual(answer(state)[0], False)
        self.assertIsNotNone(answer(state)[1])

    def test_without_a_published_pull_request_or_the_prepared_merge_nothing_changes(self):
        for drop in ("publication", "baseMerge", "gateCorrection"):
            with self.subTest(drop=drop):
                mine = repairing()
                mine.pop(drop)
                state = world(mine, _102=wanting(100), _103=wanting(200))
                self.assertEqual(answer(state)[0], False)

    def test_once_its_repair_turn_has_settled_the_others_keep_their_order(self):
        def queue(**gone):
            mine = repairing(stage="verify-task-completion", slotWait=None)
            mine.update(gone)
            return director.slot_queue(world(mine, _102=wanting(100), _103=wanting(200)), NOW)
        self.assertEqual(queue(), queue(baseMerge=None, gateCorrection=None))
        self.assertEqual(queue(), [102])
