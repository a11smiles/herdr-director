"""A review finding that was answered, resolved and raised again is not asked of a developer for ever.

The delivery reviewer reads every head on its own, so a finding the Task answered with a reason came back round after round
(one pull request went through 22 rounds of the same line). Two things end that, and neither closes a comment on its own:
the delivery reviewer is told what the Task answered, with the answer and the head it was measured on (as the security review
is), and a finding answered three times goes once to the Governor, whose ruling that it is not required is recorded and told
to the reviewer on every later head."""
import runtime_loaded  # noqa: F401
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj, comment_rounds as cr, gate_findings, reviewer_launch
from kit.runtime.plans import read_plan, save_bytes
from test_comment_rounds import BINDING, HEAD, CommentRoundFixture
import test_launch_reviewer

OWNER, FINDING = "a11smiles", "[R3] The workflow step runs a script that the repository does not pin."
WHY = "not an issue - the criteria name no pinning"
MEASURED = "d" * 40


class StandingFixture(CommentRoundFixture):
    def packet_of(self, body=FINDING, head=MEASURED):
        return save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=head, checks=[], numbered=True, threads=[
            dict(thread="T1", path="w.yml", line=39, body=body, number=1, author=OWNER)])).encode())

    def answered(self, times, answer=WHY):
        for index in range(times):
            self.turn(f"round{index}", gateEvidence=self.packet_of(head=("%x" % (index + 1)) * 40), head=("%x" % (index + 5)) * 40,
                      answersOnly={"1": answer})
            self.state["actions"][f"round{index}"]["inputHead"] = ("%x" % (index + 1)) * 40

    def route(self, body=FINDING, line=39):
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[dict(thread="T9", path="w.yml", line=line)]))).encode())
        return gate_findings.route(BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
                                   comments=lambda binding, rows: [dict(thread="T9", path="w.yml", line=line, author=OWNER, body=body)],
                                   answers=lambda binding, base, head: {})


class StandingAskTests(StandingFixture):
    def test_a_finding_answered_three_times_goes_once_to_the_governor_as_a_standing_ruling_request(self):
        self.answered(3)
        decision = self.route()["gateDecision"]
        self.assertEqual((decision["reason"], decision["gate"]), (cr.STANDING, "threads"))
        self.assertEqual([(row["path"], row["times"]) for row in decision["standing"]], [("w.yml", 3)])

    def test_a_finding_answered_twice_or_a_different_finding_is_asked_as_before(self):
        self.answered(2)
        self.assertNotEqual(self.route().get("gateDecision", {}).get("reason"), cr.STANDING)
        self.answered(1)
        self.assertNotEqual(self.route(body="[R3] Another point entirely.").get("gateDecision", {}).get("reason"), cr.STANDING)

    def test_it_is_asked_once_whatever_the_governor_answered(self):
        self.answered(3)
        self.task["commentCases"] = [dict(digest="x", head=HEAD, round=4, unruled=True, standing=[cr.finding_key(
            dict(author=OWNER, path="w.yml", body=FINDING))])]
        self.assertNotEqual(self.route().get("gateDecision", {}).get("reason"), cr.STANDING)


class StandingRulingTests(StandingFixture):
    def rule(self, ruling, passes=1):
        self.answered(3)
        decision = self.route()["gateDecision"]
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=decision)
        with patch.object(adj, "decide_case", return_value=ruling) as decide, patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), \
                patch("builtins.print"):
            for turn in range(passes):
                _, state = self.store.read()
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda turn=turn: 10 ** 6 * (turn + 1),
                                    binding=lambda cfg: BINDING)
        return decide

    def test_the_governor_is_asked_whether_the_finding_stands_and_a_ruling_that_it_does_not_is_recorded(self):
        decide = self.rule(dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="No criterion asks for it."))
        self.assertIn("answered three times", json.loads(decide.call_args.args[3]["evidence"])["question"])
        case = self.task["commentCases"][-1]
        self.assertEqual((case["choice"], case["standing"]), (cr.ANSWER, [cr.finding_key(dict(author=OWNER, path="w.yml", body=FINDING))]))

    def test_a_ruled_out_finding_is_told_to_the_reviewer_with_the_ruling_and_is_not_asked_again(self):
        self.rule(dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="No criterion asks for it."))
        told = reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage)
        self.assertEqual([(row["path"], row["measuredAt"]) for row in told if "ruled: not required, by " in row["answer"]],
                         [("w.yml", HEAD)])
        self.assertNotEqual(self.route().get("gateDecision", {}).get("reason"), cr.STANDING)

    def test_no_ruling_leaves_the_round_as_it_was_and_the_finding_is_not_asked_again(self):
        self.rule(dict(route="owner", reason="governor invocation failed"), passes=adj.GATE_CASES)
        self.assertEqual(self.task["stage"], "development")
        self.assertTrue(self.task["commentCases"][-1]["standing"])


