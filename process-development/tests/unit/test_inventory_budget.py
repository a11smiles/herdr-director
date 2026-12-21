"""A scheduled inventory answers inside its own time: members validated side by side, and what is not done in time is
reported as not ready this build."""
from contextlib import nullcontext
import subprocess
import threading
import time
import unittest

from kit.runtime import check_budget, train_candidates


from launched import past_interpreter  # noqa: E402


class Validation(unittest.TestCase):
    def setUp(self):
        self.addCleanup(check_budget.clear)
        self.rows = [(n, "%040x" % n) for n in range(1, 9)]

    def owed(self, run, **options):
        return train_candidates.security_owed(dict(root="/x"), self.rows, run=run, checkout=lambda binding: nullcontext(dict(root="/x")),
                                              **options)

    def test_members_are_validated_side_by_side_and_each_keeps_its_own_verdict(self):
        live, most, seen = [0], [0], threading.Lock()
        def run(command, **kw):
            number = int(past_interpreter(command)[1])
            with seen:
                live[0] += 1
                most[0] = max(most[0], live[0])
            time.sleep(0.2)
            with seen:
                live[0] -= 1
            lines = {3: "- needs a completed security review; securityReview is none", 5: "- the key lane is missing"}
            return subprocess.CompletedProcess(command, 1 if number in lines else 0, lines.get(number, ""), "")
        started = time.monotonic()
        found = self.owed(run)
        self.assertEqual(found, {3: "needs a completed security review; securityReview is none", 5: "the key lane is missing"})
        self.assertGreater(most[0], 1)
        self.assertLess(time.monotonic()-started, 8*0.2*0.75)       # not the sum of the eight reads
        # a member whose read fails finds nothing wrong with itself and holds no other back
        def broken(command, **kw):
            if command[1] == "2":
                raise OSError("cannot start")
            return run(command, **kw)
        self.assertEqual(sorted(self.owed(broken)), [3, 5])

    def test_what_is_not_validated_before_the_check_ends_is_not_ready_this_build(self):
        pending = "not ready this build: metadata pending"
        check_budget.start(-10)
        self.assertEqual(self.owed(lambda *a, **kw: self.fail("ran after the end")), {n: pending for n, _ in self.rows})
        check_budget.start(60)
        def slow(command, **kw):
            raise subprocess.TimeoutExpired(command, kw["timeout"])
        self.assertEqual(self.owed(slow), {n: pending for n, _ in self.rows})
        self.assertLessEqual(check_budget.limit(180), 60)
        check_budget.clear()
        self.assertEqual((check_budget.limit(180), check_budget.remaining()), (180, None))


if __name__ == "__main__":
    unittest.main()
