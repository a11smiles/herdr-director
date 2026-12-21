"""Fault injection over the real pass: one failure at one external call site at a time, against recorded worlds.

For each scenario (scenarios_fi.py) a clean run records every external call site the pass makes (commands, file reads and
writes, the journal, the stubbed host seams) and the pass each is first met in. Then, for every site and every failure
kind (fault_harness.FAILURES), the scenario is replayed with exactly that failure injected at that first pass, and:
  I1  the pass completes (no sweep raises) and every Task but one is served exactly as in the clean run;
  I2  the affected Task has an owner, is not parked for process repair, and a clean pass puts its state back on the clean run's path;
  I3  no owner Alert the clean run did not raise;
  I7  two idle passes at the end write nothing the clean run did not write.
Each violation is one line `VIOLATION <call site> <failure> <invariant> <what happened>`; the test fails listing all of them.
Set FI_OUT=<file> to also write the lines to a file, FI_JOBS=<n> for worker processes (default 4), FI_SITE=<text> to run
only the sites containing the text, FI_SKIP=<n> to take every n-th site, FI_SCENARIO=<name>."""
import multiprocessing
import os
import re
import time
import unittest

from fault_harness import FAILURES, RAISES, Run
from scenarios_fi import SCENARIOS

TAIL = 6
PARKS = re.compile(r"defect in the process|Governor ruling|process repair|gave up|giving up|stopped for", re.I)
ALERT = re.compile(r"owner Alert|Alert for the owner|asks the owner|raised an alert", re.I)
CONTROLS = {}


def label(key):
    return " ".join(str(part) for part in key)


def failures_for(key):
    writes = key[0] == "file" and (key[1].startswith("write") or key[1] in ("replace", "open-w")) or key[0] == "journal"
    return [name for name in FAILURES if not (writes and name.startswith("returns "))]


def describe(a, b, issue):
    one, two = a.get(issue) or {}, b.get(issue) or {}
    return "#%s injected stage=%s team=%s turns=%s | clean stage=%s team=%s turns=%s" % (
        issue, one.get("stage"), one.get("team"), [tuple(x or "-" for x in r) for r in one.get("rows", [])][-3:],
        two.get("stage"), two.get("team"), [tuple(x or "-" for x in r) for r in two.get("rows", [])][-3:])


def differing(a, b):
    return sorted(issue for issue in set(a) | set(b) if a.get(issue) != b.get(issue))


def judge(scenario, key, failure, control, run):
    """The violations one injected run shows over its clean control, as (invariant, what)."""
    found, at, last = [], run.probe.fired, len(run.projections) - 1
    here = label(key)
    for number, failed in enumerate(run.failed, 1):
        new = [item for item in failed if item not in control.failed[number - 1]]
        if new and key[0] != "journal":
            found.append(("I1", "the pass %s: sweep %s raised %s" % ("of the fault" if number == at else "after (pass %d)" % number, new[0][0], new[0][1])))
            break
    moved = differing(run.projections[at - 1], control.projections[at - 1])
    if len(moved) > 1:
        found.append(("I1", "after the injected pass %d Tasks differ from the clean pass: %s" % (len(moved), moved[:6])))
    tail = control.projections[at - 1:at + TAIL]
    if run.projections[last] not in tail:
        cleaner = control.projections[min(last, len(control.projections) - 1)]
        off = differing(run.projections[last], cleaner)
        found.append(("I2", "pass %d after the fault the Task is not on the clean run's path (no retry reached it): %s" % (
            last + 1 - at, describe(run.projections[last], cleaner, off[0]) if off else "?")))
    more = [item for item in run.unowned[last] if item not in control.unowned[last]]
    if more:
        found.append(("I2", "seat held with no owner of the next step: %s" % more[:3]))
    fresh = [line for line in dict.fromkeys(run.log) if line not in set(control.log)]
    parked = [line for line in fresh if PARKS.search(line)]
    if parked:
        found.append(("I2", "the process stops, parks or calls a defect after one transient fault: %s" % " ".join(parked[0].split())[:200]))
    alerts = [line for line in fresh if ALERT.search(line)]
    if alerts:
        found.append(("I3", "owner told: %s" % " ".join(alerts[0].split())[:200]))
    idle_now, idle_clean = sum(run.writes[-2:]), sum(control.writes[last - 1:last + 1])
    if idle_now > idle_clean:
        found.append(("I7", "two idle passes write %d journal appends where the clean run writes %d" % (idle_now, idle_clean)))
    return found


