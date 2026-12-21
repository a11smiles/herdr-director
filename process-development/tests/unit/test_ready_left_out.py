"""A Ready Task the last train build left out has its completion measured again by the process, a bounded number of times."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import places, ready_left_out

OLD, NEW = "4dab00eb2c9b7cc458d98dfa9fb1262f773282c2", "50a18e3230009eb9dd1c03ec98b752db230076f9"
SLOT = "o/n/train-build/2026-12-21T20:17:00+00:00"


def build(*rows, slot=SLOT):
    return {slot: dict(job="train-build", state="complete", candidates=[], excluded=list(rows))}


def state_with(*rows, task=None, slot=SLOT):
    base = dict(stage="complete", active=None, publication=dict(pr=724, head=OLD))
    return dict(epoch=1, project="o/n", owner=dict(machine="m"), issueTeams={}, actions={}, stages={}, migrationInventory={},
                landedTasks={}, tasks={"349": dict(base, **(task or {}))}, jobs=build(*rows, slot=slot))


def row(reason, head=OLD, **more):
    return dict(dict(issue=349, pr=724, head=head, reason=reason), **more)


class LeftOutTests(unittest.TestCase):
    """Live shapes: #349 left out as head-moved at 4dab00eb (Ready was given on 95fba04c) and #481 as security-review-owed."""

    def pick(self, state, key="349", clock=None, *, left=None):
        said = []
        left = left or ready_left_out.LeftOut(clock=clock or (lambda: 1000), out=said.append)
        return left.pick(state, key, state["tasks"][key]), said, left

    def test_each_reason_the_completion_check_clears_names_the_step_the_process_takes(self):
        for reason in ready_left_out.REASONS:
            got, said, _ = self.pick(state_with(row(reason)))
            self.assertEqual(got, reason)
            self.assertIn(ready_left_out.step(reason), said[0])
            self.assertIn("Task #349: PR #724 was left out of the train build (%s)" % reason, said[0])
        self.assertIsNone(ready_left_out.step("unresolved-review-comments"))

    def test_only_the_reasons_and_heads_the_check_can_clear_are_taken(self):
        for state in (state_with(row("unresolved-review-comments")), state_with(row("head-moved", head=NEW)),
                      state_with(row("head-moved"), task=dict(stage="qa")), state_with(row("head-moved"), task=dict(active="lead")),
                      state_with(row("head-moved"), task=dict(publication=dict(pr=725, head=OLD))), state_with()):
            self.assertIsNone(self.pick(state)[0])
        landed = state_with(row("head-moved"))
        landed["landedTasks"]["349"] = {}
        self.assertIsNone(self.pick(landed)[0])

    def test_the_newest_build_is_the_one_read(self):
        older = state_with(row("head-moved"), slot=SLOT)
        older["jobs"].update(build(slot="o/n/train-build/2026-12-21T21:17:00+00:00"))
        self.assertEqual(ready_left_out.latest_build(older)[0], "o/n/train-build/2026-12-21T21:17:00+00:00")
        self.assertIsNone(self.pick(older)[0])
        self.assertEqual(ready_left_out.latest_build({}), (None, None))
        self.assertEqual(ready_left_out.latest_build(dict(jobs={"s": dict(job="train-build")})), (None, None))


