"""A Governor that comes back after an outage rules on the case whatever happened to the owner epoch in between.

The retry of a Governor that did not answer reopens its one action. A Director retirement while the provider was down
bumps the epoch; the reopened action takes the current epoch like a freshly reserved one, so the ruling the provider then
gives is applied, nothing stays reserved, and the Task's next retirement and Governor reserve are not blocked. A
provider that exits 1 is as much an outage as one that times out: it is asked again until it answers."""
import runtime_loaded  # noqa: F401
import io
import subprocess
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj, comment_rounds as cr
from kit.runtime.dispatch import acknowledge, reserve, settle
from test_comment_rounds import BINDING
from test_governor_outage_bound import OutageFixture


class ReopenedCaseFixture(OutageFixture):
    def drive(self, back_at, passes, bump_at=None, kind="timeout", step=60, spend=0, watch=None, choice=cr.ANSWER, complete=False):
        """Passes `step` seconds apart; the provider fails its first `back_at - 1` tries, then answers with a ruling that is applied."""
        self.start()
        target, tries, errors = adj.governor_target(self.cfg), [0], []

        def evaluate(packet):
            tries[0] += 1
            if watch:
                watch(self.store.state, tries[0])
            if tries[0] < back_at:
                raise subprocess.TimeoutExpired(["g"], 120) if kind == "timeout" else subprocess.CalledProcessError(1, ["g"])
            ruling = dict(packet, actor=target["harness"] + "-governor", model=target["model"], indeterminate=False,
                          choice=choice, criterion="AC1", nextActor="developer", closure="RULING ok")
            if complete:  # a ruling that names its impact and quotes the evidence for it is applied, not referred to the owner
                ruling.update(impact="low", impactEvidence=packet["evidence"])
            return dict(ruling=ruling, signature="sig")

        with patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), redirect_stderr(io.StringIO()):
            for turn in range(passes):
                _, state = self.store.read()
                task = state["tasks"]["1"]
                if "gateDecision" not in task or task["stage"] != "adjudicate-delivery-gate":
                    break
                if bump_at is not None and tries[0] == bump_at and state["epoch"] == 1:
                    self.store.state["epoch"] = 2
                    _, state = self.store.read()
                try:
                    adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), evaluate, clock=lambda turn=turn: 10 ** 6 + step * turn,
                                        binding=lambda cfg: BINDING)
                except Exception as error:  # noqa: BLE001
                    errors.append(type(error).__name__ + ": " + str(error)[:80])
        actions = [row for row in self.state["actions"].values() if row.get("stage") == "governor"]
        return tries[0], actions, errors


class EpochBumpedDuringOutageTests(ReopenedCaseFixture):
    def assert_applied(self, tries, actions, errors):
        self.assertEqual(errors, [])
        ruled = [row for row in actions if row.get("evidence")]
        self.assertEqual([row["status"] for row in ruled], ["settled"])
        self.assertEqual(ruled[0]["epoch"], self.state["epoch"])
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertFalse([row for row in self.state["actions"].values() if row["status"] in ("reserved", "launched")])

    def test_an_epoch_bumped_after_the_sixth_failed_try_still_applies_the_ruling_of_the_ninth(self):
        self.assert_applied(*self.drive(9, 600, bump_at=6))

    def test_an_epoch_bumped_after_the_fourth_failed_try_still_applies_the_ruling_of_the_fifth(self):
        self.assert_applied(*self.drive(5, 600, bump_at=4))


class RulingAppliedAfterAnEpochBumpTests(ReopenedCaseFixture):
    """The ruling of the retried case is complete, so it is applied: its action settles `approved` and the Task moves to the
    stage the ruling names, not to the owner."""

    def assert_applied(self, drove, stage):
        tries, actions, errors = drove
        self.assertEqual(errors, [])
        ruled = [row for row in actions if row.get("evidence")]
        self.assertEqual([(row["status"], row["disposition"]) for row in ruled], [("settled", "approved")])
        self.assertEqual(ruled[0]["epoch"], self.state["epoch"])
        self.assertEqual(self.task["stage"], stage)
        self.assertFalse([row for row in self.state["actions"].values() if row["status"] in ("reserved", "launched")])

    def test_an_answer_with_a_reason_after_a_bump_after_the_sixth_failed_try_closes_the_comment_and_goes_to_completion_check(self):
        self.assert_applied(self.drive(9, 600, bump_at=6, complete=True), "verify-task-completion")

    def test_an_answer_with_a_reason_after_a_bump_after_the_fourth_failed_try_closes_the_comment_and_goes_to_completion_check(self):
        self.assert_applied(self.drive(5, 600, bump_at=4, complete=True), "verify-task-completion")

    def test_a_correction_after_a_bump_after_the_sixth_failed_try_goes_to_development(self):
        self.assert_applied(self.drive(9, 600, bump_at=6, choice=cr.CORRECT, complete=True), "development")

    def test_a_correction_after_a_bump_after_the_fourth_failed_try_goes_to_development(self):
        self.assert_applied(self.drive(5, 600, bump_at=4, choice=cr.CORRECT, complete=True), "development")


