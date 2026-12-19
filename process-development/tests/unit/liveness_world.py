"""A simulated world for rehearsing the process's own sweeps against a recorded state, with nobody doing anything.

One World owns everything outside the journal: the clock, Herdr (every terminal is live and idle from the start),
the host (unreachable), the launch of a lead or a worker (a terminal that never answers) and the Governor (out). It
is installed in one place, `World.installed()`: the clock and the command runner are replaced where the runtime
reads them, including the defaults its functions captured. A gate is forced through the runtime's one seam,
`dispatch.FORCED`. The sweeps that run are the process's real ones.
The pass is the broker's whole pass (monitor.DeliveryWatch.advance) and the minute's backlog selection
(DirectorChannel.scheduled_bootstrap) besides the lead service, the owner stops, the idle workers and the rulings.
Not rehearsed: a tracker to select from and workers that act. The selection therefore ends at "no eligible Task",
and a Task's path from selection to Ready is not covered here."""
import contextlib
import copy
import hashlib
import io
import json
import subprocess
import sys
import time
import types
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "liveness"
STAGES = ("refinement", "plan", "development", "conformance", "qa", "completion", "security")
STAMPS = ("reservedAt", "sendClaimedAt", "acknowledgedAt", "settledAt")


class Store:
    """The journal in memory, with the tip check of the real one."""

    def __init__(self, state):
        self.state, self.tip, self.writes = state, 0, 0

    def read(self):
        return self.tip, copy.deepcopy(self.state)

    def append(self, tip, state):
        from kit.runtime.journal import Conflict
        if tip != self.tip:
            raise Conflict("project changed")
        self.state, self.tip, self.writes = copy.deepcopy(state), self.tip + 1, self.writes + 1
        return self.tip


