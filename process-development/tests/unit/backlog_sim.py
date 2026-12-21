"""The seeded 48-hour run over BacklogWorld: the scripted team, the outages, the restart, the train and the assertions."""
import collections
import hashlib
import json
import random
import re
import tempfile
import time

import liveness_world as lw
from backlog_world import BacklogWorld, GH, SLOT, sha
from fault_harness import Killed, files, Probe

OWNER = re.compile(r"Alert asks the owner|Alert for the owner|raised an Alert|Alert to the owner", re.I)
FAULT = re.compile(r"Step disagreement|no admissible next step|defect in the process|Traceback", re.I)
PARKS = re.compile(r"stopped for a Governor ruling|held as a process defect|process repair", re.I)
WAIT_BOUND = 60  # passes a Task may stand unmoved with nothing named


def backlog():
    def task(n, parent, title, blocked=(), **more):
        return dict(n=n, parent=parent, title=title, blockedBy=list(blocked), **more)
    tasks = [task(11, 70, "Export header"), task(12, 70, "Export rows", nolane=True), task(13, 70, "Export footer", [11]),
             task(14, 70, "Export zip", nobudget=True), task(21, 71, "Import parser"), task(22, 71, "Import report", [21]),
             task(23, 71, "Import audit", [90]), task(24, 71, "Import undo", [22])]
    return {t["n"]: t for t in tasks}


class Plan:
    """Everything random about one seed, drawn up front."""

    def __init__(self, seed, passes):
        rng = random.Random(seed)
        self.windows = []
        kinds = ["actions", "gh", "reviewer", "host"]
        for n in range(rng.randint(3, 6)):
            kind = rng.choice(kinds)
            start = rng.randrange(20, passes - 40)
            if n == 0:  # one outage across a promotion slot
                start = rng.choice([SLOT, 2 * SLOT]) - rng.randrange(2, 8)
            self.windows.append((kind, start, rng.randint(4, 25)))
        self.restart_pass = rng.randrange(30, passes - 30)
        self.restart_append = rng.randint(1, 5)
        self.answer_after = rng.randint(60, 1800)  # passes until the owner answers the Question
        self.main_moves = sorted(rng.randrange(50, passes - 50) for _ in range(3))
        self.threshold = {k: rng.random() for k in ("miss", "die", "malformed", "unchanged", "scope", "refer")}