def one(args):
    index, key, failure = args
    scenario = SCENARIOS[index]
    control = CONTROLS[index]
    first = control.probe.seen[key]
    length = min(first + TAIL, len(control.projections))
    try:
        run = Run(scenario, length, inject=first)
        run.probe.target, run.probe.failure = key, failure
        run.go()
    except BaseException as error:
        return [(scenario.name, key, failure, "I1", "the whole pass aborted: %s: %s" % (type(error).__name__, " ".join(str(error).split())[:200]))]
    if run.probe.fired is None:
        return []
    return [(scenario.name, key, failure, inv, what) for inv, what in judge(scenario, key, failure, control, run)]


def clean_violations(scenario, control):
    out = []
    for number, failed in enumerate(control.failed, 1):
        if failed:
            out.append(("I1", "clean pass %d: sweep %s raised %s" % (number, failed[0][0], failed[0][1])))
    for number, held in enumerate(control.unowned, 1):
        if held:
            out.append(("I2", "clean pass %d: %s" % (number, held[:3])))
            break
    if control.writes[-1]:
        out.append(("I7", "an idle pass %d writes %d journal appends and the state does not settle (writes per pass: %s)" % (
            len(control.writes), control.writes[-1], control.writes[-10:])))
    return [(scenario.name, ("clean", "pass"), "-", inv, what) for inv, what in out]


def collect():
    jobs, rows, started = int(os.environ.get("FI_JOBS", "4")), [], time.time()
    wanted, skip, name = os.environ.get("FI_SITE", ""), int(os.environ.get("FI_SKIP", "1")), os.environ.get("FI_SCENARIO", "")
    work = []
    for index, scenario in enumerate(SCENARIOS):
        if name and name != scenario.name:
            continue
        CONTROLS[index] = Run(scenario, scenario.passes + TAIL + 2).go()
        again = Run(scenario, scenario.passes + TAIL + 2).go()
        if again.projections != CONTROLS[index].projections:
            rows.append((scenario.name, ("clean", "replay"), "-", "I7", "two clean runs of the same world differ: the pass is not deterministic"))
        rows += clean_violations(scenario, CONTROLS[index])
        sites = sorted(CONTROLS[index].probe.seen, key=lambda key: (CONTROLS[index].probe.seen[key], label(key)))
        for position, key in enumerate(sites):
            if wanted in label(key) and position % skip == 0:
                work += [(index, key, failure) for failure in failures_for(key)]
    context = multiprocessing.get_context("fork")
    with context.Pool(jobs) as pool:
        for found in pool.imap_unordered(one, work, chunksize=8):
            rows += found
    return rows, len(work), time.time() - started


def render(rows):
    seen, lines = set(), []
    for scenario, key, failure, invariant, what in sorted(rows, key=lambda row: (row[3], label(row[1]), row[2])):
        line = "VIOLATION [%s] %s | %s | %s | %s" % (scenario, label(key), failure, invariant, what)
        if line not in seen:
            seen.add(line)
            lines.append(line)
    return lines


class FaultInjection(unittest.TestCase):
    def test_no_single_failure_breaks_the_pass(self):
        rows, runs, seconds = collect()
        lines = render(rows)
        out = os.environ.get("FI_OUT")
        if out:
            with open(out, "w") as handle:
                handle.write("\n".join(lines) + "\n")
        print("\n%d injected runs in %.0f s, %d violations" % (runs, seconds, len(lines)))
        self.assertEqual(lines, [], "\n" + "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
