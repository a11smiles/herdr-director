import unittest
from unittest.mock import Mock, patch

from kit.runtime.train_candidates import train_inventory
from test_train_candidates import TrainCandidateTests as Fixture


class HeadMovedOnlyByABaseMerge(Fixture):
    """Spec (F2): a Ready member whose head moved after its Ready verdict ONLY because the default branch was merged
    into it (the new head's parents are the verified head and a default-branch commit) rejoins the next build with no new
    review cycle. Live: #761 moved 408c72 -> 3e651a and was left out of #815 for a full cycle (developer, conformance,
    QA, completion, security, delivery review; more than 2 h); #724 has been `head-moved` for 10 h.
    `train_inventory` takes `moved(pr, ready_head, head)` returning True when the move is a clean base merge; it is a
    new keyword, so on base the call fails."""
    def test_a_member_moved_only_by_a_base_merge_stays_a_candidate(self):
        ready, moved = "a" * 40, self.pull(9)
        node = self.task(1, [moved], ["Ready at " + ready])
        board = dict(items=[dict(issue=1, node=node["id"])], project="P", status="Ready")
        with patch("kit.runtime.train_candidates.status_queue", return_value=board):
            result = train_inventory(self.binding, "Ready", read=Mock(side_effect=[dict(data=dict(nodes=[node]))]),
                                     comments=lambda b, pr, read: 0, metadata=lambda b, rows: {},
                                     moved=lambda pr, was, now: (pr, was, now) == (9, ready, moved["headRefOid"]))
        self.assertEqual([row["pr"] for row in result["candidates"]], [9])

    def test_a_member_whose_head_moved_for_any_other_reason_is_still_left_out(self):
        ready, moved = "a" * 40, self.pull(9)
        node = self.task(1, [moved], ["Ready at " + ready])
        board = dict(items=[dict(issue=1, node=node["id"])], project="P", status="Ready")
        with patch("kit.runtime.train_candidates.status_queue", return_value=board):
            result = train_inventory(self.binding, "Ready", read=Mock(side_effect=[dict(data=dict(nodes=[node]))]),
                                     comments=lambda b, pr, read: 0, metadata=lambda b, rows: {},
                                     moved=lambda pr, was, now: False)
        self.assertEqual([row["reason"] for row in result["excluded"]], ["head-moved"])


del Fixture
if __name__ == "__main__":
    unittest.main()
