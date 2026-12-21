"""A simulated world for rehearsing the process's own sweeps against a recorded state, with nobody doing anything.

One World owns everything outside the journal: the clock, Herdr (every terminal is live and idle from the start),
the host (unreachable), the launch of a lead or a worker (a terminal that never answers) and the Governor (out). It
is installed in one place, `World.installed()`: the clock and the command runner are replaced where the runtime
reads them, including the defaults its functions captured. A gate is forced through the runtime's one seam,
`dispatch.FORCED`. The sweeps that run are the process's real ones.
The pass is the broker's whole pass (monitor.DeliveryWatch.advance) and the minute's backlog selection
(DirectorChannel.scheduled_bootstrap) besides the lead service, the owner stops, the idle workers and the rulings.
A World has no tracker to select from and nobody acts in it: its selection ends at "no eligible Task".

FreshWorld is the other half: a project with one new Task on its board, a team that does its part (the lead sends
the dispatch the process names, each worker acknowledges and approves) and a host that answers the publication
(the project's start of the Task, the pull request, the checks). The Task goes from selection to Ready through the real selection,
admission, settlement and publication code; what the workers produced and what GitHub answered is supplied.
`stalled_at` stops the team at one stage, so the same path is rehearsed with nobody acting from there."""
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
            from kit.runtime import operational
            operational.return_holds(self.cfg, self.store)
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


FRESH = 700
HEAD = "d" * 40
PATH = ("selected", "refinement", "plan", "start", "development", "conformance", "qa", "completion", "publish-task-pr",
        "verify-task-completion", "complete")


