"""A Task whose development only answers review comments on its own published branch is not held back by an earlier
claimant of the files its branch already carries. The seat order (seat_chain.claim_edges) already says so; the admission
of the dispatch (admission.claim_conflict, admission.check_files) refused it all the same, so the Task had no seat, was in
no queue and waited for nobody the process could name: 'no place: tracked at development with no team seated'."""
import runtime_loaded  # noqa: F401
import tempfile
import unittest

from kit.runtime import admission
from kit.runtime.admission import FilesHeld
from kit.runtime.dispatch import new_state

HEAD = "a" * 40


def world():
    """Task 101 is at QA with its worker out (it claimed the files first). Task 102 has a published pull request, a gate
    correction on its head and an unresolved comment on that head: its development answers the comment."""
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="host", terminal="t1"))
    grant = lambda *files: dict(policy="launch-rules", hotFiles=[], writeFiles=list(files))
    state["tasks"] = {
        "101": dict(stage="qa", active="q1", slotEpoch=1, iterationStart="2026-11-30", launchAdmission=grant("shared.json"),
                    publication=dict(pr=11, head="b" * 40, merged=False)),
        "102": dict(stage="development", active=None, slotEpoch=1, iterationStart="2026-11-30",
                    launchAdmission=grant("shared.json", "own.ts"), publication=dict(pr=12, head=HEAD, merged=False),
                    gateCorrection=dict(digest="d", head=HEAD)),
    }
    state["actions"]["q1"] = dict(id="q1", issue=101, stage="qa", epoch=1, status="acknowledged", reservedAt=100)
    state["reviewThreads"] = {"12": dict(head=HEAD, issue=102, logged=["T1"],
                                         threads=[dict(author="reviewer", finding=True, path="own.ts", thread="T1")])}
    return state


def refusal_of_claim(state, issue):
    """The refusal the admission of this Task's development gives for its claim, or None."""
    try:
        admission.claim_conflict(state, issue)
    except FilesHeld as held:
        return held
    return None


def refusal_of_files(state, issue, names):
    """The refusal the admission of these files gives this Task, or None."""
    with tempfile.TemporaryDirectory() as root:
        try:
            admission.check_files(dict(root=root, project={}), state, issue, names)
        except FilesHeld as held:
            return held
    return None


class CommentAnswerFilesTests(unittest.TestCase):
    def test_the_admission_of_its_dispatch_agrees(self):
        held = refusal_of_claim(world(), 102)
        self.assertIsNone(held, "admission refuses a dispatch the seat order says waits for nobody: %s" % held)

    def test_check_files_agrees(self):
        held = refusal_of_files(world(), 102, ["shared.json", "own.ts"])
        self.assertIsNone(held, "admission refuses a dispatch the seat order says waits for nobody: %s" % held)

    def test_it_still_holds_its_files_against_a_task_that_waits_behind_it(self):
        state = world()
        state["tasks"]["103"] = dict(stage="development", active=None, slotEpoch=1, iterationStart="2026-11-30",
                                     launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["own.ts"]))
        self.assertIsNone(refusal_of_claim(state, 103), "#102 holds its files only while a turn of its own writes them")
        state["actions"]["w102"] = dict(id="w102", issue=102, stage="development", epoch=1, status="sent")
        self.assertIsNotNone(refusal_of_claim(state, 103))

    def test_a_new_file_it_writes_that_another_task_holds_still_waits(self):
        state = world()
        state["tasks"]["101"]["launchAdmission"] = dict(policy="launch-rules", hotFiles=[], writeFiles=["shared.json", "fresh.ts"])
        state["actions"]["w101"] = dict(id="w101", issue=101, stage="development", epoch=1, status="sent")   # #101 writes now
        self.assertIsNotNone(refusal_of_files(state, 102, ["shared.json", "own.ts", "fresh.ts"]))

    def test_the_third_task_is_admitted_the_pass_after_the_holder_delivers(self):
        state = world()
        state["tasks"]["103"] = dict(stage="development", active=None, slotEpoch=1, iterationStart="2026-11-30",
                                     launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["own.ts"]))
        state["landedTasks"] = {"102": dict(pr=12)}
        held = refusal_of_claim(state, 103)
        self.assertIsNone(held, "the holder delivered and still holds the files: %s" % held)


if __name__ == "__main__":
    unittest.main()