class World:
    def __init__(self, fixture, root):
        state = json.loads((FIXTURES / fixture).read_text()) if isinstance(fixture, str) else copy.deepcopy(fixture)
        # The Director of the recorded project is running its launch, so the minute's selection has a caller.
        self.director = hashlib.sha256(("director/" + state["project"]).encode()).hexdigest()
        state.setdefault("directorLaunch", dict(id=self.director, state="launched", terminal=state["owner"]["terminal"]))
        state.setdefault("directorBootstrap", dict(epoch=state["epoch"], cycle=1))
        self.store = Store(state)
        self.root = Path(root)
        for name in ("wt", "co", "w"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.start = max((int(row.get(stamp) or 0) for row in state["actions"].values() for stamp in STAMPS), default=0) + 60
        self.now = self.start
        self.cfg = dict(project=state["project"], machine=state["owner"]["machine"], worktree=str(self.root / "wt"),
                        checkoutRoot=str(self.root / "co"), witness=str(self.root / "w" / "head"), directorSigningKey="none",
                        targets={stage: dict(role=stage + "-role", harness="none") for stage in STAGES},
                        acknowledgmentDeadlineSeconds=1800, governorEvidence=str(self.root / "w" / "governor-evidence"), governorScratch=str(self.root / "w" / "governor"),
                        cache=str(self.root / "w" / "cache"))
        self.sent, self.closed, self.unknown, self.log, self.seq = [], set(), [], [], 0
        self.asked, self.refusals, self.heard = {}, {}, io.StringIO()
        self.channel, self.watch, self.selects = None, None, True

    # ---- everything outside the journal
    def clock(self):
        return self.now

    def run(self, argv, *args, **kwargs):
        """Every command the runtime starts. Herdr answers from the journal; everything else is unreachable."""
        argv = [str(part) for part in argv]
        if argv[0] == "hc":
            return self.herdr(argv[1:], kwargs)
        self.unknown.append(" ".join(argv[:3]))
        if kwargs.get("check"):
            raise subprocess.CalledProcessError(1, argv, "", "unreachable in the rehearsal")
        return subprocess.CompletedProcess(argv, 1, "" if kwargs.get("text") else b"", "unreachable" if kwargs.get("text") else b"unreachable")

    def herdr(self, argv, kwargs):
        state = self.store.state
        def reply(data):
            text = json.dumps(data)
            return subprocess.CompletedProcess(argv, 0, text if kwargs.get("text") else text.encode(), "" if kwargs.get("text") else b"")
        rows = {key: row for key, row in state["actions"].items() if row.get("terminal") and row["terminal"] not in self.closed
                and row.get("status") != "settled"}
        if argv[0] == "ls":
            if "process.director=" + self.director in argv:
                return reply(dict(terminals=[dict(address=state["owner"]["terminal"])], hidden_finished=0))
            label = next((part for part in argv if part.startswith("process.action=")), None)
            if label:
                key = label.split("=", 1)[1]
                found = [key] if key in rows else []
                for one in found:
                    self.asked[rows[one]["terminal"]] = one
                return reply(dict(terminals=[dict(address=rows[one]["terminal"]) for one in found], hidden_finished=0))
            return reply(dict(terminals=[dict(address=terminal) for terminal in sorted({row["terminal"] for row in rows.values()})],
                              hidden_finished=0))
        if argv[0] == "get":
            terminal = argv[-1]
            if terminal == state["owner"]["terminal"]:
                return reply(dict(address=terminal, labels={"process.director": self.director, "herdr.space": "s", "herdr.tab": "t"},
                                  cwd=self.cfg["worktree"],
                                  state="live", status=dict(state="idle"), status_ms=self.start * 1000))
            key = self.asked.get(terminal)
            from kit.runtime.herdr import worker_launch_parent
            return reply(dict(address=terminal, parent=worker_launch_parent(state, key), labels={"process.action": key},
                              cwd=self.cfg["worktree"], state="live", status=dict(state="idle"), status_ms=self.start * 1000))
        if argv[0] == "send":
            self.sent.append((self.now, argv[1], " ".join(argv[2:])[:200]))
        if argv[0] in ("kill", "close", "rm"):
            self.closed.add(argv[-1])
        return reply({})

    def launch(self, action):
        """A worker that is started and never answers."""
        self.seq += 1
        return "t9w%d" % self.seq

    def seat(self, channel, issue, state):
        """The launch of a lead: admitted by the real team admission, then a terminal that never answers."""
        from kit.runtime import issue_team
        tip, live = self.store.read()
        lead = issue_team.admit_team(channel, live, issue, live["epoch"])
        if lead["status"] == "reserved":
            self.seq += 1
            lead.update(status="acknowledged", terminal="t9l%d" % self.seq, transport="send-claimed", reservedAt=self.now,
                        sendClaimedAt=self.now, acknowledgedAt=self.now)
            self.store.append(tip, live)
            self.area(lead["id"])
        return lead

    def area(self, key):
        from kit.runtime.worker_receipts import action_area
        area = action_area(self.cfg, key)
        for name in ("grant/team-replies", "outbox"):
            (area / name).mkdir(parents=True, exist_ok=True)
        return area

    def binding(self, cwd=None):
        """The project the checkout is registered for: no tracker, no board, the default settings."""
        return dict(slug=self.cfg["project"], root=self.cfg["worktree"], branch="main",
                    project=dict(repository=dict(slug=self.cfg["project"], defaultBranch="main")))

    def capacity(self):
        from kit.runtime.herdr import ProjectTerminals
        state = self.store.state
        return 5, ProjectTerminals(row["terminal"] for row in state["actions"].values()
                                   if row.get("terminal") and row.get("status") != "settled" and row["terminal"] not in self.closed)

    # ---- the one installation point
    @contextlib.contextmanager
    def installed(self):
        from kit.runtime import broker, config, director_channel, dispatch, herdr, issue_team
        # Every runtime module is loaded first: one loaded later would capture the rehearsal's clock as its default.
        import importlib, pkgutil
        import kit.runtime
        for found in pkgutil.iter_modules(kit.runtime.__path__):
            try:
                importlib.import_module("kit.runtime." + found.name)
            except Exception:  # a module this host cannot load takes no part in the rehearsal
                pass
        originals = (time.time, time.monotonic, subprocess.run)
        swaps = {originals[0]: self.clock, originals[1]: self.clock, originals[2]: self.run}
        names = {config.project_binding: self.binding}
        touched, renamed = [], []
        def rebind(function):
            if not isinstance(function, types.FunctionType):
                return
            for name in ("__defaults__", "__kwdefaults__"):
                held = getattr(function, name)
                values = list(held.items()) if isinstance(held, dict) else list(enumerate(held or ()))
                if any(value in swaps for _, value in values if isinstance(value, (types.BuiltinFunctionType, types.FunctionType))):
                    touched.append((function, name, held))
                    new = [(key, swaps.get(value, value) if isinstance(value, (types.BuiltinFunctionType, types.FunctionType)) else value)
                           for key, value in values]
                    setattr(function, name, dict(new) if isinstance(held, dict) else tuple(value for _, value in new))
        for name, module in list(sys.modules.items()):
            if name.startswith("kit.runtime") and module is not None:
                for label, item in list(vars(module).items()):
                    if isinstance(item, types.FunctionType) and item in names:
                        renamed.append((module, label, item))
                        setattr(module, label, names[item])
                for item in list(vars(module).values()):
                    rebind(item)
                    if isinstance(item, type):
                        for member in list(vars(item).values()):
                            rebind(member)
        assign = issue_team.assign
        time.time, time.monotonic, subprocess.run = self.clock, self.clock, self.run
        issue_team.assign = lambda channel, issue, state: self.seat(channel, issue, state)
        quiet = io.StringIO()
        try:
            with contextlib.redirect_stderr(quiet):
                trust = types.SimpleNamespace(verify=lambda *a: None)
                authority = types.SimpleNamespace(sign=lambda event, key: "rehearsal", verify=lambda *a: None)
                admission = broker.Broker(self.cfg["project"], self.store, trust, {stage: self.launch for stage in self.cfg["targets"]},
                                          clock=self.clock, machine=self.cfg["machine"], capacity=self.capacity,
                                          archive_plan=lambda *_: None, targets=self.cfg["targets"])
                self.channel = director_channel.DirectorChannel(self.cfg, self.store, admission, authority, enabled=lambda: True)
                for key in self.store.state.get("issueTeams", {}).values():
                    self.area(key)
                yield self
        finally:
            time.time, time.monotonic, subprocess.run = originals
            issue_team.assign = assign
            for function, name, held in touched:
                setattr(function, name, held)
            for module, label, item in renamed:
                setattr(module, label, item)
            dispatch.FORCED.clear()
            self.log += [line for line in (quiet.getvalue() + self.heard.getvalue()).splitlines() if line.strip()]
            if self.channel is not None:
                for pool in (self.channel.pool, self.channel.team_pool, self.channel.mailboxes):
                    pool.shutdown(wait=False)

    # ---- one pass of the process's own sweeps
    def sweeps(self):
        """The sweeps one broker pass runs for a seated Task, each named so a failure says which."""
        from kit.runtime import dispatch_wait, issue_team
        channel = self.channel
        def leads():
            _, state = self.store.read()
            channel.__dict__.pop("leadIdleChecks", None)
            for key in list(state.get("issueTeams", {}).values()):
                lead = state["actions"][key]
                watching = lead["status"] in {"launched", "acknowledged"} or lead.get("disposition") == "interrupted"
                if lead["epoch"] == state["epoch"] and watching:
                    issue_team.service_lead(channel, state, lead)
        def owner_stops():
            from kit.runtime.owner_stop import OwnerStops
            OwnerStops(self.cfg, self.store, lambda: True).sweep()
        def workers():
            from kit.runtime import idle_worker
            _, state = self.store.read()
            for key, row in state["actions"].items():
                if row.get("status") == "acknowledged" and row.get("stage") in (*idle_worker.REVIEWS, "development") \
                        and row.get("epoch") == state["epoch"]:
                    idle_worker.attend(self.cfg, self.store, self.area(key), key, enabled=lambda: True)
        def rulings():
            from kit.runtime import convergence, stop_rulings
            convergence.rule(self.cfg, self.store, channel.authority)
            stop_rulings.rule(self.cfg, self.store, channel.authority)
        def delivery_watch():
            # The broker's own pass as a whole (monitor.DeliveryWatch.advance): dead containers, acknowledgment
            # deadlines, refills, dispatch holds, task recovery, existing-PR routing.
            from kit.runtime import monitor
            if self.watch is None:
                self.watch = monitor.DeliveryWatch(dict(self.cfg, automaticSources=True), self.store, lambda: True,
                                                   lambda *a, **k: None, director=channel, session_timers=lambda: True)
            self.watch.advance()
        def selection():
            # The minute's backlog selection (DirectorChannel.scheduled_bootstrap), run to its end in this pass.
            if not self.selects:
                return
            channel.cfg["automaticSources"] = True
            channel.boot_check_at = 0
            channel.scheduled_bootstrap(self.now)
            if channel.boot_future is not None:
                channel.boot_future.result()
                channel.collect_bootstrap()
        return (("lead service", leads), ("delivery watch", delivery_watch), ("selection", selection),
                ("owner stops", owner_stops), ("idle workers", workers), ("Governor rulings", rulings))

    def step(self, seconds=60):
        """Advance the clock and run one pass. Returns the sweeps that raised, as (name, error)."""
        self.now += seconds
        failed = []
        for name, sweep in self.sweeps():
            from kit.runtime.dispatch import Refused
            try:
                with contextlib.redirect_stderr(self.heard):
                    sweep()
            except Refused as error:
                # A sweep the process refuses is its ordinary answer: it is kept apart from a sweep that crashed.
                self.refusals.setdefault((name, " ".join(str(error).split())[:120]), self.now)
            except Exception as error:  # a sweep that raises is a finding of the rehearsal, not its end
                failed.append((name, "%s: %s" % (type(error).__name__, " ".join(str(error).split())[:160])))
        return failed


def seat_state(channel, state, issue, now):
    """Where one issue stands: (held, why). `held` is whether a seat is held; `why` names who has the next move or
    None when nobody does."""
    from kit.runtime import dispatch_wait, issue_team, seat_yield
    from kit.runtime.director import slot_queue
    from kit.runtime.owner_park import parked as entry_parked
    from kit.runtime.owner_stop import parked as task_parked
    record = dispatch_wait.record_of(state, issue)
    task = state.get("tasks", {}).get(str(issue))
    lead = dispatch_wait.seated_lead(state, issue)
    own = record.get("ownerDecision") or {}
    out = [row for row in state["actions"].values() if row.get("issue") == issue and row.get("stage") != "issue-team"
           and row.get("status") in ("reserved", "launched", "acknowledged") and row.get("epoch") == state.get("epoch")]
    if not lead:
        if (task_parked(task) if task else entry_parked(record)) or (task or {}).get("stage") == "owner-decision":
            return False, ("owner Question open" if own.get("waitsOn") or own.get("ask") else
                           "Governor case open" if own.get("governor") else "parked for the process")
        if dispatch_wait.standing(state, issue):
            return False, "named hold: " + dispatch_wait.place_note(record)[:120]
        if issue in slot_queue(state, now) or seat_yield.resting(state, issue, now):
            return False, "seat released and queued: " + (seat_yield.place_note(record) or "waits for a slot")[:120]
        if (task or {}).get("stage") in ("complete", "done"):
            return False, "moved: " + task["stage"]
        return False, None
    if out:
        return True, "turn out: " + ", ".join("%s %s" % (row["stage"], row["status"]) for row in out)
    try:
        step = issue_team.owed_step(channel, state, lead)
    except (KeyError, TypeError, ValueError):
        step = None
    if step:
        return True, "lead owes: " + " ".join(step.split())[:100]
    wait = seat_yield.process_wait(channel, state, lead)
    if wait:
        return True, "process wait (%d min): %s" % (wait["bound"] // 60, " ".join(str(wait["step"]).split())[:100])
    if dispatch_wait.standing(state, issue):
        return True, "named hold under a seated lead"
    return True, None


def rehearse(world, issue, *, minutes=90, bound=45):
    """Run the sweeps a pass a minute. Returns dict(freed, end, unowned, failed, trail): the minute the seat was
    first free, where the issue ended, the minutes after `bound` at which a seat was held with nobody owing a step
    and no named wait, the sweeps that raised, and what the issue's standing was each time it changed."""
    freed, unowned, failed, trail, last = None, [], {}, [], None
    for minute in range(1, minutes + 1):
        for name, error in world.step(60):
            failed.setdefault((name, error), minute)
        _, state = world.store.read()
        held, why = seat_state(world.channel, state, issue, world.now)
        if (held, why) != last:
            trail.append((minute, "seat held" if held else "seat free", why))
            last = (held, why)
        if not held and freed is None:
            freed = minute
        if held and why is None and minute > bound:
            unowned.append(minute)
    _, state = world.store.read()
    held, why = seat_state(world.channel, state, issue, world.now)
    return dict(freed=freed, end=(held, why), unowned=unowned, failed=failed, trail=trail, verdict=verdict(held, why, freed, unowned, trail, minutes))


def verdict(held, why, freed, unowned, trail, minutes, cycle=45):
    """What the rehearsal found: "ends" when the Task rests in a named place with its seat free, else what is wrong.
    "stuck": the seat was never free. "cycles": the seat is taken again and again for the same refused step.
    "unowned": a seat was held with no step owed and no named wait. "silent": the seat is free and nothing says why."""
    if unowned:
        return "unowned"
    if freed is None:
        return "stuck"
    if held:
        return "cycles" if any(not state.startswith("seat held") and minute > minutes - cycle for minute, state, _ in trail) else "stuck"
    return "ends" if why else "silent"


def matrix(minutes=90):
    """Every recorded stall against every gate: rows of (fixture, gate, result), result None where the gate has
    nothing to refuse in that state."""
    import tempfile
    rows = []
    for fixture, issue in ISSUES.items():
        for name, (seam, make) in gates().items():
            with tempfile.TemporaryDirectory() as root:
                world = World(fixture, root)
                with world.installed():
                    forcing = force(world, issue, seam, make)
                    result = rehearse(world, issue, minutes=minutes) if forcing else None
                    if result:
                        _, state = world.store.read()
                        from kit.runtime import places
                        result["place"] = places.task_place(state, issue)[0]
                        result["said"] = sorted({line.split(" ", 2)[-1][:110] for line in world.log if "pending" in line})
            rows.append((fixture, name, result))
    return rows


def lines_of(rows):
    """The matrix as lines: the minutes until the seat was free and where the Task ended, gate by gate."""
    lines = []
    for fixture, name, result in rows:
        if result is None:
            lines.append("%-38s %-34s not applicable: no worker turn is out" % (fixture, name))
            continue
        held, why = result["end"]
        lines.append("%-38s %-34s free after %-4s %-7s %s" % (fixture, name, result["freed"] if result["freed"] is not None else "never",
                                                         result["verdict"], ("seat held, " if held else "") + str(why)[:90]))
    return lines



def file_deadlocks(state, binding):
    """The pairs (older, newer) of queued dispatches that wait on each other: the older is refused for the claim of
    the newer, and the newer for the older's place in the queue. Neither wait can end, so there must be none."""
    from kit.runtime.admission import FilesHeld, check_files, file_waits
    held = {}
    for issue, wait in file_waits(state):
        try:
            check_files(binding, state, issue, wait["files"])
        except FilesHeld as error:
            named = [int(part.split()[0].rstrip(",")) for part in str(error).split("task #")[1:]]
            held[issue] = named[0] if named else None
    order = [issue for issue, _ in file_waits(state)]
    return [(first, second) for first, second in held.items()
            if held.get(second) == first and order.index(first) < order.index(second)]


def two_waiters():
    """Two Tasks at development with approved plans and no turn out. The newer one's claim covers a file the older
    one asked for first: the state recorded for #361 and #433."""
    lead = lambda key, issue: dict(id=key, issue=issue, stage="issue-team", epoch=1, status="acknowledged", terminal="t" + key)
    claim = lambda files: dict(policy="launch-rules", hotFiles=[], writeFiles=files)
    return dict(project="o/r", epoch=1, owner=dict(machine="m", terminal="t0"), stages={}, landedTasks={},
                actions=dict(a=lead("a", 361), b=lead("b", 433)), issueTeams={"361": "a", "433": "b"},
                tasks={"361": dict(stage="development", launchAdmission=claim([])),
                       "433": dict(stage="development", launchAdmission=claim(["infra/main.tf", "infra/README.md"]))},
                fileWaits={"361": dict(lead="a", role="developer", files=["infra/README.md"], since=10, reason="write scope overlaps task #433"),
                           "433": dict(lead="b", role="developer", files=["infra/main.tf", "infra/README.md"], since=20,
                                       reason="write scope is next for task #361, which has waited for it longer")})


ISSUES = {"task-refinement-scope-refused.json": 432, "task-resting-after-yield.json": 432, "adopted-failed-check.json": 413,
          "adopted-qa-spent.json": 446, "adopted-scope-referral.json": 451}


def gates():
    """Each gate on the seated-Task path with what it is forced to say: name -> (seam, error factory or None)."""
    from kit.runtime.admission import FilesHeld, LaunchHeld
    from kit.runtime.broker import CapacityFull
    from kit.runtime.dispatch import BudgetExhausted, Refused
    from kit.runtime.reviews import ReviewStopped
    said = "forced by the rehearsal"
    table = {"no gate forced (GitHub and Governor unreachable)": (None, None)}
    for name, make in (("Refused", lambda: Refused(said)), ("LaunchHeld", lambda: LaunchHeld(said)),
                       ("ReviewStopped", lambda: ReviewStopped(said)), ("CapacityFull", lambda: CapacityFull(said)),
                       ("BudgetExhausted", lambda: BudgetExhausted(said)), ("FilesHeld", lambda: FilesHeld(said, ["a.txt"]))):
        table["dispatch " + name] = ("dispatch", make)
    table["lead request crashes (KeyError)"] = ("lead-request", lambda: KeyError("forced by the rehearsal"))
    table["every settle refused"] = ("settle", lambda: Refused(said))
    table["worker receipt refused 3 times"] = ("receipt", None)
    return table


def force(world, issue, seam, make):
    """Force one gate. The dispatch of an existing pull request is delegated before the admission, so its dispatch
    gate is the lead request."""
    from kit.runtime import dispatch
    if seam is None:
        return True
    state = world.store.state
    if seam == "receipt":
        turns = [row for row in state["actions"].values() if row.get("issue") == issue and row.get("stage") != "issue-team"
                 and row.get("status") == "acknowledged"]
        if not turns:
            return False
        turns[0]["receiptRefusal"] = dict(reason="Refused forced by the rehearsal", count=3, at=world.now)
        return True
    def refuse(**where):
        if where.get("issue") == issue:
            raise make()
    dispatch.FORCED[seam] = refuse
    if seam == "settle":
        return True
    if seam == "dispatch" and str(issue) not in state.get("tasks", {}):
        dispatch.FORCED["lead-request"] = refuse
    return True


if __name__ == "__main__":
    print("\n".join(lines_of(matrix())))