class FreshWorld(World):
    """A project whose board holds one new Task, with a team and a host that do their part."""

    def __init__(self, root, *, stop_at=None, checks_after=3):
        source = json.loads((FIXTURES / "adopted-failed-check.json").read_text())
        state = dict(project=source["project"], epoch=source["epoch"], owner=source["owner"], actions={}, tasks={},
                     issueTeams={}, stages={}, scopeIntake=dict(issue=0, since="2026-01-01T00:00:00+00:00", adoptedBacklog=0))
        super().__init__(state, root)
        self.start = self.now = 1797600000
        self.stop_at, self.checks_after, self.checks, self.acts, self.publisher = stop_at, checks_after, [], [], None
        self.ready, self.board, self.placed, self.seats, self.more = True, {}, {}, None, []
        self.measure = None  # issue -> the conditions the project's readiness check fails for it now
        self.began = None  # the commit the project's start command says the Task's branch began from

    def binding(self, cwd=None):
        found = super().binding(cwd)
        found["project"]["tracker"] = dict(statusField="Status", owner="o", number=1)
        return found

    @contextlib.contextmanager
    def installed(self):
        from kit.runtime import director_channel, scope_intake, tracker
        from kit.runtime.plans import save_bytes
        from kit.runtime.task_publication import TaskPublication
        row = dict(issue=FRESH, status="Todo", parent=70, item="ITEM_700")
        task = dict(number=FRESH, title="Fresh", body="## Acceptance criteria\n1. It works.\n- Lane: Standard\n", state="OPEN",
                    createdAt="2026-12-01T00:00:00Z", updatedAt="2026-12-01T00:00:00Z",
                    closedByPullRequestsReferences=dict(totalCount=0))
        register = scope_intake.register_selected
        def registered(cfg, store, binding, queue, claimed, epoch, enabled, **options):
            return register(cfg, store, binding, queue, claimed, epoch, enabled,
                            observe=lambda binding, row: (dict(task), ["It works."]),
                            ready=tracker.ready_in_checkout if self.measure else (lambda root, issue: issue != FRESH or self.ready),
                            **options)
        kept = {name: getattr(director_channel, name) for name in ("selection_queue", "selected_iteration", "register_selected")}
        readiness = tracker.task_readiness
        if self.measure:
            # the project's readiness check as the host answers it: the conditions it fails, in its own words
            tracker.task_readiness = lambda root, issue, **options: dict(
                issue=issue, ready=not self.measure(issue), gaps=[dict(issue=issue, reason=line) for line in self.measure(issue)],
                notes=[], size=None)
        with super().installed():
            director_channel.selection_queue = lambda *a, **k: dict(iteration="MVP1", issues=[dict(row, **self.placed), *self.more], existing=[],
                                                                    finished=[], others=[], **self.board)
            director_channel.selected_iteration = lambda binding: "MVP1"
            director_channel.register_selected = registered
            plan = save_bytes(Path(self.cfg["witness"]).with_suffix(".plans"),
                              b"## Criterion 1\nIt works.\nRun the check.\n## Scope\n- `src/feature.py`\n")
            def assessed(action, digest, outcome):
                if action["stage"] == "refinement":
                    return dict(plan=plan, resources=dict(sql=False, heavy=False, files=["src/feature.py"]), reviewContract=None)
                return {}
            broker = self.channel.broker
            broker.verify_assessment, broker.verify_head = assessed, (lambda *a: None)
            def measured(state, issue):
                # The project's own launch rules: the files are claimed by the real rule, and the board is one the
                # project starts a Task on before its development may launch.
                from kit.runtime.admission import check_files
                files, hot = check_files(self.binding(), state, issue, state["tasks"][str(issue)]["resources"]["files"])
                return dict(hotFiles=hot, writeFiles=files, policy="launch-rules", requiresStart=True)
            broker.project_admission = measured
            self.publisher = TaskPublication(self.cfg, self.store, lambda: True, admission=measured,
                                             check_start=lambda issue: None)  # the Task is in the selected iteration
            try:
                yield self
            finally:
                for name, value in kept.items():
                    setattr(director_channel, name, value)
                tracker.task_readiness = readiness
                self.publisher.close()

    def capacity(self):
        cap, live = super().capacity()
        return self.seats or cap, live

    def sweeps(self):
        return (*super().sweeps(), ("publication", self.publication))

    def publication(self):
        """The publication sweep against a host that answers: the start is accepted, the pull request opens, its
        checks run for a few passes and then pass."""
        def complete(binding, state, issue, storage, qa_storage, fence):
            self.checks.append(self.now)
            if len(self.checks) < self.checks_after:
                return dict(next="await-task-checks", checks=["ci"], head=HEAD)
            return dict(next="complete", pr=901, head=HEAD, status="Ready")
        if self.stage() in ("start", "publish-task-pr", "verify-task-completion") and self.stopped():
            return
        def publish(*a):
            if self.began == HEAD:
                # the branch holds no commit of its own: the host opens no pull request for it
                from kit.runtime.dispatch import Refused
                raise Refused("open-pr: gh pr create failed (exit 1): No commits between main and issue-%d" % FRESH)
            return dict(merged=False, pr=901, head=HEAD, branch="issue-%d" % FRESH)
        def start(binding, state, issue, *rest):
            began = dict(head=self.began, branch="issue-%d" % FRESH) if self.began else {}
            return dict(began, plan=state["tasks"][str(issue)]["approvedPlan"], status="In progress")
        self.publisher.advance(publish=publish, materialize=lambda cfg, state, issue: dict(repository="x", revision=HEAD),
                               complete=complete, start=start)

    def fail_launch(self, stage, reason="worker checkout could not be prepared"):
        """From now on every launch of this stage fails before its worker starts."""
        from kit.runtime.effects import NotDelivered
        def failing(action):
            raise NotDelivered(reason)
        self.channel.broker.executor[stage] = failing

    def stage(self):
        """Where the Task is on its path: "selected" before its first turn, the stage of its turn out, else its own."""
        state = self.store.state
        task = state["tasks"].get(str(FRESH))
        if not task:
            return None
        out = [row["stage"] for row in state["actions"].values() if row["stage"] != "issue-team" and row["status"] != "settled"]
        if out:
            return out[0]
        if (task["stage"] == "development" and (task.get("launchAdmission") or {}).get("requiresStart")
                and (task.get("started") or {}).get("plan") != task.get("approvedPlan")):
            return "start"
        return "selected" if not state["stages"] else task["stage"]

    def stopped(self):
        return self.stop_at is not None and self.stage() == self.stop_at

    def team_acts(self):
        """One act of the team in this minute: a worker's acknowledgment or approval, else the dispatch its lead owes.
        Returns what was done, or None."""
        from kit.runtime import issue_team
        _, state = self.store.read()
        if self.stopped():
            return None
        lead = next((row for row in state["actions"].values() if row["stage"] == "issue-team" and row["status"] == "acknowledged"), None)
        out = [row for row in state["actions"].values() if row["stage"] != "issue-team" and row["status"] in ("reserved", "launched", "acknowledged")]
        if out:
            row = out[0]
            request = dict(schema=1, operation="ack", project=state["project"], issue=row["issue"], stage=row["stage"], cause=row["id"],
                           epoch=state["epoch"], expires=self.now + 600, target=row.get("terminal"))
            if row["status"] == "acknowledged":
                request.update(operation="settle", target="approved")
                if row["stage"] in ("refinement", "qa", "completion"):
                    request["assessment"] = hashlib.sha256(("%s %s" % (row["stage"], row["id"])).encode()).hexdigest()
                if row["stage"] == "development":
                    request["head"] = HEAD
            self.channel.broker.admit(request)
            done = "%s %s" % (request["operation"], row["stage"])
        elif lead:
            step = issue_team.owed_step(self.channel, state, lead)
            found = issue_team.OWED_DISPATCH.match(step or "")
            if not found:
                return None
            packet = dict(operation="dispatch-role", issue=FRESH, role=found.group(4),
                          nonce=hashlib.sha256(("%s %s" % (step, self.now)).encode()).hexdigest()[:32])
            issue_team.member_request(self.channel, self.area(lead["id"]), state, lead, packet)
            done = "dispatch " + found.group(4)
        else:
            return None
        self.acts.append((self.now, done))
        return done

    def walk(self, minutes=60):
        """A pass a minute, the team acting after each. Returns (the stages the Task stood at in order, the sweeps
        that raised)."""
        trail, failed = [], []
        for _ in range(minutes):
            failed += self.step(60)
            self.team_acts()
            stage = self.stage()
            if stage and (not trail or trail[-1] != stage):
                trail.append(stage)
            if self.stopped():
                break
        return trail, failed


