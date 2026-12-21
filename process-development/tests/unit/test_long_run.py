"""A long seeded run: the fresh Task path driven for a simulated day of one-minute passes by a team that behaves badly from a
seeded script (misses a turn, dies mid-turn, sends a malformed receipt, hands back nothing) with random third-party outage
windows (see Outage). Twenty seeds. The first violated assertion of each seed is printed as
`VIOLATION seed=<n> <assertion> <what>` and the test fails listing them.

Assertions: the Task reaches complete; never more than 3 leads at once; no sweep raises; no seat held with no owner of the
next step; no owner Alert; no developer turn, refusal count or Governor case recorded because of an outage.
Not covered here (the in-process world has one Task and no train): backlog of many Tasks, Copilot comments, train slots.
FI_SEEDS=<n> seeds (default 20), FI_PASSES=<n> passes (default 1440), FI_OUT=<file>."""
import os
import random
import re
import unittest

from fault_harness import Run, unowned
from scenarios_fi import Outage, lw

OWNER = re.compile(r"owner Alert|Alert for the owner|asks the owner|raised an alert|one Alert", re.I)
PARK = re.compile(r"defect in the process|Governor ruling|process repair|stopped for a Governor", re.I)


class Long(Outage):
    def __init__(self, seed, passes):
        self.seed, self.passes = seed, passes
        rng = random.Random(seed)
        self.windows = [(rng.randrange(1, max(2, passes // 3)), rng.randrange(3, 14)) for _ in range(rng.randrange(1, 3))]
        self.start, self.length = self.windows[0]
        self.name = "long-%d" % seed
        self.rng = random.Random(seed * 7919)
        self.leads = 0

    def down(self, world):
        return any(a <= world.passno < a + n for a, n in self.windows)

    def one_pass(self, world):
        world.passno += 1
        failed = world.step(60)
        state = world.store.state
        self.leads = max(self.leads, sum(1 for r in state["actions"].values() if r["stage"] == "issue-team" and r["status"] in ("reserved", "launched", "acknowledged")))
        outage = self.down(world)
        reviewer = world.stage() in ("conformance", "qa", "completion", "security", "plan", "refinement")
        roll = self.rng.random()
        if outage and reviewer:
            return failed
        try:
            if roll < 0.15:
                return failed  # a turn missed
            if roll < 0.20:  # a worker dies mid-turn: its terminal is gone
                for row in state["actions"].values():
                    if row["stage"] != "issue-team" and row["status"] in ("launched", "acknowledged") and row.get("terminal"):
                        world.closed.add(row["terminal"])
                        break
                return failed
            if roll < 0.25:  # a malformed receipt
                out = [r for r in state["actions"].values() if r["stage"] != "issue-team" and r["status"] in ("launched", "acknowledged")]
                if out:
                    try:
                        world.channel.broker.admit(dict(schema=1, operation="settle", project=state["project"], issue=out[0]["issue"],
                                                        stage=out[0]["stage"], cause=out[0]["id"], epoch=state["epoch"], target="approved",
                                                        head="not-a-sha", assessment=17))
                    except Exception:
                        pass
                return failed
            world.team_acts()
        except Exception:
            pass
        return failed


def judge(seed, scenario, run):
    """Every distinct violated assertion of the seed, the first in the order of the run first."""
    found, state = [], run.state
    task = state["tasks"].get("700") or {}
    raised = {}
    for number, failed in enumerate(run.failed, 1):
        for sweep, error in failed:
            raised.setdefault("sweep %s raised %s" % (sweep, error.split(":")[0]), number)
    found += ["pass %d: %s" % (number, text) for text, number in sorted(raised.items(), key=lambda kv: kv[1])]
    if scenario.leads > 3:
        found.append("%d leads at once" % scenario.leads)
    for number, held in enumerate(run.unowned, 1):
        if held:
            found.append("pass %d: %s" % (number, held[:2]))
            break
    for line in run.log:
        if OWNER.search(line):
            found.append("owner Alert: %s" % " ".join(line.split())[:200])
            break
    if task.get("governorRulings") or task.get("ownerDecision"):
        found.append("Task #700 parked: %s" % str(task.get("ownerDecision") or task.get("governorRulings"))[:200])
    for line in run.log:
        if PARK.search(line):
            found.append("process defect/park: %s" % " ".join(line.split())[:200])
            break
    if task.get("stage") not in ("complete", "done"):
        found.append("after %d passes Task #700 is at %s, not complete (outage windows %s)" % (len(run.projections), task.get("stage"), scenario.windows))
    return found


def seed_run(seed):
    passes = int(os.environ.get("FI_PASSES", "1440"))
    scenario = Long(seed, passes)
    run = Run(scenario, passes).go()
    found = judge(seed, scenario, run)
    return "VIOLATION seed=%d first: %s%s" % (seed, found[0], (" || also: " + " ; ".join(found[1:])) if found[1:] else "") if found else None


class LongRun(unittest.TestCase):
    def test_a_day_with_bad_workers_and_outages(self):
        import multiprocessing
        seeds = range(1, int(os.environ.get("FI_SEEDS", "20")) + 1)
        with multiprocessing.get_context("fork").Pool(int(os.environ.get("FI_JOBS", "4"))) as pool:
            lines = [line for line in pool.map(seed_run, seeds) if line]
        if os.environ.get("FI_OUT"):
            open(os.environ["FI_OUT"], "w").write("\n".join(lines) + "\n")
        self.assertEqual(lines, [], "\n" + "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