class Sim:
    def __init__(self, seed, hours=48):
        self.seed, self.passes = seed, hours * 60
        self.plan = Plan(seed, self.passes)
        self.rng = random.Random(seed * 101 + 3)
        self.model = GH(random.Random(seed * 13 + 1), backlog())
        self.model.tasks[90] = dict(n=90, parent=71, title="Header row?", blockedBy=[], question=True)
        self.model.tasks[23]["blockedBy"] = [90]
        self.violations, self.log_seen, self.kinds = [], 0, set()
        self.history = collections.defaultdict(list)  # issue -> [(pass, stage-projection)]
        self.last_moved = {}
        self.unstuck_said = set()
        self.alert_windows = collections.Counter()
        self.idle_writes = []
        self.seat_empty = 0
        self.slot_log = []
        self.behaved = {}

    def violate(self, world, invariant, task, what):
        key = (invariant, task, re.sub(r'\d+', 'N', what)[:80])
        if key in self.kinds:
            return
        self.kinds.add(key)
        lines = [l for l in (world.log + world.heard.getvalue().splitlines()) if task is not None and ("#%s" % task in l or "Task %s" % task in l)][-5:]
        self.violations.append("VIOLATION seed=%d t=%dm(%.1fh) task=%s %s: %s | last log: %s" % (
            self.seed, world.passno, world.passno / 60, "#%s" % task if task else "-", invariant, what, " // ".join(" ".join(l.split())[:140] for l in lines) or "(none)"))

    def build(self, root, resume=None):
        world = BacklogWorld(root, self.model, self.seed, resume=resume)
        self.world = world
        return world

    # ---- the scripted team
    def team(self, world):
        import hashlib
        from kit.runtime import issue_team
        _, state = world.store.read()
        th = self.plan.threshold
        out = [r for r in state["actions"].values() if r["stage"] != "issue-team" and r["status"] in ("reserved", "launched", "acknowledged")]
        for row in out:
            roll = self.rng.random() * 8
            if roll < 8 * th["miss"] * 0.1:
                self.behaved["miss a turn"] = self.behaved.get("miss a turn", 0) + 1
                continue
            if roll < 8 * (th["miss"] * 0.1 + th["die"] * 0.04) and row.get("terminal"):
                world.closed.add(row["terminal"])
                self.behaved["die mid-turn"] = self.behaved.get("die mid-turn", 0) + 1
                continue
            request = dict(schema=1, operation="ack", project=state["project"], issue=row["issue"], stage=row["stage"], cause=row["id"],
                           epoch=state["epoch"], expires=world.now + 600, target=row.get("terminal"))
            if row["status"] == "acknowledged":
                request.update(operation="settle", target="approved")
                if row["stage"] in ("refinement", "qa", "completion"):
                    request["assessment"] = hashlib.sha256(("%s %s" % (row["stage"], row["id"])).encode()).hexdigest()
                if row["stage"] == "development":
                    self.heads = getattr(self, "heads", {})
                    self.heads[row["issue"]] = self.heads.get(row["issue"], 0) + 1
                    pr = self.model.pr_of(row["issue"])
                    threads = self.model.open_threads(pr) if pr else []
                    answering = bool(threads) and (row.get("gateEvidence") or row.get("threadEvidence"))
                    if answering and self.rng.random() < 0.5:
                        # answers every comment with a reason and changes no code: answers.json in the outbox, head unchanged
                        import json as _json
                        outbox = world.area(row["id"]) / "outbox"
                        outbox.mkdir(parents=True, exist_ok=True)
                        (outbox / "answers.json").write_text(_json.dumps({str(i): "not an issue - the criteria do not name it" for i in range(1, len(threads) + 1)}))
                        request["head"] = row.get("inputHead") or (pr or {}).get("head") or "0" * 40
                        self.behaved["answers comments with reasons"] = self.behaved.get("answers comments with reasons", 0) + 1
                    else:
                        message = None
                        if answering:
                            message = "Correct the comments\n\n" + "\n".join("Thread %d: corrected - fixed in this commit" % i for i in range(1, len(threads) + 1))
                            self.behaved["corrects comments in code"] = self.behaved.get("corrects comments in code", 0) + 1
                        request["head"] = self.model.remote.handoff(row["issue"], self.heads[row["issue"]], message)
                    r = self.rng.random()
                    if r < th["unchanged"] * 0.05:
                        request["head"] = row.get("inputHead") or self.model.main
                        world.bad_heads[row["id"]] = "the handed-back head is the commit the branch started from"
                        self.behaved["unchanged head"] = self.behaved.get("unchanged head", 0) + 1
                    elif r < th["unchanged"] * 0.05 + th["scope"] * 0.05:
                        world.bad_heads[row["id"]] = "a correction that needs files outside the plan is a plan scope decision"
                        self.behaved["exceeds scope"] = self.behaved.get("exceeds scope", 0) + 1
                    if self.rng.random() < th["refer"] * 0.1:
                        self.refer(row["issue"])
                    world.bad_heads.pop(row["id"], None) if self.rng.random() < 0.0 else None
                if self.rng.random() < th["malformed"] * 0.04:
                    request = dict(request, head="not-a-sha", assessment=17)
                    self.behaved["malformed receipt"] = self.behaved.get("malformed receipt", 0) + 1
            try:
                world.channel.broker.admit(request)
            except Exception:
                pass
        leads = [r for r in state["actions"].values() if r["stage"] == "issue-team" and r["status"] == "acknowledged"]
        for lead in leads:
            if any(r["issue"] == lead["issue"] and r["stage"] != "issue-team" and r["status"] in ("reserved", "launched", "acknowledged") for r in out):
                continue
            if self.rng.random() < th["miss"] * 0.1:
                continue
            step = issue_team.owed_step(world.channel, state, lead)
            found = issue_team.OWED_DISPATCH.match((step or "").split(" (", 1)[0])
            if not found:
                continue
            packet = dict(operation="dispatch-role", issue=lead["issue"], role=found.group(4),
                          nonce=hashlib.sha256(("%s %s" % (step, world.now)).encode()).hexdigest()[:32])
            try:
                issue_team.member_request(world.channel, world.area(lead["id"]), state, lead, packet)
            except Exception:
                pass

    def refer(self, issue):
        """A developer finds work outside its Task: a new blocker Task on the board blocks a Task not yet started."""
        started = set(self.world.store.state["tasks"])
        later = [t for t in self.model.tasks.values() if not t.get("question") and str(t["n"]) not in started and t["n"] not in self.model.merged]
        # a referral cascade is bounded: a row made from a referral spawns no further generation, and a seed creates at most 3
        if not later or self.model.tasks.get(issue, {}).get("generation") or self.behaved.get("refers work", 0) >= 3:
            return
        n = max(self.model.tasks) + 1
        self.model.tasks[n] = dict(n=n, parent=later[0]["parent"], title="Outside Task #%d" % issue, blockedBy=[], generation=1)
        later[0]["blockedBy"].append(n)
        self.behaved["refers work"] = self.behaved.get("refers work", 0) + 1

    # ---- events
    def apply_windows(self, world):
        active = collections.Counter(kind for kind, start, length in self.plan.windows if start <= world.passno < start + length)
        world.down["gh"], world.down["host"] = bool(active["gh"]), bool(active["host"])
        self.model.silent, self.model.zero = bool(active["reviewer"]), bool(active["actions"])
        return active

    def move_main(self, world):
        if world.passno in self.plan.main_moves:
            self.model.remote.move_main(world.passno)

    def train(self, world, state):
        if world.passno % SLOT:
            return
        members = []
        for key, task in state["tasks"].items():
            n = int(key)
            if task.get("stage") in ("complete", "done") and n not in self.model.merged:
                pr = self.model.pr_of(n)
                members.append((n, pr))
        merged = []
        for n, pr in members:
            if pr and self.model.compliant(pr, world.now):
                pr["merged"] = True
                self.model.merged.add(n)
                self.model.closed.add(n)
                merged.append(n)
            else:
                why = "no pull request" if not pr else "open thread" if self.model.open_threads(pr) else "check %s" % self.model.checks_state(pr, world.now) \
                    if self.model.checks_state(pr, world.now) != "pass" else "unreviewed" if not pr["reviewed"] else "base moved"
                self.violate(world, "I5 the process released a Task to the train that is not compliant", n,
                             "at the slot of hour %d the Task is complete in the process but its pull request has %s" % (world.passno // 60, why))
        self.slot_log.append((world.passno, merged))

    # ---- the assertions, once a pass
    def watch(self, world, state, failed, active, writes, acted):
        for sweep, error in failed:
            self.violate(world, "I1 a sweep raised", None, "sweep %s raised %s" % (sweep, error[:140]))
        leads = [r for r in state["actions"].values() if r["stage"] == "issue-team" and r["status"] in ("reserved", "launched", "acknowledged")]
        if len(leads) > 3:
            self.violate(world, "I4 more than 3 leads", None, "%d leads at once" % len(leads))
        # seats: a seatable Task queued while a seat is empty
        queued = [t["n"] for t in self.model.tasks.values() if not t.get("question") and t["n"] not in self.model.merged
                  and str(t["n"]) not in state["tasks"] and world.open_block(t) is None]
        free = 3 - len(leads)
        self.seat_empty = self.seat_empty + 1 if free > 0 and queued else 0
        if self.seat_empty > 1 and not active.get("gh") and not active.get("host"):
            self.violate(world, "I4 a seat stayed empty with a seatable Task queued", queued[0], "%d seat(s) free for %d passes while %s wait" % (free, self.seat_empty, queued[:4]))
        # alerts
        text = world.heard.getvalue() + "\n".join(world.log)
        said = [l for l in text.splitlines() if OWNER.search(l)]
        owner = len(said)
        if owner > self.log_seen:
            if not active.get("actions"):
                self.violate(world, "I3 an owner Alert outside an Actions-billing outage", None, "the owner was told with no such outage open: " + " ".join(said[-1].split())[:220])
            self.alert_windows[tuple(w for w in self.plan.windows if w[0] == "actions" and w[1] <= world.passno < w[1] + w[2])] += owner - self.log_seen
            self.log_seen = owner
        for key, task in state["tasks"].items():
            if task.get("stage") == "owner-decision":
                own = task.get("ownerDecision") or {}
                self.violate(world, "I3 a Task is parked on the owner", int(key), "owner-decision: %s" % str(own.get("reason") or own)[:220])
        # Tasks that stand unmoved
        for key, task in state["tasks"].items():
            n = int(key)
            if n in self.model.merged:
                continue
            mark = (task.get("stage"), tuple(sorted((r["stage"], r["status"]) for r in state["actions"].values() if r["issue"] == n)),
                    (self.model.pr_of(n) or {}).get("head"))
            if self.last_moved.get(n, (None, 0))[0] != mark:
                self.last_moved[n] = (mark, world.passno)
            idle = world.passno - self.last_moved[n][1]
            waiting_on_world = (active.get("gh") or active.get("host") or active.get("actions") or active.get("reviewer")
                                or (task.get("stage") in ("complete", "done")))
            artifact = any(("Task #%d base refresh" % n) in l for l in world.log + world.heard.getvalue().splitlines())
            if idle > WAIT_BOUND and not waiting_on_world and not artifact:
                said = [l for l in world.log if ("#%d" % n) in l and ("Unstuck:" in l or FAULT.search(l))]
                self.violate(world, "I2 a Task stands unmoved past its wait bound", n,
                             "stage %s unmoved for %d passes (%s) with %s" % (task.get("stage"), idle, mark[1][-3:], "a fault line but no move" if said else "no Unstuck:/fault line"))
        if not acted and not any(active.values()) and writes:
            self.idle_writes.append((world.passno, writes))

    # ---- the run
    def run(self):
        with tempfile.TemporaryDirectory() as root:
            world = self.build(root)
            resume, answered = None, False
            passno = 0
            probe = Probe()
            while passno < self.passes:
                with files(probe, (root,)), world.installed():
                    try:
                        while passno < self.passes:
                            passno += 1
                            world.passno = passno
                            if passno == self.plan.restart_pass and resume is None:
                                world.kill_at = world.appends + self.plan.restart_append
                            active = self.apply_windows(world)
                            self.move_main(world)
                            self.model.tick(world.now)
                            if passno == self.plan.answer_after and not answered:
                                answered = True
                                self.model.merged.add(90)  # the owner answers the product Question: the board releases its block
                            before = world.store.writes
                            failed = world.step(60)
                            _, state = world.store.read()
                            snap = json.dumps(sorted(((k, t.get("stage")) for k, t in state["tasks"].items())), default=str) + str(len(state["actions"]))
                            acted = self.team_and_flag(world)
                            _, state = world.store.read()
                            self.train(world, state)
                            writes = world.store.writes - before
                            self.watch(world, state, failed, active, writes if writes else 0, acted or snap != getattr(self, "prev", snap))
                            self.prev = snap
                    except Killed:
                        resume = world.killed
                        self.behaved["broker restart"] = self.behaved.get("broker restart", 0) + 1
                        log, heard = world.log, world.heard
                        world = self.build(root, resume=resume)
                        world.log, world.heard = log, heard
                        passno = resume[3] - 1
                        continue
                    break
            self.final(world)
        return self.violations

    def team_and_flag(self, world):
        before = len([1 for r in world.store.state["actions"].values()])
        sig = [(r["id"], r["status"]) for r in world.store.state["actions"].values()]
        self.team(world)
        return sig != [(r["id"], r["status"]) for r in world.store.state["actions"].values()]

    def final(self, world):
        state = world.store.state
        for n, t in sorted(self.model.tasks.items()):
            if t.get("question") or n in self.model.merged:
                continue
            blocker = world.open_block(t)
            where = (state["tasks"].get(str(n)) or {}).get("stage")
            if blocker == 90 and 90 not in self.model.merged:
                continue  # waits on an OPEN product Question
            self.violate(world, "I2 a Task is neither merged nor waiting on an open product Question", n,
                         "at hour %d it stands at %s, blocked by %s" % (self.passes // 60, where, blocker))
        if len(self.idle_writes) > 5:
            first = self.idle_writes[0]
            self.violate(world, "I7 idle passes write to the journal", None, "%d idle passes wrote journal appends (first at pass %d: %d writes; typical %s)" % (
                len(self.idle_writes), first[0], first[1], collections.Counter(w for _, w in self.idle_writes).most_common(2)))
        for window, n in self.alert_windows.items():
            if n > 1:
                self.violate(world, "I3 more than one Actions-billing Alert in one outage", None, "%d Alerts in outage %s" % (n, window))
        cond = state.get("hostRefused") or {}
        if cond and not cond.get("clearedAt"):
            self.violate(world, "I3 the Actions-billing Alert was not withdrawn on recovery", None, "hostRefused is still open at the end: %s" % str(cond)[:160])
        for line in world.heard.getvalue().splitlines() + world.log:
            if PARKS.search(line):
                m = re.search(r"#(\d+)", line)
                self.violate(world, "I2 a Task parked or stopped for a Governor ruling", int(m.group(1)) if m else None, " ".join(line.split())[:200])
                break
        self.stub_report = dict(unfaked=dict(self.model.unfaked), behaved=dict(self.behaved), slots=self.slot_log, windows=self.plan.windows)