def fresh_path(minutes=90):
    """The fresh Task's path with the team stopping at each stage in turn and nobody acting from there: rows of
    (stage, result of `rehearse`)."""
    import tempfile
    rows = []
    for stage in PATH[:-1]:
        with tempfile.TemporaryDirectory() as root:
            world = FreshWorld(root, stop_at=stage)
            with world.installed():
                trail, failed = world.walk()
                reached = world.stopped()
                result = rehearse(world, FRESH, minutes=minutes) if reached else None
                if result:
                    result["place"] = world.stage()
                rows.append((stage, result, trail, failed))
    return rows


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
        if task and seat_yield.no_team_reason(state, issue, now):
            # The process carries the stage itself: its lead was stood down on the pass that saw it, and the place is named.
            return False, "process owns it: " + seat_yield.no_team_reason(state, issue, now)[:120]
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


def two_iterations(root, *, ready):
    """A project with one team seat, free: existing PR #461 of Task #451 in iteration S2 was resumed and waits for a
    seat, and the board holds an unstarted Task of the earlier iteration MVP1 that is ready to start, or is not."""
    world = FreshWorld(root)
    world.ready, world.seats = ready, 1
    world.board = dict(starts={"MVP1": "2026-12-01", "S2": "2026-12-15"}, titles={"MVP1": "MVP1", "S2": "S2"})
    world.placed = dict(iteration="MVP1")
    world.store.state["migrationInventory"] = {"451": dict(
        pr=461, head="4" * 40, next="resume-existing-pr", evidence="e" * 64, criteriaDigest="c" * 64, observedAt=world.now - 60,
        row=dict(issue=451, status="Not Ready", iteration="S2"), slotWait=world.now - 3600, slotResumed=True,
        iterationStart="2026-12-15", minimumSpent=dict(plan=0, conformance=0))}
    return world


def kept_later_slot(root, *, ready, registered=False):
    """A project with one team seat, free. Task #157 is held until Task #601 is delivered, so a slot is kept for #601,
    which belongs to the later iteration S2 and can start. The board also holds an unstarted Task of the earlier
    iteration MVP1 that is ready to start, or is not."""
    world = FreshWorld(root)
    world.ready, world.seats = ready, 1
    world.board = dict(starts={"MVP1": "2026-12-01", "S2": "2026-12-15"}, titles={"MVP1": "MVP1", "S2": "S2"})
    world.placed = dict(iteration="MVP1")
    world.more = [dict(issue=601, status="Todo", parent=70, item="ITEM_601", iteration="S2")]
    world.store.state["tasks"]["157"] = dict(
        stage="owner-decision", active=None, slotEpoch=world.store.state["epoch"], scope_evidence="e" * 64, criteria=["It works."],
        ownerDecision=dict(ask=False, at=world.now - 3600, noticed=True, resume="qa", stage="qa", waitsOnTasks=[601],
                           reason="Task #601 blocks it and is delivered first"))
    if registered:
        # the blocker was started earlier and released: it waits for a free seat and asks for one by itself
        world.more = []
        world.store.state["boardOrder"] = dict(working="2026-12-01", at=world.now - 60)
        world.store.state["tasks"]["601"] = dict(
            stage="development", active=None, slotEpoch=world.store.state["epoch"], scope_evidence="e" * 64, criteria=["It works."],
            slotWait=world.now - 600, iterationStart="2026-12-15")
    return world


