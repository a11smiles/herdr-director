"""A security review repeated for the hosted validator releases the hold it was made for."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import hosted_validator, migration_completion

HEAD, OLD, NEW, STALE = "a" * 40, "b" * 40, "c" * 40, "d" * 40


def state_for(issue, action=None, review_base=OLD):
    rows = {"s0": dict(id="s0", head=HEAD, reviewBase=review_base, status="settled", disposition="approved", assessment="x")}
    if action is not None:
        rows["s1"] = dict(dict(id="s1", head=HEAD, reviewBase=NEW, status="settled", disposition="approved", assessment="x"), **action)
    return dict(tasks={str(issue): dict(securityReview=dict(head=HEAD, verdict="pass", base=review_base, action="s0"))},
                actions=rows, stages={f"{issue}/security": list(rows)}, migrationInventory={})


class HeldPullTests(unittest.TestCase):
    ROW = dict(pr=7, head=HEAD, issues=[3], created="x")

    def held(self, state, *, local=STALE, said=None):
        """What the hold says for a pull request whose pass was made on OLD, with the checkout's own ref at `local`."""
        run = Mock(return_value=SimpleNamespace(stdout=local + "\n", returncode=0))
        hosted_validator._HEADS.clear()
        hosted_validator._SAID.clear()
        with patch("kit.runtime.base_merge.default_head", return_value=NEW), patch.object(hosted_validator.subprocess, "run", run):
            return hosted_validator.unverifiable(
                dict(branch="main", root="/checkout"), [self.ROW], journal=Mock(read=Mock(return_value=(1, state))),
                capable=lambda binding: True, standing=lambda binding: False,
                out=(said if said is not None else []).append), run

    def test_a_review_made_on_the_real_head_is_not_held_for_a_checkout_ref_left_at_an_earlier_one(self):
        found, run = self.held(state_for(3, review_base=NEW))
        self.assertEqual(found, {})
        self.assertTrue(any("fetch" in call.args[0] for call in run.call_args_list))

    def test_a_pass_on_an_earlier_base_is_held_and_the_line_says_what_is_being_done_about_it(self):
        for action, words in ((None, "no security review on main " + NEW[:12] + " is out for it: the process sends it"),
                              (dict(status="launched", disposition=None), "is out, action s1"),
                              (dict(), "settled, action s1, and is being recorded")):
            said = []
            found, _ = self.held(state_for(3, action), said=said)
            self.assertEqual(list(found), [7])
            self.assertIn(words, said[0])


class UnrecordedRepeatTests(unittest.TestCase):
    def advance(self, state):
        from kit.runtime import task_publication as tp
        store = Mock()
        store.read.side_effect = lambda: ("tip", json.loads(json.dumps(state)))
        store.append.side_effect = lambda tip, live: state.update(live)
        task = state["tasks"]["3"]
        task.update(stage="complete", active=None, publication=dict(pr=7, head=HEAD), completionBase=NEW)
        recorded = dict(action="s1", head=HEAD, base=NEW, issue=3, verdict="pass", review=9)
        security = Mock(return_value=dict(securityReview=recorded))
        state.update(project="o/n", epoch=1, owner=dict(machine="m"), issueTeams={})
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp + "/head", worktree=tmp), store, lambda: True, security=security)
            self.addCleanup(service.close)
            service.pull_open = lambda binding, pr, head: True
            service.covered = lambda binding, pr, head: False
            with patch.object(tp, "project_binding", return_value=dict(slug="o/n", branch="main")), \
                    patch.object(tp.TaskPublication, "_follow_up"), patch("kit.runtime.base_merge.default_head", return_value=NEW), \
                    patch("sys.stderr", io.StringIO()):
                service.advance(publish=Mock(), complete=Mock())
        return security

    def test_a_settled_repeat_the_task_never_recorded_is_recorded_so_the_hold_is_released(self):
        state = state_for(3)
        state["actions"]["s1"] = dict(id="s1", head=HEAD, reviewBase=NEW, status="settled", disposition="approved", assessment="x")
        state["stages"]["3/security"].append("s1")
        security = self.advance(state)
        security.assert_called_once()
        self.assertEqual(state["tasks"]["3"]["securityReview"]["base"], NEW)

    def test_nothing_is_recorded_while_the_repeat_is_still_out(self):
        state = state_for(3)
        state["actions"]["s1"] = dict(id="s1", head=HEAD, reviewBase=NEW, status="launched", disposition=None)
        state["stages"]["3/security"].append("s1")
        self.advance(state).assert_not_called()


class ExistingPullRepeatTests(unittest.TestCase):
    def run_it(self, passed_base):
        check = dict(next="resolve-existing-pr-gates", pr=8, head=HEAD, failed=["security"])
        entry = dict(next="resume-existing-pr", pr=8, head=HEAD, completionCheck=check, completionSource="e", evidence="e",
                     securityReview=dict(verdict="pass", head=HEAD, base=passed_base, action="s0"))
        state = dict(project="o/r", epoch=3, owner=dict(machine="m"), actions={}, stages={}, tasks={}, issueTeams={},
                     migrationInventory={"7": entry})
        review = Mock(return_value={})
        store = SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: None)
        with tempfile.TemporaryDirectory() as tmp:
            migration_completion.record_security(dict(witness=str(Path(tmp) / "head")), store, {}, state, lambda: True,
                                                 review=review, live=lambda binding: NEW)
        return review

    def test_an_existing_pull_request_owing_its_review_on_the_current_base_has_it_sent_by_the_process(self):
        review = self.run_it(OLD)
        review.assert_called_once()
        self.assertEqual(review.call_args.kwargs["adopted"]["pr"], 8)
        self.run_it(NEW).assert_not_called()

    def test_the_process_sends_it_when_no_lead_is_seated_or_on_its_way(self):
        from kit.runtime import reviewer_launch
        state = dict(issueTeams={"7": "lead"}, epoch=1, actions={"lead": dict(epoch=1, status="settled")})
        self.assertTrue(reviewer_launch.no_lead_to_dispatch(state, 7))
        state["actions"]["lead"]["status"] = "launched"
        self.assertFalse(reviewer_launch.no_lead_to_dispatch(state, 7))


if __name__ == "__main__":
    unittest.main()