class StandingClosesOnlyWhatItWasAskedTests(StandingFixture):
    """A standing ruling is about the findings put to the Governor. A first-time defect in the same packet was never ruled on."""
    DEFECT = "[R3] The token is compared with == (a real defect, first raised here)."

    def mixed(self):
        self.answered(3)
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[
            dict(thread="TF", path="w.yml", line=39), dict(thread="TD", path="auth.py", line=4)]))).encode())
        rows = [dict(thread="TF", path="w.yml", line=39, author=OWNER, body=FINDING),
                dict(thread="TD", path="auth.py", line=4, author=OWNER, body=self.DEFECT)]
        return gate_findings.route(BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
                                   comments=lambda binding, found: rows, answers=lambda binding, base, head: {})

    def test_the_defect_beside_a_standing_finding_is_not_resolved_by_the_ruling_and_is_still_owed(self):
        decision = self.mixed()["gateDecision"]
        self.assertEqual([row["path"] for row in decision["standing"]], ["w.yml"])
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=decision)
        close = Mock(return_value=True)
        ruling = dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="No criterion asks for it.")
        with patch.object(adj, "decide_case", return_value=ruling), patch("kit.runtime.stop_rulings.close_comment", close), patch("builtins.print"):
            _, state = self.store.read()
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: 10 ** 6, binding=lambda cfg: BINDING)
        self.assertEqual([call.args[3] for call in close.call_args_list], ["TF"])
        self.assertNotEqual(self.task["stage"], "verify-task-completion")
        self.assertEqual(self.task["stage"], "development")
        owed = json.loads(read_plan(self.storage, self.task["gateCorrection"]["digest"]))
        self.assertEqual([row["thread"] for row in owed["threads"]], ["TD"])
        self.assertEqual([row["number"] for row in owed["threads"]], [1])


