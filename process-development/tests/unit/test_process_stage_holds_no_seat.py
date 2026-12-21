"""A Task at a stage the process carries gives its seat back on the pass that sees it, a refused queue head never holds the
free seat from the next Task, a refusal always carries its reason, and a security correction of an earlier head is no loop."""
import json
import tempfile
import unittest
from types import SimpleNamespace

from kit.runtime import director, review_wait, scope_intake, task_security
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused


def seated(stage, **task):
    """#483 at `stage` with its lead acknowledged in a terminal that is still open and no turn of its own out."""
    lead = dict(id="l483", issue=483, stage="issue-team", epoch=3, status="acknowledged", terminal="t6w7")
    record = dict(stage=stage, slotEpoch=3, active=None, scope_evidence="e", publication=dict(pr=915, head="0bec" + "1" * 36), iterationStart="2026-11-30")
    record.update(task)
    return dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={}, issueTeams={"483": "l483"},
                tasks={"483": record}, actions={"l483": lead})


def swept(state):
    done = []
    write = lambda store, snap, enabled, key, task, change: change(snap, snap["tasks"][key]) or True
    review_wait.sweep(None, state, lambda: True, write=write, clock=lambda: 500, out=done.append, seen={}, monotonic=lambda: 0)
    return done


def held(state):
    return review_wait.process_holds_lead(state, "483", state["tasks"]["483"])


def seats(state):
    return director.occupied_issues(state, {"t6w7"})


class ProcessStageTests(unittest.TestCase):
    def test_a_task_at_publish_task_pr_gives_its_seat_back_on_the_pass_that_sees_it(self):
        state = seated("publish-task-pr")
        self.assertEqual(sorted(seats(state)), [483])
        self.assertEqual(len(swept(state)), 1)
        self.assertEqual(state["actions"]["l483"]["status"], "settled")
        self.assertEqual(state["actions"]["l483"]["disposition"], review_wait.STOOD_DOWN)

    def test_a_task_whose_head_the_process_measures_gives_it_back_and_one_with_a_turn_out_keeps_it(self):
        state = seated("verify-task-completion", completionCheck=dict(head="old", next="review-task-security", pr=915))
        self.assertTrue(held(state))
        state["actions"]["q"] = dict(id="q", issue=483, stage="qa", epoch=3, status="acknowledged")
        self.assertFalse(held(state))

    def test_a_task_that_owes_a_team_step_keeps_its_lead_and_one_returned_to_work_is_called_back(self):
        state = seated("development")
        self.assertFalse(held(state))
        state = seated("verify-task-completion", completionCheck=dict(head="0bec" + "1" * 36, next="resolve-task-gates", failed=["x"]))
        state["tasks"]["483"]["completionCheck"]["next"] = "correct-task-metadata"
        self.assertFalse(held(state))
        stood = seated("publish-task-pr")
        swept(stood)
        stood["tasks"]["483"].update(stage="development")
        self.assertEqual(len(swept(stood)), 1)
        self.assertEqual(stood["actions"]["l483"]["disposition"], "interrupted")


class QueueHeadTests(unittest.TestCase):
    def test_a_head_that_admission_refuses_never_keeps_selection_from_the_free_seat(self):
        from liveness_world import two_iterations
        self.addCleanup(lambda: [memory.clear() for memory in (director.HEADS_REFUSED, director.WORKING, director.BOARD, director.OFFERED, director.ASKED)])
        real, select, asked = director.launchable_queue, scope_intake.select_next, director.require_slot
        self.addCleanup(setattr, director, "launchable_queue", real)
        self.addCleanup(setattr, director, "require_slot", asked)
        self.addCleanup(setattr, scope_intake, "select_next", select)
        for refused, runs in ((False, False), (True, True)):
            with self.subTest(refused=refused), tempfile.TemporaryDirectory() as root:
                world = two_iterations(root, ready=False)
                world.seats = 2
                world.more = [dict(issue=n, status="Todo", parent=70, item="ITEM_%d" % n, iteration="MVP1") for n in range(601, 604)]
                calls, swept_ = [], scope_intake.SWEPT
                def slow(*args, **kwargs):
                    def unstartable(*_):
                        calls.append(1)
                        return False
                    return select(*args, **dict(kwargs, ready=unstartable))
                def ask(state, occupied, cap, issue=None, **more):
                    if refused and issue == 777:
                        raise CapacityFull("project issue cap reached: Task #777 waits for Task #5, which is delivered first")
                    return asked(state, occupied, cap, issue, **more)
                scope_intake.select_next, director.require_slot = slow, ask
                self.addCleanup(swept_.clear)
                with world.installed():
                    world.store.state["tasks"]["777"] = dict(stage="development", active=None, slotWait=5, iterationStart="2000-01-01", scope_evidence="e")
                    director.launchable_queue = lambda state, *rest, **more: [777] + [n for n in real(state, *rest, **more) if n != 777]
                    world.step(60)
                    self.assertEqual(bool(calls), runs)
                    self.assertEqual("the free seat goes to the slot queue head #777" in world.heard.getvalue(), not refused)


class RefusalWordsTests(unittest.TestCase):
    def test_a_refusal_raised_with_no_words_is_named_by_its_place(self):
        from kit.runtime import issue_team
        said = []
        def boom(*args):
            raise CapacityFull()
        channel = SimpleNamespace(enabled=lambda: True, __dict__={})
        lead = dict(id="l1", issue=5, status="acknowledged")
        import io
        from unittest.mock import patch
        with patch.object(issue_team, "reconcile_lead_exit", boom), patch("sys.stderr", io.StringIO()) as err:
            issue_team.service_lead(channel, {}, lead)
        self.assertRegex(err.getvalue(), r"Lead service of #5 pending: CapacityFull: raised with no words at \w+\.py:\d+ in service_lead")


class SecurityEvidenceTests(unittest.TestCase):
    def test_a_correction_made_on_an_earlier_head_is_still_rechecked_and_one_of_another_pull_request_is_left_out(self):
        import hashlib
        from kit.runtime import task_security as ts
        findings = [dict(level="high", path="a.py", line=1, body="b")]
        evidence = {"d1": dict(gate="security", issue=367, pr=820, head="59b9", review=1, findings=findings),
                    "d2": dict(gate="security", issue=367, pr=999, head="aaaa", review=2, findings=findings)}
        state = dict(tasks={"367": dict(publication=dict(pr=820, head="88c3"))},
                     stages={"367/development": ["a", "b"]},
                     actions={"a": dict(gateEvidence="d1", disposition="approved", inputHead="88c3"),
                              "b": dict(gateEvidence="d2", disposition="approved", inputHead="aaaa")})
        from unittest.mock import patch
        with patch.object(ts, "read_plan", lambda storage, digest: json.dumps(evidence[digest]).encode()):
            found = ts.prior_security_findings(state, 367, None, tolerant=True)
            with self.assertRaisesRegex(Refused, "another correction"):
                ts.prior_security_findings(state, 367, None)
        self.assertEqual([(row["head"], row["review"]) for row in found], [("59b9", 1)])


if __name__ == "__main__":
    unittest.main()
