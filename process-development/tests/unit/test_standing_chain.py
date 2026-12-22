"""Findings that stand together are ruled one after another as one chain, and a chain is one round of the Task.

The round count is what the round limit measures. A chain of standing cases answered by the Governor used to count each
case as a round, so two standing findings of the repository's automated reviewer put the next head's first-time comment
past the limit (closed with the limit's text, no Governor, no developer), and the third finding of one chain was closed
by the limit before the Governor was asked."""
import runtime_loaded  # noqa: F401
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj, comment_rounds as cr, gate_findings
from kit.runtime.plans import read_plan, save_bytes
from test_comment_rounds import BINDING, HEAD
from test_standing_findings import StandingFixture, WHY

BOT = "copilot-pull-request-reviewer[bot]"
ANSWER = lambda tag: dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="RULING-" + tag)


class ChainFixture(StandingFixture):
    def rows(self, names="FGH", author=BOT):
        return [dict(thread="T" + name, path=name + ".yml", line=3, author=author, body="finding " + name) for name in names]

    def prior(self, rows, times=3, key="g"):
        for index in range(times):
            packet = save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=("%x" % (index + 1)) * 40, checks=[], numbered=True,
                                threads=[dict(row, number=number) for number, row in enumerate(rows, 1)])).encode())
            self.turn(f"{key}{index}", gateEvidence=packet, head=("%x" % (index + 5)) * 40,
                      answersOnly={str(number): WHY for number in range(1, len(rows) + 1)})
            self.state["actions"][f"{key}{index}"]["inputHead"] = ("%x" % (index + 1)) * 40

    def decide(self, rows):
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[
            dict(thread=row["thread"], path=row["path"], line=row["line"]) for row in rows]))).encode())
        return gate_findings.route(BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
                                   comments=lambda binding, found: rows, answers=lambda binding, base, head: {})

    def work(self, rows, rulings, passes=12):
        """Route the round and run the adjudication until the decision is gone; the paths the Governor was asked about."""
        decision = self.decide(rows)["gateDecision"]
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=decision)
        asked, rulings = [], iter(rulings)

        def governor(store, machine, epoch, packet, *rest, **keywords):
            asked.append([found["path"] for found in json.loads(packet["evidence"]).get("standingFindings", [])])
            return next(rulings)

        with patch.object(adj, "decide_case", side_effect=governor), patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), \
                patch("builtins.print"):
            for turn in range(passes):
                _, state = self.store.read()
                if "gateDecision" not in state["tasks"]["1"] or state["tasks"]["1"]["stage"] != "adjudicate-delivery-gate":
                    break
                try:
                    adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda turn=turn: 10 ** 6 * (turn + 1),
                                        binding=lambda cfg: BINDING)
                except StopIteration:
                    break
        return decision, asked


class ChainedStandingCasesAreOneRoundTests(ChainFixture):
    def test_two_chained_standing_findings_leave_the_next_heads_first_comment_in_the_round_it_always_had(self):
        rows = self.rows("FG")
        self.prior(rows)
        before = cr.rounds(self.state, 1, self.task, self.storage)
        decision, asked = self.work(rows, [ANSWER("F"), ANSWER("G")])
        self.assertEqual(asked, [["F.yml"], ["G.yml"]])
        self.assertEqual(cr.rounds(self.state, 1, self.task, self.storage), before + 1)
        new = [dict(thread="TN", path="new.py", line=1, author=BOT, body="a brand new comment on the next head")]
        fresh = self.decide(new)["gateDecision"]
        self.assertEqual((fresh["reason"], fresh["round"]), (cr.REASON, before + 2))
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=fresh)
        with patch.object(adj, "decide_case", return_value=ANSWER("N")) as governor, patch("builtins.print"), \
                patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)):
            self.adjudicate()
        self.assertEqual(governor.call_count, 1)
        self.assertFalse(any(row.get("bound") for row in self.task.get("commentCases", [])))

    def test_every_standing_finding_of_a_chain_gets_its_own_governor_ruling_whatever_the_limit(self):
        rows = self.rows("FGH")
        self.prior(rows)
        decision, asked = self.work(rows, [ANSWER("F"), ANSWER("G"), ANSWER("H")])
        self.assertEqual(asked, [["F.yml"], ["G.yml"], ["H.yml"]])
        self.assertEqual([row.get("bound") for row in self.task["commentCases"]], [None, None, None])
        self.assertEqual([row["round"] for row in self.task["commentCases"]], [decision["round"]] * 3)
        told = self.told()
        self.assertEqual({row["path"] for row in told if row["answer"].startswith("Governor ruling: ruled: not required")},
                         {"F.yml", "G.yml", "H.yml"})

    def told(self):
        return cr.answered_before(BINDING, self.state, 1, self.task, self.storage, answers=lambda *a: {})

    def adjudicate(self):
        _, state = self.store.read()
        adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: 10 ** 7, binding=lambda cfg: BINDING)


if __name__ == "__main__":
    unittest.main()