class BoundTests(unittest.TestCase):
    def test_two_tries_spaced_apart_then_one_fault_line_when_a_later_build_still_leaves_it_out(self):
        now, said = [1000], []
        left = ready_left_out.LeftOut(clock=lambda: now[0], out=said.append)
        state = state_with(row("security-review-owed", detail="needs a completed security review"))
        task = state["tasks"]["349"]
        self.assertEqual(left.pick(state, "349", task), "security-review-owed")
        self.assertIsNone(left.pick(state, "349", task))
        now[0] += ready_left_out.SPACING
        self.assertEqual(left.pick(state, "349", task), "security-review-owed")
        now[0] += ready_left_out.SPACING
        # Still the build that was tried: nothing more is said or tried.
        self.assertIsNone(left.pick(state, "349", task))
        self.assertEqual(len(said), 2)
        later = state_with(row("security-review-owed", detail="needs a completed security review"), slot=SLOT.replace("20:17", "21:17"))
        self.assertIsNone(left.pick(later, "349", task))
        self.assertIsNone(left.pick(later, "349", task))
        self.assertEqual(len(said), 3)
        self.assertTrue(said[2].startswith("Process fault: Task #349: PR #724 at 4dab00eb2c9b is still left out of the train build "
                                           "after 2 completion checks (security-review-owed: needs a completed security review)"))

    def test_a_new_head_is_a_new_count(self):
        left = ready_left_out.LeftOut(clock=lambda: 1000, out=lambda line: None)
        first = state_with(row("head-moved"))
        self.assertEqual(left.pick(first, "349", first["tasks"]["349"]), "head-moved")
        moved = state_with(row("head-moved", head=NEW), task=dict(publication=dict(pr=724, head=NEW)))
        self.assertEqual(left.pick(moved, "349", moved["tasks"]["349"]), "head-moved")


class PublicationTests(unittest.TestCase):
    """The pass takes the step: the finished Task's completion is measured, and a review it owes gives it its stage."""

    def advance(self, state, result):
        from kit.runtime import task_publication as tp
        store = Mock()
        store.read.side_effect = lambda: ("tip", json.loads(json.dumps(state)))
        store.append.side_effect = lambda tip, live: state.update(live)
        complete = Mock(return_value=result)
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), store, lambda: True, security=Mock())
            self.addCleanup(service.close)
            service.left_out = ready_left_out.LeftOut(clock=lambda: 1000, out=lambda line: None)
            with patch.object(tp, "project_binding", return_value=dict(slug="o/n", branch="main")), \
                    patch.object(tp.TaskPublication, "_follow_up"), patch("sys.stderr", io.StringIO()):
                service.advance(publish=Mock(), complete=complete)
        return complete

    def test_a_head_that_moved_after_ready_is_measured_so_the_board_returns_to_complete(self):
        state = state_with(row("head-moved"))
        complete = self.advance(state, dict(next="complete", pr=724, head=OLD, status="Complete"))
        complete.assert_called_once()
        self.assertEqual(state["tasks"]["349"]["completionCheck"]["status"], "Complete")
        self.assertEqual(state["tasks"]["349"]["stage"], "complete")

    def test_a_review_the_head_owes_puts_the_task_back_at_its_completion_step(self):
        state = state_with(row("security-review-owed"))
        self.advance(state, dict(next="review-task-security", pr=724, head=OLD))
        self.assertEqual(state["tasks"]["349"]["stage"], "verify-task-completion")
        self.assertEqual(state["tasks"]["349"]["completionCheck"]["next"], "review-task-security")

    def test_a_task_the_build_did_not_leave_out_is_not_measured(self):
        state = state_with()
        self.advance(state, dict(next="complete", pr=724, head=OLD, status="Complete")).assert_not_called()


class PlaceTests(unittest.TestCase):
    def test_an_existing_pull_request_whose_board_status_is_ready_has_a_place_and_is_not_a_defect(self):
        # As #413 stood at 20:17: Ready at its head (status Ready, not Complete), and the place audit read "no place".
        entry = dict(pr=440, head="h", next="resume-existing-pr", completionCheck=dict(pr=440, head="h", status="Ready"))
        state = dict(epoch=1, tasks={}, actions={}, issueTeams={}, landedTasks={}, migrationInventory={"413": entry},
                     repairQueue=dict(slot="s", routes=[]))
        binding = dict(slug="o/r", branch="main", root="/r", project=dict(train=dict(branchPrefix="train/")))
        pull = dict(number=440, headRefName="issue-413-x", headRefOid="h", baseRefName="main", isDraft=False, mergeable="MERGEABLE",
                    closingIssuesReferences=[dict(number=413)], body="")
        row = next(row for row in places.places(binding, state, [pull], cap=3) if row["pr"] == 440)
        self.assertEqual(row["place"], "delivered")


if __name__ == "__main__":
    unittest.main()