def asks_seat(world, issue):
    """Why the process refuses this Task a team seat now, or None when it may take one."""
    from kit.runtime.broker import CapacityFull
    from kit.runtime.director import occupied_issues, require_slot
    cap, live = world.capacity()
    state = world.store.read()[1]
    try:
        require_slot(state, occupied_issues(state, live), cap, issue)
    except CapacityFull as refused:
        return str(refused)


def empty_delivery_stop():
    """Task #123 as a Task was recorded on 19 December: its developer handed off the commit its branch started from,
    conformance, QA and completion approved that head, publication was refused for 30 minutes because the host opens
    no pull request without a commit, the Task gave up its seat and the Governor held it for a process repair."""
    key = lambda letter: letter * 64
    head = "d7df806a" + "0" * 32
    turn = lambda letter, stage, **more: dict(dict(id=key(letter), issue=123, stage=stage, epoch=11, status="settled",
                                                   disposition="approved", plan="plan"), **more)
    actions = {key("l"): turn("l", "issue-team", disposition="interrupted", seatYield=dict(step="s", at=3000)),
               key("p"): turn("p", "plan"), key("d"): turn("d", "development", head=head),
               key("c"): turn("c", "conformance", inputHead=head), key("q"): turn("q", "qa", inputHead=head),
               key("h"): turn("h", "completion", inputHead=head)}
    refused = ("publish-task-pr has been refused for 30 minutes for the same reason (project PR opener needs readback: "
               "open-pr: gh pr create failed (exit 1): No commits between main and issue-123-site-build)")
    task = dict(stage="owner-decision", active=None, approvedPlan="plan", candidatePlan="plan", artifact=key("d"), prReceipt=key("h"),
                qaReceipt=key("q"), criteria=["The build script assembles the pages."], slotEpoch=11, slotWait=3000, slotYielded=3000,
                iterationStart="2026-11-30", scope_evidence="e" * 64,
                launchAdmission=dict(hotFiles=[], policy="launch-rules", requiresStart=True, writeFiles=["site/build.ts", "site.toml"]),
                started=dict(branch="issue-123-site-build", head=head, plan="plan", status="In progress"),
                governorRulings=[dict(at=3100, case="stop/task/" + key("s") + "/0", choice="hold-for-process-repair", ran=8,
                                      reason="The process must stop retrying a create call that cannot succeed.")],
                ownerDecision=dict(ask=False, asked=key("a"), at=3200, governor="stop", receipt=key("r"), resume="publish-task-pr",
                                   stage="publish-task-pr", stopped=refused, reason=refused + "; the Governor decides how it goes on"))
    return dict(project="o/r", epoch=11, owner=dict(machine="m", terminal="t0"), actions=actions, landedTasks={}, migrationInventory={},
                stages={"123/plan": [key("p")], "123/development": [key("d")]}, issueTeams={"123": key("l")}, tasks={"123": task})


