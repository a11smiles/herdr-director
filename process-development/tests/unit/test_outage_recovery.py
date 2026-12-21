"""Third-party outages with recovery: for a window of passes hosted check jobs fail without starting, GitHub answers 502 or a
rate limit to every read, the automated reviewer never reviews and the terminal host is unreachable; then all recover.

During the window: no developer turn is spent, no refusal is counted against a worker, no Governor case, no park, no owner
Alert, and no log line is repeated. After it: the Task reaches the end state of the run without an outage within BOUND
passes. Each violation is a line `VIOLATION [<window>] <what>`. FI_OUT=<file> also writes them."""
import os
import re
import unittest

from fault_harness import Run
from scenarios_fi import Fresh, Outage

BOUND = 25
WINDOWS = [(4, 6), (10, 8), (15, 8), (17, 10), (19, 12), (26, 8)]
OWNER = re.compile(r"Alert asks the owner|Alert for the owner|raised an Alert|Alert to the owner", re.I)
BILLING = re.compile(r"GitHub Actions is not starting jobs.*Alert asks the owner")
PARK = re.compile(r"defect in the process|Governor|process repair|parked|stopped for|gave up|giving up|yielded", re.I)


def shape(line):
    return re.sub(r"[0-9a-f]{12,}|\d+", "N", " ".join(line.split()))


def developer_turns(state):
    return sum(1 for row in state["actions"].values() if row.get("stage") == "development")


def judge(window, run, control, outage):
    start, length = window
    out = []
    state = run.state
    refused = [row["id"][:8] for row in state["actions"].values() if row.get("receiptRefusal")]
    if refused:
        out.append("a refusal was counted against worker turn(s) %s" % refused[:3])
    task = state["tasks"].get("700") or {}
    for field in ("governorRulings", "ownerDecision"):
        if task.get(field):
            out.append("Task #700 carries %s after the outage: %s" % (field, str(task[field])[:160]))
    if task.get("stage") == "owner-decision":
        out.append("Task #700 is parked in owner-decision")
    mid = run.projections[min(start + length - 2, len(run.projections) - 1)]
    before = run.projections[max(start - 2, 0)]
    spent = sum(1 for r in mid["700"]["rows"] if r[0] == "development") - sum(1 for r in before["700"]["rows"] if r[0] == "development")
    if spent > 0:
        out.append("%d developer turn(s) were spent during the outage" % spent)
    fresh = [line for line in run.log if line not in set(control.log)]
    # The one owner Alert an outage may raise is the Actions-billing Alert: exactly one per outage, withdrawn on recovery.
    said = [line for line in run.log if BILLING.search(line)]
    if len(said) > 1:
        out.append("%d Actions-billing Alerts were raised in one outage (exactly one expected)" % len(said))
    other = [line for line in fresh if OWNER.search(line) and not BILLING.search(line)]
    if other:
        out.append("an owner Alert other than the Actions-billing one: %s" % " ".join(other[0].split())[:200])
    if said:
        cond = state.get("hostRefused") or {}
        if not cond.get("clearedAt") or not any("Alert is withdrawn" in line for line in run.log):
            out.append("the Actions-billing Alert was not withdrawn after recovery (hostRefused: %s)" % str(cond)[:160])
    parks = [line for line in fresh if PARK.search(line)]
    if parks:
        out.append("the process parked or stopped: %s" % " ".join(parks[0].split())[:200])
    counts = {}
    for line in run.log:
        counts[shape(line)] = counts.get(shape(line), 0) + 1
    repeated = sorted((n, text) for text, n in counts.items() if n > 1 and text not in {shape(l) for l in control.log if control.log.count(l) > 1})
    if repeated:
        out.append("a log line is repeated %d times (one line per state expected): %s" % (repeated[-1][0], repeated[-1][1][:180]))
    for number, failed in enumerate(run.failed, 1):
        if failed:
            out.append("pass %d: sweep %s raised %s" % (number, failed[0][0], failed[0][1]))
            break
    end = start + length + BOUND
    last = run.projections[min(end, len(run.projections)) - 1]
    if last != control.projections[-1] and last != control.projections[min(end, len(control.projections)) - 1]:
        out.append("not at the no-outage end state %d passes after recovery: injected stage=%s, clean stage=%s" % (
            BOUND, (last.get("700") or {}).get("stage"), (control.projections[-1].get("700") or {}).get("stage")))
    return out


def collect():
    control = Run(Fresh(), 80).go()
    rows = []
    for window in WINDOWS:
        scenario = Outage(*window, passes=80)
        run = Run(scenario, 80).go()
        rows += ["VIOLATION [%s] %s" % (scenario.name, what) for what in judge(window, run, control, scenario)]
    return rows


class OutageRecovery(unittest.TestCase):
    def test_every_outage_recovers_without_a_trace(self):
        lines = collect()
        if os.environ.get("FI_OUT"):
            open(os.environ["FI_OUT"], "w").write("\n".join(lines) + "\n")
        self.assertEqual(lines, [], "\n" + "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
