"""Restart injection: the broker is killed right after each journal append of a clean run and started again from the journal
as it stood at that point (no memory of its own survives). The continued run must reach the end state the uninterrupted run
reaches, with no sweep raising and no Task left without an owner.

Each violation is `VIOLATION [<scenario>] restart after journal append #<n> (pass <p>, <function>) <what>`.
FI_OUT=<file> writes them, FI_JOBS=<n> sets worker processes (default 4), FI_SKIP=<n> takes every n-th append."""
import multiprocessing
import os
import unittest

from fault_harness import Run
from scenarios_fi import Fresh, Merged, Outage
from test_fault_injection import describe, differing

SCENARIOS = [Merged(), Fresh()]
LENGTH = {"recorded-stalls": 12, "fresh-task-to-ready": 50}
CONTROL = {}


def one(args):
    index, number = args
    scenario, control = SCENARIOS[index], CONTROL[index]
    total = LENGTH[scenario.name]
    killed = Run(scenario, total, kill_at=number).go()
    if killed.killed is None:
        return []
    snapshot = killed.killed
    where = "restart after journal append #%d (pass %d, %s)" % (number, snapshot[3], snapshot[4])
    resumed = Run(scenario, total, resume=(snapshot, killed.carry)).go()
    out = []
    for position, failed in enumerate(resumed.failed):
        if failed:
            out.append("sweep %s raised %s" % (failed[0][0], failed[0][1]))
            break
    end, clean = resumed.projections[-1], control.projections[-1]
    # Turn history may differ (a lost turn is sent again); where each Task stands, and whether it holds a team, may not.
    stand = lambda found: {issue: (row["stage"], row["team"], row["landed"]) for issue, row in found.items()}
    if stand(end) != stand(clean):
        off = [i for i in set(end) | set(clean) if stand(end).get(i) != stand(clean).get(i)]
        out.append("the continued run ends elsewhere than the uninterrupted run: %s" % (describe(end, clean, off[0]) if off else "?"))
    more = [item for item in resumed.unowned[-1] if item not in control.unowned[-1]]
    if more:
        out.append("seat held with no owner of the next step: %s" % more[:3])
    return ["VIOLATION [%s] %s %s" % (scenario.name, where, what) for what in out]


def collect():
    jobs, skip, work = int(os.environ.get("FI_JOBS", "4")), int(os.environ.get("FI_SKIP", "1")), []
    for index, scenario in enumerate(SCENARIOS):
        CONTROL[index] = Run(scenario, LENGTH[scenario.name]).go()
        work += [(index, n) for n in range(1, CONTROL[index].appends + 1) if n % skip == 0]
    rows = []
    with multiprocessing.get_context("fork").Pool(jobs) as pool:
        for found in pool.imap_unordered(one, work, chunksize=4):
            rows += found
    return sorted(set(rows)), len(work)


class Restart(unittest.TestCase):
    def test_a_restart_after_any_journal_write_converges(self):
        lines, runs = collect()
        if os.environ.get("FI_OUT"):
            open(os.environ["FI_OUT"], "w").write("\n".join(lines) + "\n")
        print("\n%d restarts, %d violations" % (runs, len(lines)))
        self.assertEqual(lines, [], "\n" + "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