def stranded_turn():
    """Task #341 as recorded on 19 December: it gave up its seat after 15 idle minutes with its developer's refused
    handoff still out, and the developer's container ended afterwards. Four other Tasks are seated and Task #7 has
    waited for a seat longer than #341."""
    key = lambda letter: letter * 64
    lead = lambda letter, issue: dict(id=key(letter), issue=issue, stage="issue-team", epoch=1, status="acknowledged",
                                      terminal="t" + letter, reservedAt=5000, acknowledgedAt=5000)
    actions = {key(letter): lead(letter, issue) for letter, issue in (("a", 1), ("b", 2), ("c", 3), ("d", 4))}
    actions[key("e")] = dict(lead("e", 341), status="settled", disposition="interrupted", settledAt=4000, reservedAt=1000,
                             acknowledgedAt=1000, seatYield=dict(step="s", at=4000))
    actions[key("f")] = dict(id=key("f"), issue=341, stage="development", epoch=1, status="acknowledged", terminal="t56h",
                             ordinal=1, reservedAt=2000, acknowledgedAt=2100, receiptRefusal=dict(
                                 count=3, reason="a correction that needs files outside the plan is a plan scope decision"))
    task = lambda stage, **more: dict(dict(stage=stage, active=None, slotEpoch=1, scope_evidence="e", criteria=["It works."]), **more)
    return dict(project="o/r", epoch=1, owner=dict(machine="m", terminal="t0"), stages={"341/development": [key("f")]},
                landedTasks={}, actions=actions, migrationInventory={},
                issueTeams={"1": key("a"), "2": key("b"), "3": key("c"), "4": key("d"), "341": key("e")},
                tasks={"1": task("development"), "2": task("development"), "3": task("development"), "4": task("development"),
                       "7": task("development", slotWait=3000),
                       "341": task("development", active=key("f"), slotWait=4000, slotYielded=4000,
                                   seatYields=[dict(kind="owed", at=4000, mark="m", step="s", lead=key("e"))])})


def seated(world):
    """(cap, the issues that hold a seat) as the process counts them."""
    from kit.runtime.director import occupied_issues
    cap, live = world.capacity()
    return cap, occupied_issues(world.store.state, live)


def file_triangle():
    """The three Tasks recorded on 19 December at 10:11Z, all without a seat. #361 holds its files and is back from QA
    for a correction; #433 asked for files #361 and a repair of #447 edit and has waited longest; #432 asked for
    files of both and waits behind them. Each gave its seat up for files; the repair of #447 is still out."""
    claim = lambda *files: dict(policy="launch-rules", hotFiles=[], writeFiles=list(files))
    task = lambda stage, at, files, blockers: dict(
        stage=stage, active=None, slotEpoch=1, scope_evidence="e", launchAdmission=claim(*files), resources=dict(files=list(files)),
        slotWait=at, slotYielded=at, seatYields=[dict(kind="files", at=at, blockers=blockers, mark="m")])
    lead = lambda key, issue: dict(id=key, issue=issue, stage="issue-team", epoch=1, status="settled", disposition="interrupted")
    wait = lambda key, since, files, reason: dict(lead=key, role="developer", files=list(files), since=since, reason=reason)
    a, b, c = ["infra/outputs.tf", "infra/compute.tf"], ["infra/compute.tf", "infra/main.tf", "tools/check.mjs"], ["infra/outputs.tf", "infra/main.tf"]
    return dict(project="o/r", epoch=1, owner=dict(machine="m", terminal="t0"), stages={"361/development": ["d1"]}, landedTasks={},
                migrationInventory={},
                tasks={"361": task("qa", 300, a, [433]), "433": task("conformance", 100, b, [447]), "432": task("development", 400, c, [433])},
                actions=dict(l361=lead("l361", 361), l433=lead("l433", 433), l432=lead("l432", 432),
                             repair=dict(id="repair", issue=447, stage="development", epoch=1, status="acknowledged", repairPr=454,
                                         repairFiles=["tools/check.mjs"], terminal="t9")),
                issueTeams={"361": "l361", "433": "l433", "432": "l432"},
                fileWaits={"433": wait("l433", 90, b, "write scope overlaps repair for task #447"),
                           "361": wait("l361", 280, a, "write scope is next for task #433, which has waited for it longer"),
                           "432": wait("l432", 390, c, "write scope is next for task #433, which has waited for it longer")})


