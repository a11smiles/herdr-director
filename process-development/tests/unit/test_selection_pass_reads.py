"""A whole selection pass over the earliest iteration, against the GitHub stub with a latency on every read.

Recorded 22 December: a pass over 17 candidates ran 129 s, 60 s of it in GitHub reads, each read taking about 0.8 s; the owner's bar
is a whole pass in under 60 s. The world here: a Feature, three Requirements with six Tasks each, every Task readable and none
startable (the queue guard refuses each after its full measurement, the path the live passes took), the readiness check and the
Requirement context read for real through `gh`, only the reviewer's launch left out. The latency is a fifth of the live one
(0.16 s) and the budget of the pass a fifth of its 60 s: a pass that does not measure every candidate within 12 s measures
fewer than the live pass would in 60 s."""
import collections
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from tests import github_stub
from tests.e2e_project import MemoryJournal, make_project

LIVE_LATENCY, SCALE = 0.8, 5
LIVE_BAR_READS = int(60 / LIVE_LATENCY)    # the owner's 60 s for a pass, in reads of the live latency
READS_FOR_ONE_SEATED = 27     # the installed pass's reads for a first candidate it seats; reading six ahead made it 54
TASKS = {2: range(10, 16), 3: range(16, 22), 4: range(22, 28)}


class World:
    def __init__(self, latency):
        self.tmp = tempfile.TemporaryDirectory(prefix="pass-reads-")
        tmp = Path(self.tmp.name)
        self.gh = github_stub.GitHub(tmp)
        self.stop = self.gh.patch_environment()
        self.root = make_project(tmp)
        file = self.root / ".process/project.json"
        config = json.loads(file.read_text())
        config["tracker"]["requirementCoverage"] = True
        file.write_text(json.dumps(config))
        gh = self.gh
        gh.issue(1, "Feature", kind="Feature")
        for requirement, tasks in TASKS.items():
            gh.issue(requirement, "Requirement %d" % requirement, kind="Requirement", parent=1)
            for n in tasks:
                gh.issue(n, "Task %d" % n, kind="Task", parent=requirement, status="Todo",
                         body="### Acceptance criteria\n\n- [ ] 1. It works %d.\n\n- Lane: Standard\n" % n)
        def iteration(m):
            m["project"]["iterations"] = [dict(id="it1", title="MVP1", startDate=(date.today() - timedelta(days=1)).isoformat(), duration=14)]
            for item in m["project"]["items"].values():
                item["iteration"] = "it1"
        gh.mutate(iteration)
        from kit.runtime.config import project_binding
        from kit.runtime.tracker import selection_queue
        self.binding = project_binding(str(self.root))
        self.queue = selection_queue(self.binding, date.today(), streams=[], active=set(), include_items=True, tracked=set(), selected=None)
        self.store = MemoryJournal("o/r")
        self.store.state.update(scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        self.cfg = dict(project="o/r", machine="m", worktree=str(self.root), witness=str(tmp / "head"))
        self.latency = str(latency)

    def close(self):
        self.stop()
        self.tmp.cleanup()

    def one_read(self):
        """What one sequential read of the stub costs on this machine as it is loaded now: its latency plus the cost of a
        `gh` process and of the stub's own state under the same load. The median of five, taken just before the pass."""
        import subprocess
        os.environ["GH_STUB_LATENCY"] = self.latency
        spans = []
        for _ in range(5):
            began = time.monotonic()
            subprocess.run(["gh", "api", "repos/o/r/issues/10"], capture_output=True, timeout=60)
            spans.append(time.monotonic() - began)
        os.environ["GH_STUB_LATENCY"] = "0"
        return sorted(spans)[2]

    def run(self, budget=60, wait=8, startable=False):
        from kit.runtime import analyst, coverage_wait, queue_first, requirement_context, scope_intake
        def review(cfg, store, binding, requirement, enabled, capacity):
            context = requirement_context.recent_context(binding, requirement)
            return dict(requirement=requirement, ready=True, next="ready", taskCriteria={str(r["number"]): "x" for r in context["tasks"]})
        def coverage(issue):
            return analyst.task_review(self.cfg, self.store, self.binding, issue, lambda: True, lambda: (3, set()), review=review)
        requirement_context.CONTEXT_MEMO.clear()      # what an earlier pass read of a Requirement is not this pass's
        scope_intake.SWEPT.clear()
        scope_intake.VERDICTS.clear()
        coverage_wait.RUNNING.clear()
        before, said = len(self.gh.log()), io.StringIO()
        os.environ["GH_STUB_LATENCY"] = self.latency
        began = time.monotonic()
        with contextlib.redirect_stderr(said), patch.object(queue_first, "guard_refusal", lambda *a, **k: None if startable else "guard"), \
                patch.object(scope_intake, "SELECTION_BUDGET", budget), patch.object(scope_intake, "COVERAGE_WAIT", wait):
            result = scope_intake.select_next(self.cfg, self.store, self.binding, self.queue, frozenset(), 1, lambda: True,
                                              blockers=lambda *_: [], coverage=coverage, capacity=lambda: (3, set()), origin="o")
        took = time.monotonic() - began
        os.environ["GH_STUB_LATENCY"] = "0"
        coverage_wait.RUNNING.clear()
        return result, took, said.getvalue(), self.gh.log()[before:]


class WholePassTests(unittest.TestCase):
    def test_a_pass_over_eighteen_candidates_measures_every_one_within_the_budget_at_a_fifth_of_the_live_latency(self):
        world = World(LIVE_LATENCY / SCALE)
        self.addCleanup(world.close)
        # The bound is in reads, not in seconds, so the load of the machine cannot decide it: the live bar is 60 s at 0.8 s a read,
        # 75 reads one after the other, and the pass's budget and its wait for a review are that many reads as this machine now makes
        # them (one_read, taken at the same load). A pass that does not overlap its reads needs several hundred.
        read = world.one_read()
        budget = LIVE_BAR_READS * read
        result, took, said, reads = world.run(budget=budget, wait=8 * read)
        self.assertNotIn("not measured yet", said)
        self.assertNotIn("ran out of time", result.get("reason", ""))
        self.assertLess(took, budget)

    def test_a_pass_that_seats_its_first_candidate_reads_no_more_than_that_candidate_needs(self):
        world = World(0)
        self.addCleanup(world.close)
        result, took, said, reads = world.run(startable=True)
        self.assertEqual(result.get("issue"), 10, (result, said))
        self.assertLessEqual(len(reads), READS_FOR_ONE_SEATED, collections.Counter(row["method"] + " " + row["path"].split("?")[0] for row in reads).most_common(8))

    def test_the_project_is_read_once_for_each_requirement_and_no_candidate_costs_more_than_twelve_reads_of_github(self):
        world = World(0)
        self.addCleanup(world.close)
        result, took, said, reads = world.run()
        kinds = collections.Counter(row["method"] + " " + row["path"].split("?")[0] for row in reads)
        self.assertLessEqual(kinds["PROJECT VIEW 1 --owner org --format json"], 4, kinds.most_common(8))
        self.assertLessEqual(len(reads), 12 * 18, kinds.most_common(8))


if __name__ == "__main__":
    unittest.main()