class ReopenedActionIsAFreshOneTests(ReopenedCaseFixture):
    def test_a_reopened_action_has_the_current_epoch_the_fields_of_a_reservation_and_is_what_retirement_and_acknowledgment_read(self):
        seen = {}

        def watch(state, number):
            row = [row for row in state["actions"].values() if row.get("stage") == "governor"][-1]
            seen[number] = (dict(row), state["epoch"])

        self.drive(7, 600, bump_at=4, watch=watch)
        first, _ = seen[1]
        for number in (5, 6, 7):
            row, epoch = seen[number]
            self.assertEqual((row["status"], row["epoch"]), ("reserved", epoch), number)
            self.assertEqual(set(row) - {"attempts", "lastDiagnostic"}, set(first), number)
        self.assertEqual(seen[7][1], 2)

    def test_a_reopened_try_whose_stage_budget_is_spent_is_refused_before_it_spends_a_turn_and_the_gate_takes_the_spent_route(self):
        self.drive(99, 4, step=10 ** 5)  # three failed tries: the case's action is settled without a ruling
        row = [row for row in self.state["actions"].values() if row.get("stage") == "governor"][-1]
        for index in range(5):  # the stage's other turns are taken meanwhile
            other = reserve(self.store.state, 1, "governor", "other%d" % index, 1, new_governor_measurement=True)
            acknowledge(self.store.state, other["id"], 1, "g")
            settle(self.store.state, other["id"], 1, "approved")
        evaluate = Mock(side_effect=subprocess.TimeoutExpired(["g"], 120))
        with patch("builtins.print"):
            _, state = self.store.read()
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), evaluate, clock=lambda: 10 ** 9, binding=lambda cfg: BINDING)
        self.assertFalse(evaluate.called)
        self.assertEqual((row["status"], row.get("disposition"), row.get("attempts")), ("settled", "referred-to-owner", None))
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")


class CommandExitIsAnOutageTests(ReopenedCaseFixture):
    def test_a_provider_that_exits_one_ten_times_and_then_answers_is_never_held_and_its_ruling_is_applied(self):
        tries, actions, errors = self.drive(12, 200, kind="exit", step=3600)
        self.assertEqual((tries, errors), (12, []))
        self.assertEqual([row["status"] for row in actions if row.get("evidence")], ["settled"])
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertNotIn("held", self.task.get("gateDecision") or {})

    def test_a_provider_that_always_exits_one_is_asked_with_the_growing_wait_and_named_a_process_defect_once(self):
        exits = dict(route="owner", reason="governor invocation failed", diagnostic=dict(kind="command-exit", code=1))
        asked, log = self.run_for([exits], 400, 60)
        self.assertEqual((asked, log.count("process defect")), (9, 1), log)
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")

    def test_an_operating_system_failure_is_an_outage_asked_again_for_ever_and_never_held(self):
        gone = dict(route="owner", reason="governor invocation failed", diagnostic=dict(kind="operating-system", errno=2))
        asked, _ = self.run_for([gone], 40, 10 ** 5)
        self.assertEqual(asked, 40)


class UnusableAnswerIsHeldTests(OutageFixture):
    def test_the_same_unreadable_answer_three_times_running_holds_the_gate(self):
        bad = dict(route="owner", reason="governor invocation failed", diagnostic=dict(kind="invalid-response", boundary="x"))
        asked, _ = self.run_for([bad], 40, 10 ** 5)
        self.assertEqual(asked, 3)
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")


if __name__ == "__main__":
    unittest.main()