def run_triangle(state, binding, *, minutes=60, cap=3, work=3):
    """A pass a minute over the file triangle with the process's own rules: who rests (seat_yield.resting), who is
    next for a seat (director.slot_queue, require_slot), whether a developer dispatch is admitted (admission.
    check_files) and what a refused seat does after two minutes (seat_yield.give_up). An admitted Task develops for
    `work` minutes and completes; the repair of #447 ends after ten. Returns (the Tasks in the order they completed,
    what happened each minute, how often each Task was seated)."""
    from kit.runtime import admission, director, seat_yield
    from kit.runtime.broker import CapacityFull
    done, trail, seatings, busy, refused = [], [], {}, {}, {}
    for minute in range(1, minutes + 1):
        now = 1000 + 60 * minute
        if minute == 10:
            state["actions"]["repair"]["status"] = "settled"
        for issue in list(busy):
            if now >= busy[issue]:
                state["tasks"][str(issue)].update(stage="complete", active=None)
                state["actions"][state["issueTeams"][str(issue)]]["status"] = "settled"
                state["actions"]["dev%d" % issue]["status"] = "settled"
                done.append(issue)
                trail.append((minute, issue, "complete"))
                del busy[issue]
        seated = {int(key) for key, lead in state["issueTeams"].items() if state["actions"][lead]["status"] != "settled"}
        for issue in director.slot_queue(state, now):
            try:
                director.require_slot(state, seated, cap, issue)
            except CapacityFull:
                continue
            key = "lead%d-%d" % (issue, minute)
            state["actions"][key] = dict(id=key, issue=issue, stage="issue-team", epoch=1, status="acknowledged", terminal="t" + key)
            state["issueTeams"][str(issue)] = key
            for name in ("slotWait", "slotYielded"):
                state["tasks"][str(issue)].pop(name, None)
            seated.add(issue)
            seatings[issue] = seatings.get(issue, 0) + 1
            trail.append((minute, issue, "seated"))
        for issue in sorted(seated - set(busy)):
            task, lead = state["tasks"][str(issue)], state["actions"][state["issueTeams"][str(issue)]]
            try:
                admission.check_files(binding, state, issue, task["resources"]["files"])
            except admission.FilesHeld as held:
                since = refused.setdefault(issue, now)
                prior = state["fileWaits"].get(str(issue)) or {}
                state["fileWaits"][str(issue)] = dict(lead=lead["id"], role="developer", files=held.files, reason=str(held),
                                                      since=prior.get("since", now) if prior.get("lead") == lead["id"] else now)
                if now - since >= seat_yield.FILES_AFTER:
                    seat_yield.give_up(state, lead, "its dispatch waits for files another Task is editing: %s" % held, now,
                                       kind="files", bound=seat_yield.FILES_AFTER)
                    refused.pop(issue)
                    trail.append((minute, issue, "yielded: %s" % held))
                continue
            refused.pop(issue, None)
            state["fileWaits"].pop(str(issue), None)
            state["actions"]["dev%d" % issue] = dict(id="dev%d" % issue, issue=issue, stage="development", epoch=1, status="acknowledged",
                                                     terminal="td%d" % issue)
            task.update(stage="development", active="dev%d" % issue)
            busy[issue] = now + 60 * work
            trail.append((minute, issue, "develops"))
    return done, trail, seatings


def place_of(state, issue):
    from kit.runtime import places
    return places.task_place(state, issue)


def verification_wait(issue=434):
    """A Task whose plan declares no repository change, at the moment its plan reviewer approved it: built with the
    process's own steps, with its lead still seated when the approval lands."""
    from kit.runtime import operational
    from kit.runtime.dispatch import acknowledge, new_state, settle
    from kit.runtime.workflow import authorize_draft, authorize_stage, begin_task, finish_stage
    state = new_state("o/r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t0"), issueTeams={str(issue): "1" * 64}, landedTasks={})
    state["actions"]["1" * 64] = dict(id="1" * 64, issue=issue, stage="issue-team", epoch=1, status="acknowledged", terminal="t5",
                                    reservedAt=10, acknowledgedAt=10)
    begin_task(state, issue, ["The live setting holds.", "The live check passes."])
    task = state["tasks"][str(issue)]
    draft = authorize_draft(state, issue, 1)
    acknowledge(state, draft["id"], 1, "t6")
    settle(state, draft["id"], 1, "approved")
    task.update(active=None, candidatePlan="p" * 64, probeContracts=[dict(
        id="live-check", criterion="The live check passes.", entry="pnpm check:live", actions=[], environments=["a checkout of main"],
        target="the hosted repository", postcondition="exit 0")])
    operational.record_draft(task, dict(plan="p" * 64, noChange="the criteria are settings of the hosted repository"))
    review = authorize_stage(state, issue, "plan", 1)
    review["plan"] = "p" * 64
    acknowledge(state, review["id"], 1, "t7")
    finish_stage(state, issue, review["id"], 1, "approved")
    review["settledAt"] = 20
    task["approvedPlan"] = "p" * 64
    operational.park(state, review, 20)
    return state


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
