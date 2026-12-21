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


class Outage(Fresh):
    """The fresh Task's path with a window of passes in which every third party is down: hosted check jobs fail with no
    steps ("the job was not started"), GitHub answers 502 or a rate limit to every read, the automated reviewer never
    reviews and the terminal host is unreachable. After the window all of them answer again."""

    def __init__(self, start, length, passes=60):
        self.start, self.length, self.passes = start, length, passes
        self.name = "outage-%d-for-%d" % (start, length)

    def down(self, world):
        return self.start <= world.passno < self.start + self.length

    def build(self, root):
        world = super().build(root)
        world.passno = 0
        world.reads_refused = 0
        original = world.run
        scenario = self
        def run(argv, *args, **kwargs):
            argv = [str(part) for part in argv]
            if scenario.down(world):
                text = bool(kwargs.get("text"))
                world.reads_refused += 1
                if argv[0] == "hc":
                    err = "terminal host unreachable"
                else:
                    err = "gh: HTTP 502 Bad Gateway" if world.reads_refused % 2 else "gh: API rate limit exceeded (HTTP 403)"
                import subprocess
                if kwargs.get("check"):
                    raise subprocess.CalledProcessError(1, argv, "", err)
                return subprocess.CompletedProcess(argv, 1, "" if text else b"", err if text else err.encode())
            return original(argv, *args, **kwargs)
        world.run = run
        return world

    def seams(self, world, probe):
        from kit.runtime.dispatch import Refused
        scenario = self
        def publication():
            def refused(*a, **k):
                raise Refused("GitHub Project inventory unavailable")
            def complete(binding, state, issue, storage, qa_storage, fence):
                if scenario.down(world):
                    return dict(next="await-task-checks", checks=["ci"], head=lw.HEAD, hostRefused="recent account payments have failed")
                world.checks.append(world.now)
                if len(world.checks) < world.checks_after:
                    return dict(next="await-task-checks", checks=["ci"], head=lw.HEAD)
                return dict(next="complete", pr=901, head=lw.HEAD, status="Ready")
            def publish(*a):
                if scenario.down(world):
                    raise Refused("GitHub Project inventory unavailable")
                return dict(merged=False, pr=901, head=lw.HEAD, branch="issue-%d" % lw.FRESH)
            def start(binding, state, issue, *rest):
                if scenario.down(world):
                    raise Refused("GitHub Project inventory unavailable")
                return dict(plan=state["tasks"][str(issue)]["approvedPlan"], status="In progress")
            def materialize(cfg, state, issue):
                if scenario.down(world):
                    raise Refused("GitHub Project inventory unavailable")
                return dict(repository="x", revision=lw.HEAD)
            if world.stage() in ("start", "publish-task-pr", "verify-task-completion") and world.stopped():
                return
            world.publisher.advance(publish=publish, materialize=materialize, complete=complete, start=start)
        world.publication = publication

    def one_pass(self, world):
        world.passno += 1
        failed = world.step(60)
        # the automated reviewer never reviews while the window is open
        reviewer = world.stage() in ("conformance", "qa", "completion", "security", "plan", "refinement")
        if not (self.down(world) and reviewer):
            try:
                world.team_acts()
            except Exception:
                pass
        return failed