class StandingRulingIsPerFindingTests(StandingFixture):
    """An answered case lists only the comments its ruling closed; one ruling is asked and given for one finding."""
    DEFECT = StandingClosesOnlyWhatItWasAskedTests.DEFECT
    SECOND = "[R2] Add a retry around the upload."
    ANSWER = dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="No criterion asks for it.")

    def rule(self, rows, ruling):
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[
            dict(thread=row["thread"], path=row["path"], line=row["line"]) for row in rows]))).encode())
        decision = gate_findings.route(BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
                                       comments=lambda binding, found: rows, answers=lambda binding, base, head: {})["gateDecision"]
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=decision)
        close = Mock(return_value=True)
        with patch.object(adj, "decide_case", return_value=ruling), patch("kit.runtime.stop_rulings.close_comment", close), patch("builtins.print"):
            _, state = self.store.read()
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: 10 ** 6, binding=lambda cfg: BINDING)
        return decision, close

    def finding(self, thread, path, line, body):
        return dict(thread=thread, path=path, line=line, author=OWNER, body=body)

    def test_a_defect_nobody_ruled_on_is_in_no_answered_list_and_has_no_tally_from_the_ruling(self):
        self.answered(3)
        rows = [self.finding("TF", "w.yml", 39, FINDING), self.finding("TD", "auth.py", 4, self.DEFECT)]
        self.rule(rows, self.ANSWER)
        defect = cr.finding_key(rows[1])
        before = cr.answered_before(BINDING, self.state, 1, self.task, self.storage, answers=lambda *a: {})
        self.assertEqual([row["thread"] for row in before if row["thread"] in ("TF", "TD")], ["TF"])
        self.assertEqual([row["path"] for row in before if cr.finding_key(row) == defect], [])
        told = reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage)
        self.assertEqual([row["path"] for row in told if row["path"] == "auth.py"], [])
        self.assertEqual([row["path"] for row in told if "ruled: not required" in row["answer"]], ["w.yml"])
        self.assertEqual(cr.standing(before, [dict(rows[1])], self.task), [])

    def test_two_standing_findings_are_ruled_one_case_each_and_the_one_not_ruled_stays_open(self):
        for index in range(3):
            packet = save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=("%x" % (index + 1)) * 40, checks=[], numbered=True, threads=[
                dict(thread="TF", path="w.yml", line=39, body=FINDING, number=1, author=OWNER),
                dict(thread="TG", path="x.yml", line=3, body=self.SECOND, number=2, author=OWNER)])).encode())
            self.turn(f"two{index}", gateEvidence=packet, head=("%x" % (index + 5)) * 40, answersOnly={"1": WHY, "2": WHY})
            self.state["actions"][f"two{index}"]["inputHead"] = ("%x" % (index + 1)) * 40
        rows = [self.finding("TF", "w.yml", 39, FINDING), self.finding("TG", "x.yml", 3, self.SECOND)]
        decision, close = self.rule(rows, self.ANSWER)
        self.assertEqual([row["path"] for row in decision["standing"]], ["w.yml"])
        self.assertEqual([call.args[3] for call in close.call_args_list], ["TF"])
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertEqual((self.task["gateDecision"]["reason"], [row["path"] for row in self.task["gateDecision"]["standing"]]),
                         (cr.STANDING, ["x.yml"]))
        self.assertEqual([row["thread"] for row in cr.answered_before(BINDING, self.state, 1, self.task, self.storage, answers=lambda *a: {})
                          if row["thread"] == "TG" and row["answer"].startswith("Governor ruling")], [])


class DeliveryReviewerToldTests(unittest.TestCase):
    """The launch fixture of the delivery reviewer's own tests, used as it stands (not inherited: its tests run once, there)."""
    def setUp(self):
        test_launch_reviewer.LaunchReviewerTests.setUp(self)

    def launch(self, **changes):
        return test_launch_reviewer.LaunchReviewerTests.launch(self, **changes)

    def test_the_delivery_reviewer_is_given_what_the_task_answered_and_the_head_it_was_measured_on(self):
        storage = self.archive.with_suffix(".pr-evidence")
        digest = save_bytes(storage, json.dumps(dict(gate="threads", pr=4, head=MEASURED, threads=[
            dict(thread="T1", path="w.yml", line=39, body=FINDING, author=OWNER)])).encode())
        task = dict(commentCases=[dict(digest=digest, head=HEAD, round=3, choice=cr.ANSWER, statement="No criterion asks for it.")])
        self.store.state["tasks"] = {"7": task}
        with patch.object(reviewer_launch, "launch_argv", return_value=["x"]) as argv:
            self.launch()
        args, _ = self.delivered[0]
        with patch.object(reviewer_launch, "send_reviewer", return_value="terminal") as send:
            args[5](dict(id="x"))
        told = json.loads(send.call_args.args[7]["packet.json"])["answered"]
        self.assertEqual([(row["path"], row["line"], row["measuredAt"]) for row in told], [("w.yml", 39, MEASURED)])
        self.assertIn("packet.answered", argv.call_args.args[2])

    def test_a_task_with_nothing_answered_gets_its_packet_unchanged(self):
        self.launch()
        args, _ = self.delivered[0]
        with patch.object(reviewer_launch, "send_reviewer", return_value="terminal") as send:
            args[5](dict(id="x"))
        self.assertNotIn("answered", json.loads(send.call_args.args[7]["packet.json"]))


if __name__ == "__main__":
    unittest.main()
