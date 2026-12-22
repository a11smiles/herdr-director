"""The journal reads of one broker pass are bounded: a seating pass over four queued entries and an idle pass each read the
journal a bounded number of times, whatever the number of candidates.

Measured on a rehearsal of the whole pass (every service of the world, GitHub stubbed): the first pass 67-83 reads, an idle pass
43-65, the largest single call site 4-8 (a read made through `journal.look` counts for the site that called it). A thousand reads in a live minute are the services' once-a-second polls, not one
service repeating itself; a call site that starts reading per candidate or per entry breaks these bounds."""
import collections
import tempfile
import traceback
import unittest

from test_seats_fill_in_one_pass import waiting

FIRST_PASS, IDLE_PASS, ONE_SITE = 120, 90, 10


def is_look(frame):
    """`journal.look` is the one function every read-only call site goes through when the store has no `view`: a read is the
    site's that called it, not `look`'s (by function and module, never by line)."""
    return frame.name == "look" and frame.filename.endswith("/runtime/journal.py")


class ReadBoundTests(unittest.TestCase):
    def test_a_pass_that_seats_four_entries_and_the_passes_after_it_read_the_journal_a_bounded_number_of_times(self):
        from liveness_world import two_iterations
        with tempfile.TemporaryDirectory() as root:
            world = two_iterations(root, ready=False)
            world.seats = 6
            waiting(world, [451, 452, 453, 454])
            sites, real = collections.Counter(), world.store.read
            def counting():
                frames = [f for f in traceback.extract_stack()[:-1] if "/runtime/" in f.filename and not is_look(f)]
                site = frames[-1] if frames else None
                sites["%s:%d %s" % (site.filename.rsplit("/", 1)[-1], site.lineno, site.name) if site else "outside the kit"] += 1
                return real()
            world.store.read = counting
            counts = []
            with world.installed():
                for _ in range(3):
                    sites.clear()
                    self.assertEqual(world.step(60), [])
                    counts.append((sum(sites.values()), max(sites.values())))
            self.assertLessEqual(counts[0][0], FIRST_PASS, counts)
            self.assertLessEqual(max(count for count, _ in counts[1:]), IDLE_PASS, counts)
            self.assertLessEqual(max(biggest for _, biggest in counts), ONE_SITE, counts)

    def test_more_candidates_on_the_board_do_not_add_reads_per_candidate(self):
        from liveness_world import two_iterations
        reads = []
        for extra in (0, 12):
            with tempfile.TemporaryDirectory() as root:
                world = two_iterations(root, ready=False)
                world.seats = 2
                world.more = [dict(issue=n, status="Todo", parent=70, item="ITEM_%d" % n, iteration="MVP1") for n in range(601, 601 + extra)]
                counted, real = [0], world.store.read
                def counting():
                    counted[0] += 1
                    return real()
                world.store.read = counting
                with world.installed():
                    world.step(60)
                reads.append(counted[0])
        self.assertLessEqual(reads[1] - reads[0], 12, reads)


if __name__ == "__main__":
    unittest.main()
