"""The worlds the fault injection runs over: each builds a project, says how to drive one pass and where its stubbed host seams are."""
import json
import hashlib

import liveness_world as lw
from fault_harness import caller


def merged_state():
    """Four recorded stalls in one project: three adopted pull requests (a failed check, a spent QA, a scope referral)
    and a Task in plan whose refinement was refused."""
    base = None
    for name in ("adopted-failed-check.json", "adopted-qa-spent.json", "adopted-scope-referral.json", "task-refinement-scope-refused.json"):
        found = json.loads((lw.FIXTURES / name).read_text())
        if base is None:
            base = found
            continue
        for key, value in found.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                for inner, row in value.items():
                    base[key].setdefault(inner, row)
            elif key not in base:
                base[key] = value
    return base


class Merged:
    name = "recorded-stalls"
    passes = 10

    def build(self, root):
        return lw.World(merged_state(), root)

    def seams(self, world, probe):
        pass

    def one_pass(self, world):
        return world.step(60)


class Fresh:
    """One new Task from selection to Ready through the real selection, admission and publication code, the team acting
    after every pass; the host's answers are the stubbed seams."""
    name = "fresh-task-to-ready"
    passes = 36

    def build(self, root):
        return lw.FreshWorld(root)

    def seams(self, world, probe):
        # The publication sweep builds its host stubs inside; wrap the sweep so each stub is a call site.
        from kit.runtime.dispatch import Refused
        def publication():
            def complete(binding, state, issue, storage, qa_storage, fence):
                return probe.site(("seam", "publication", "complete"), lambda: lw_complete(binding, state, issue, storage, qa_storage, fence))
            world.checks_seen = getattr(world, "checks_seen", 0)
            def lw_complete(binding, state, issue, storage, qa_storage, fence):
                world.checks.append(world.now)
                if len(world.checks) < world.checks_after:
                    return dict(next="await-task-checks", checks=["ci"], head=lw.HEAD)
                return dict(next="complete", pr=901, head=lw.HEAD, status="Ready")
            def publish(*a):
                return probe.site(("seam", "publication", "publish"), lambda: dict(merged=False, pr=901, head=lw.HEAD, branch="issue-%d" % lw.FRESH))
            def start(binding, state, issue, *rest):
                return probe.site(("seam", "publication", "start"), lambda: dict(plan=state["tasks"][str(issue)]["approvedPlan"], status="In progress"))
            def materialize(cfg, state, issue):
                return probe.site(("seam", "publication", "materialize"), lambda: dict(repository="x", revision=lw.HEAD))
            if world.stage() in ("start", "publish-task-pr", "verify-task-completion") and world.stopped():
                return
            world.publisher.advance(publish=publish, materialize=materialize, complete=complete, start=start)
        world.publication = publication

    def one_pass(self, world):
        failed = world.step(60)
        try:
            world.team_acts()
        except Exception:  # the stand-in team is the rehearsal's own actor: it simply tries again next pass
            pass
        return failed


SCENARIOS = [Merged(), Fresh()]
