"""Long run over a backlog: 8 Tasks in 2 Requirements with blockers and a product Question, seat cap 3, a fake GitHub (pull
requests, hosted checks with failures and zero-step jobs, review threads, a Copilot review 7 minutes after every push), a train
slot every 12 simulated hours, a scripted misbehaving team, random outages across slots, a broker restart at a random journal
append and main moving. 48 simulated hours, 20 seeds. Every violation is one line with seed, simulated time, Task, invariant and
the last log lines for that Task. The stubs are listed in backlog_world.py: each is a hole in what this proves.
FI_SEEDS=<n> (default 20), FI_HOURS=<n> (default 48), FI_JOBS=<n> (default 4), FI_OUT=<file>, FI_REPORT=<file> for the stub report."""
import json
import multiprocessing
import os
import time
import unittest

from backlog_sim import Sim


def seed_run(seed):
    began = time.time()
    sim = Sim(seed, int(os.environ.get("FI_HOURS", "48")))
    try:
        lines = sim.run()
    except BaseException as error:
        lines = ["VIOLATION seed=%d t=- task=- I1 the run aborted: %s: %s" % (seed, type(error).__name__, str(error)[:300])]
        import traceback
        lines.append("TRACE seed=%d %s" % (seed, traceback.format_exc()[-600:].replace("\n", " | ")))
    return seed, lines, getattr(sim, "stub_report", {}), time.time() - began


class LongRunBacklog(unittest.TestCase):
    def test_two_days_of_a_backlog_with_everything_going_wrong(self):
        seeds = range(1, int(os.environ.get("FI_SEEDS", "20")) + 1)
        with multiprocessing.get_context("fork").Pool(int(os.environ.get("FI_JOBS", "4"))) as pool:
            results = pool.map(seed_run, seeds)
        lines = [line for _, found, _, _ in results for line in found]
        if os.environ.get("FI_OUT"):
            open(os.environ["FI_OUT"], "w").write("\n".join(lines) + "\n")
        if os.environ.get("FI_REPORT"):
            open(os.environ["FI_REPORT"], "w").write(json.dumps([dict(seed=s, seconds=round(t), **r) for s, _, r, t in results], indent=1, default=str))
        self.assertEqual(lines, [], "\n" + "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
