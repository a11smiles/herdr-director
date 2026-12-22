"""A member is returned to the author of its description only after the process rewrote its block and the same kind of
refusal is still there: the memory is the member's successful rewrite for that kind, not the train's pass counter."""
import runtime_loaded  # noqa: F401
import unittest

from kit.runtime import metadata_owners as owners

UNEARNED = 'agent "qa-x" carries time, tokens or sessions but no commits or lines (sessions)'
UNNAMED = 'assessments.risk.assessor "unknown" is neither an agents[].id nor human:@<handle>'


def prepared(lines, pr=9):
    return dict(next="repair-included-metadata", invalidMetadata=[pr], blockedMembers=[dict(pr=pr, issue=7, head="a" * 40, reasons=lines)])


class RewriteMemoryTests(unittest.TestCase):
    def test_a_rewrite_that_failed_is_tried_again_and_not_counted_as_the_rewrite(self):
        calls = []

        def failing(cfg, state, binding, member, fence):
            calls.append(1)
            raise OSError("gh: connection reset")
        first = owners.settle({}, {}, {}, prepared([UNEARNED]), {}, repair=failing)
        second = owners.settle({}, {}, {}, prepared([UNEARNED]), first, repair=failing)
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(second.get("next"), "drop-failed-member-checks")

    def test_a_kind_first_seen_on_a_later_pass_is_rewritten_before_the_author_is_asked(self):
        calls = []
        written = lambda *rest: calls.append(1) or "repaired"
        first = owners.settle({}, {}, {}, prepared([UNNAMED]), {}, repair=written)
        second = owners.settle({}, {}, {}, prepared([UNEARNED]), first, repair=written)
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(second.get("next"), "drop-failed-member-checks")

    def test_the_same_kind_still_refused_after_a_successful_rewrite_goes_to_the_author(self):
        written = lambda *rest: "invalid"
        first = owners.settle({}, {}, {}, prepared([UNEARNED]), {}, repair=written)
        second = owners.settle({}, {}, {}, prepared([UNEARNED]), first, repair=written)
        self.assertEqual(second["next"], "drop-failed-member-checks")
        self.assertEqual(second["failedMembers"]["9"]["owner"], owners.AUTHOR)
