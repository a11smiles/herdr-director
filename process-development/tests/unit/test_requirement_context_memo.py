"""Reading a Requirement and its Tasks takes up to a minute: selection asks for it again for every blocker of every pass."""
import unittest
from unittest.mock import patch

from kit.runtime import requirement_context


class RecentContext(unittest.TestCase):
    def setUp(self):
        self.addCleanup(requirement_context.CONTEXT_MEMO.clear)

    def test_a_requirement_read_a_moment_ago_is_not_read_again_until_it_is_stale(self):
        binding, now = dict(slug="o/r"), [1000.0]
        reads = []
        def read(_, number):
            reads.append(number)
            return dict(number=number, tasks=[dict(number=1)], digest="d%d" % len(reads))
        with patch.object(requirement_context, "requirement_context", read):
            first = requirement_context.recent_context(binding, 479, clock=lambda: now[0])
            first["tasks"].append("changed by the caller")
            now[0] += 299
            again = requirement_context.recent_context(binding, 479, clock=lambda: now[0])
            requirement_context.recent_context(binding, 132, clock=lambda: now[0])
            now[0] += 2
            stale = requirement_context.recent_context(binding, 479, clock=lambda: now[0])
        # one read for each Requirement, a copy each time, and a new read once the first has gone stale
        self.assertEqual((reads, again["digest"], again["tasks"], stale["digest"]), ([479, 132, 479], "d1", [dict(number=1)], "d3"))
