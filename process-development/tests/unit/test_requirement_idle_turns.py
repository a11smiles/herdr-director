"""A Requirement's review or correction turn that no worker delivered is given to a fresh worker, and never frees its gaps."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from contextlib import nullcontext
import hashlib
import json
import unittest
from unittest.mock import patch

from kit.runtime import idle_worker, lingering_sessions
from kit.runtime.analyst import assess
from kit.runtime.authority import canonical
from test_requirement_correction import CorrectionCase, verdict


def open_turn(case):
    state = case.store.state
    row = state["actions"][state["requirementCorrections"]["32"]["action"]]
    row.update(status="acknowledged", terminal="t9")
    return state, row


def end_idle(case):
    """The turn is ended the way idle_worker.attend ends it, and every other one the way lingering_sessions ends a refused one."""
    state, row = open_turn(case)
    if len(case.sent) % 2:
        idle_worker.end_turn(state, row, case.now, False)
    else:
        lingering_sessions.end_turn(state, row, case.now, "its receipt was refused 3 times")
    return row


class IdleCorrectionTests(CorrectionCase):
    def setUp(self):
        super().setUp()
        patcher = patch("kit.runtime.prior_work.clock", lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def prime(self):
        """A second turn under the same text: the first was lost, then the Task's text changed, so the digest is stable."""
        self.assertEqual(self.step(verdict()), "await-requirement-correction")
        self.settle(None, disposition="interrupted")
        self.step()
        self.bodies[601] = self.bodies[601] + "\nNote.\n"
        self.assertEqual(self.step(verdict()), "await-requirement-correction")
        self.assertEqual(len(self.sent), 2)

    def test_a_correction_turn_whose_worker_stopped_is_given_to_a_fresh_worker_and_releases_nothing(self):
        self.prime()
        end_idle(self)
        for _ in range(3):
            self.now += 400
            self.step(verdict())
        row = self.store.state["requirementCorrections"]["32"]
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn("faultIssues", row)
        self.assertNotIn("could not be sent", self.out.getvalue())
        self.assertEqual(self.step(verdict()), "await-requirement-correction")

    def test_a_correction_turn_ended_by_its_refusals_is_given_to_a_fresh_worker_as_well(self):
        self.prime()
        state, row = open_turn(self)
        lingering_sessions.end_turn(state, row, self.now, "its receipt was refused 3 times")
        for _ in range(3):
            self.now += 400
            self.step(verdict())
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn("faultIssues", self.store.state["requirementCorrections"]["32"])

    def test_five_turns_no_worker_delivered_hold_the_gaps_as_a_named_fault_and_a_fresh_attempt_follows_the_backoff(self):
        self.prime()
        for _ in range(8):
            end_idle(self)
            self.now += 1000
            self.assertEqual(self.step(verdict()), "await-requirement-correction")
            self.assertEqual(self.step(verdict()), "await-requirement-correction")
            if len(self.sent) >= 5:
                break
        end_idle(self)
        self.assertEqual(len(self.sent), 5)
        for _ in range(3):
            self.assertEqual(self.step(verdict()), "await-requirement-correction")
        row = self.store.state["requirementCorrections"]["32"]
        self.assertNotIn("faultIssues", row)
        self.assertEqual(len(self.sent), 5)
        log = self.out.getvalue()
        self.assertEqual(log.count("no worker delivered"), 1)
        self.assertNotIn("could not be sent", log)
        self.now += 3600
        self.assertEqual(self.step(verdict()), "await-requirement-correction")
        self.assertEqual(len(self.sent), 6)
        self.assertNotIn("faultIssues", self.store.state["requirementCorrections"]["32"])

    def test_a_turn_that_delivered_nothing_usable_is_faulted_as_before_when_it_was_settled_by_its_worker(self):
        self.prime()
        self.settle(None, disposition="revision-required")
        self.step(verdict())
        self.step(verdict())
        self.assertEqual(len(self.sent), 2)
        self.assertIn("could not be sent to the business analyst", self.out.getvalue())
        self.assertIn("faultIssues", self.store.state["requirementCorrections"]["32"])


class IdleReviewTests(unittest.TestCase):
    def test_five_review_turns_whose_worker_stopped_leave_the_tasks_held_and_a_fresh_review_follows_the_backoff(self):
        from test_effects import MemoryStore
        store = MemoryStore()
        store.state.update(owner=dict(machine="m", terminal="t1"))
        cfg = dict(witness="/private/tmp/idle-review/head", project="r", machine="m", checkoutRoot="/x", workerImage="f",
                   targets={"requirement-review": dict(harness="codex", role="business-analyst", model="m")})
        ctx = dict(repository="r", requirement=dict(number=2, criteria=["Return the result."]), feature=dict(number=1),
                   tasks=[dict(number=3, state="open", criteria=["Implement the result."], dependencies=[])], questions=[],
                   size=dict(ready=True, proposedCount=1, otherIteration=[]))
        ctx["digest"] = hashlib.sha256(canonical(ctx)).hexdigest()
        launches = []
        def send(cfg, store, enabled, source, head, spec, command, files, action, *, writable):
            launches.append(action["id"])
            return "t2"
        clock = [1000]
        def review():
            with patch("kit.runtime.analyst.git", return_value="a" * 40), patch("kit.runtime.prior_work.clock", lambda: clock[0]):
                return assess(cfg, store, dict(slug="r", root="/x"), 2, lambda: True, lambda: (3, ["t1"]),
                              observe=lambda *_: dict(ctx), checkout=lambda _: nullcontext(dict(root="/x")), send=send)
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as scratch:
            cfg["witness"] = scratch + "/head"
            for turn in range(1, 6):
                self.assertEqual(review()["next"], "await-requirement-review")
                self.assertEqual(len(launches), turn)
                row = store.state["actions"][launches[-1]]
                row.update(status="acknowledged", terminal="t2")
                idle_worker.end_turn(store.state, row, clock[0], False)
                clock[0] += 1000 if turn < 5 else 1
            held = review()
            self.assertNotEqual(held.get("next"), "ready")
            self.assertFalse(held.get("ready"))
            self.assertEqual(len(launches), 5)
            clock[0] += 3600
            self.assertEqual(review()["next"], "await-requirement-review")
            self.assertEqual(len(launches), 6)


if __name__ == "__main__":
    unittest.main()
