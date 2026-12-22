"""One round of the automated reviewer counts once, whichever mix of Governor cases and developer turns answered it.

A standing finding ruled by the Governor counted one round and the developer's turn for the rest of the same packet
counted another, so the next head's brand-new comment was past the limit and was closed with the limit's text: no
Governor, no developer. A standing finding past the limit is never closed by a Governor that could not be reached."""
import runtime_loaded  # noqa: F401
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj, comment_rounds as cr
from kit.runtime.plans import read_plan
from test_standing_chain import BOT, ChainFixture, WHY, ANSWER
from test_comment_rounds import BINDING

CORRECT = lambda tag: dict(route="implement", choice=cr.CORRECT, criterion="AC1", closure="STANDS-" + tag)
NONE = dict(route="owner", reason="governor invocation failed")
NEW = [dict(thread="TN", path="new.py", line=1, author=BOT, body="a brand new first-time comment on the next head")]
EXPECTED_NEW_ROUND = 5      # three rounds before, this reviewer round counts once, the new comment is the fifth


class RoundOnceFixture(ChainFixture):
    def develop(self, key):
        """The developer's turn for what the Governor sent on: answers every comment of the correction it was given."""
        digest = self.task["gateCorrection"]["digest"]
        owed = len(json.loads(read_plan(self.storage, digest))["threads"])
        self.turn(key, gateEvidence=digest, head="9" * 40, answersOnly={str(n): WHY for n in range(1, owed + 1)})
        for name in ("gateCorrection", "gateDecision"):
            self.task.pop(name, None)
        self.task.update(stage="verify-task-completion", correction=None)

    def next_head_round(self):
        return self.decide(NEW)["gateDecision"]["round"]


class OneReviewerRoundTests(RoundOnceFixture):
    def test_a_standing_finding_ruled_and_a_first_time_comment_sent_to_the_developer_are_one_round(self):
        standing = self.rows("F")
        self.prior(standing)
        first_time = dict(thread="TX", path="x.py", line=1, author=BOT, body="first-time comment X")
        self.work(standing + [first_time], [ANSWER("F")])
        self.assertEqual(self.task["stage"], "development")
        self.develop("devx")
        self.assertEqual(self.next_head_round(), EXPECTED_NEW_ROUND)

    def test_a_standing_finding_ruled_not_required_and_another_corrected_are_one_round(self):
        both = self.rows("FG")
        self.prior(both)
        self.work(both, [ANSWER("F"), CORRECT("G")])
        self.assertEqual(self.task["stage"], "development")
        self.develop("devg")
        self.assertEqual(self.next_head_round(), EXPECTED_NEW_ROUND)

    def test_a_standing_finding_ruled_and_the_next_one_left_without_a_ruling_are_one_round(self):
        both = self.rows("FG")
        self.prior(both)
        self.work(both, [ANSWER("F")] + [NONE] * 9)
        self.assertEqual(self.task["stage"], "development")
        self.develop("devg")
        # The round before was the Governor's and returned no ruling: the next head's comment goes to the developer as
        # always (comment_rounds.owed), so no decision exists; the rounds counted are the four of one reviewer round.
        self.assertEqual(cr.rounds(self.state, 1, self.task, self.storage), EXPECTED_NEW_ROUND - 1)
        routed = self.decide(NEW)
        self.assertNotIn("gateDecision", routed)
        self.assertEqual((routed["stage"], bool(routed["correction"])), ("development", True))


class UnreachableGovernorIsNoRulingTests(RoundOnceFixture):
    def test_a_standing_finding_past_the_limit_is_never_closed_by_a_governor_that_cannot_be_reached(self):
        standing = self.rows("F")
        self.prior(standing)
        self.prior(self.rows("Q"), times=2, key="q")
        decision, asked = self.work(standing, [NONE] * 9)
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertFalse([row for row in self.task.get("commentCases", []) if row.get("bound")])
        self.assertGreaterEqual(len(asked), 4)
        self.assertEqual(self.task["gateDecision"]["standing"][0]["path"], "F.yml")
