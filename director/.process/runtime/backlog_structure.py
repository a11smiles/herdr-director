"""No Task with an undelivered blocker is under work, and every blockedBy edge sits at the level the backlog rules give it.

The rule, as plain if/then statements:

  IF an issue has an open blocker (its own blockedBy, or the blockedBy of its parent Requirement or that Requirement's
     Feature, which holds for all of its children) THEN it is not started: it is not selected, registered, seated or queued.
     "Held" has ONE definition: the readiness test selection itself runs (tracker.task_readiness with ancestors: the
     ready-check blocker condition, which counts a blockedBy edge between different parents too, and the
     ancestor_blockers Requirement and Feature rules under the project's featureBlockers mode). This module never
     judges a blocker by its own rule; it only asks that test, and takes a Task out only when that test refuses it.
  IF a registered Task is found with such a blocker and it has no published pull request and no development work of its
     own to keep THEN the process takes it out of the journal (its turns stay in the record as history), frees what it
     holds and says so; the blocker's delivery makes selection pick it again by itself. IF it has work to keep THEN it
     stays registered and is reported as blocked, apart from the queue (foresee.under_work, "blocked").
  IF a blockedBy edge joins two issues with different parents THEN the backlog rule is broken: the process says so and
     records the block at the level the rule gives (Requirement to Requirement under one Feature, otherwise Feature to
     Feature), through the registered issue editor, and removes the cross-parent edge only after the new one reads back.
     Until then the block holds: it counts as a blocker of the Task.

The graph is one paged GraphQL read of the open issues; nothing here asks a model."""
import sys
import threading
import time

from .dispatch import Refused

QUERY = ("query($owner:String!,$name:String!,$cursor:String){repository(owner:$owner,name:$name){issues(states:OPEN,first:100,"
         "after:$cursor){pageInfo{hasNextPage endCursor}nodes{number issueType{name}parent{number}"
         "blockedBy(first:50){nodes{number state}}}}}}")
WORK = ("development", "conformance", "qa", "completion", "publish-task-pr", "verify-task-completion")
LIVE = ("reserved", "launched", "acknowledged")
PAGES = 40
SAID = set()
INTERVAL = 300


def say(key, text, out=None):
    """A line said once for this key (a fault that persists is not repeated every pass)."""
    if key not in SAID:
        SAID.add(key)
        print(text, file=out or sys.stderr, flush=True)


def read_graph(binding, *, read=None):
    """{number: {kind, parent, blockers}} for every open issue; blockers are the open ones the tracker records."""
    if read is None:
        from .tracker import query as read
    owner, name = binding["slug"].split("/", 1)
    nodes, cursor = {}, None
    for _ in range(PAGES):
        argv = ["api", "graphql", "-f", "query=" + QUERY, "-F", "owner=" + owner, "-F", "name=" + name]
        if cursor:
            argv += ["-f", "cursor=" + cursor]
        page = ((read(argv) or {}).get("data") or {}).get("repository", {}).get("issues")
        if not isinstance(page, dict):
            raise Refused("the tracker returned no issue page")
        for node in page.get("nodes") or []:
            nodes[node["number"]] = dict(kind=(node.get("issueType") or {}).get("name"),
                                         parent=(node.get("parent") or {}).get("number"),
                                         blockers=sorted(b["number"] for b in (node.get("blockedBy") or {}).get("nodes") or []
                                                         if b.get("state") == "OPEN"))
        if not page["pageInfo"]["hasNextPage"]:
            return nodes
        cursor = page["pageInfo"]["endCursor"]
    raise Refused("the open issues are more than the backlog read allows")


def cross_parent(nodes):
    """[(blocked, blocker)] for each open edge between two issues of the same kind that do not share a parent."""
    found = []
    for number, node in sorted(nodes.items()):
        for blocker in node["blockers"]:
            other = nodes.get(blocker)
            if (other and node["kind"] in ("Task", "Requirement") and other["kind"] == node["kind"]
                    and node["parent"] is not None and other["parent"] is not None and node["parent"] != other["parent"]):
                found.append((number, blocker))
    return found


def level(nodes, blocked, blocker):
    """The (blocked, blocker) pair the edge belongs at: the two issues themselves when they share a parent, else their
    parents (Requirements under one Feature), else those parents' parents (Features). None when the climb has no end."""
    for _ in range(3):
        a, b = nodes.get(blocked), nodes.get(blocker)
        if not a or not b:
            return None
        if a["parent"] == b["parent"]:
            return blocked, blocker
        if a["parent"] is None or b["parent"] is None:
            return None
        blocked, blocker = a["parent"], b["parent"]
        if blocked == blocker:
            return None
    return None


def correct(binding, nodes, *, features=True, link=None, unlink=None, out=None):
    """Say each cross-parent edge and move it to its level through the issue editor: the new edge is written first, and the
    old one is removed only after that succeeded, so no dependency is ever dropped. Returns the edges moved."""
    if link is None or unlink is None:
        from .question_hold import edit

        def link(a, b):
            edit(binding, "blocked-by", a, b)

        def unlink(a, b):
            edit(binding, "unblock", a, b)
    moved = []
    for blocked, blocker in cross_parent(nodes):
        pa, pb = nodes[blocked]["parent"], nodes[blocker]["parent"]
        pair = level(nodes, blocked, blocker)
        if not (pair and nodes[pair[0]]["kind"] == "Feature" and not features):
            say(("fault", blocked, blocker), f"Backlog fault: #{blocked} is blocked by #{blocker}, which has a different parent "
                f"(#{pa} vs #{pb})", out)
        if not pair or pair == (blocked, blocker):
            continue
        if nodes[pair[0]]["kind"] == "Feature" and not features:
            # A repair never weakens a block: a Feature's edge holds no Task under this setting, so the edge stays on the Task.
            say(("order", blocked, blocker), f"Backlog fault: #{blocked} is blocked by #{blocker}, which has a different parent "
                f"(#{pa} vs #{pb}); not moved to Feature #{pair[0]}<-#{pair[1]} because Feature blocks do not hold Tasks under "
                "this project's setting (featureBlockers: order): the owner decides", out)
            continue
        try:
            if pair[1] not in nodes.get(pair[0], {}).get("blockers", []):
                link(*pair)
            unlink(blocked, blocker)
        except Refused as error:
            say(("refused", blocked, blocker, str(error)[:80]),
                f"Backlog fault: block #{blocked}<-#{blocker} is not moved to #{pair[0]}<-#{pair[1]}: "
                + " ".join(str(error).split())[:200], out)
            continue
        SAID.discard(("fault", blocked, blocker))
        moved.append((blocked, blocker, *pair))
        print(f"Backlog corrected: block #{blocked}<-#{blocker} moved to #{pair[0]}<-#{pair[1]}", file=out or sys.stderr, flush=True)
    return moved


def work_to_keep(state, key, task):
    """Whether this registered Task has a published pull request, a delivered head or a correction of its delivery gate: work
    of its own that is kept until it is delivered. A plan, a start and a development that delivered nothing are not."""
    return bool(task.get("publication") or task.get("prReceipt") or task.get("artifact") or task.get("gateCorrection"))


def live_lead(state, key):
    from .review_wait import team_lead
    lead = team_lead(state, key)
    return lead if lead.get("epoch") == state.get("epoch") and lead.get("status") in LIVE else None


def returned_holds(state, issue):
    """[(Task, kind)]: the Tasks that hold a Task returned to the backlog NOW, each registered and not delivered. The list the return
    recorded (`waitsOn`) names candidates only. A Task the return recorded as a blocker ("blocked") holds it until it is delivered (landed,
    or its claims released as merged, which the readiness test accepts as a merged blocker). Any other ("files") holds it only while it WRITES
    now (admission.writes_now, the reading the sweep and the dispatch share) and its claim meets the returned Task's recorded files (every
    claim, when the row records none)."""
    from .admission import claimed_files, merged_release, writes_now, writing
    row = (state.get("backlogReturns") or {}).get(str(issue)) or {}
    tasks, landed = state.get("tasks") or {}, state.get("landedTasks") or {}
    blockers = {str(n) for n in row.get("blockers") or []}
    files = None if row.get("files") is None else set(row["files"])
    found = []
    for n in row.get("waitsOn", []):
        task = tasks.get(str(n))
        if not isinstance(task, dict) or str(n) in landed:
            continue
        try:
            if str(n) in blockers:
                if not (merged_release(task) and writing(state, n, task) is not True):
                    found.append((n, "blocked"))
                continue
            if not writes_now(state, n, task):
                continue
            claim = set(claimed_files(task, state, n))
        except (KeyError, TypeError, ValueError, AttributeError):
            found.append((n, "blocked" if str(n) in blockers else "files"))
            continue
        if files is None or claim & files:
            found.append((n, "files"))
    return found


def record_delivered(store, snapshot, enabled, read=None):
    """Record on the journal what GitHub says: each registered, undelivered Task whose pull request is merged or whose issue is closed
    is marked in one journal write: publication.merged when its pull request is merged, closedOnGithub when its issue is closed with no merged
    pull request (cleared when a later read shows the issue open again). The journal never sees a merge a
    person or another machine made; every reading of who holds files or a blocker (admission.merged_release) then treats it as delivered.
    One batched read (merged_close.read_states) serves the pass; a read that fails leaves the record as it is. Returns the Tasks marked."""
    from .dispatch import check_epoch
    from .journal import Conflict
    from .merged_close import read_states
    for _ in range(8):
        tip, state = store.read()
        check_epoch(state, snapshot["epoch"])
        if not enabled() or state["owner"] != snapshot["owner"]:
            return []
        rows = {}
        for key, task in (state.get("tasks") or {}).items():
            if str(key).isdigit() and isinstance(task, dict) and key not in (state.get("landedTasks") or {}):
                publication = task.get("publication") if isinstance(task.get("publication"), dict) else {}
                released = any(isinstance(row, dict) and row.get("reason") == "merged" for row in (task.get("claimReleases") or {}).values())
                if not publication.get("merged") and not released:
                    # a Task recorded closed on GitHub is read again: the issue may be open again
                    rows[int(key)] = publication.get("pr") if type(publication.get("pr")) is int else None
        if not rows:
            return []
        try:
            found = (read or read_states)(state, rows)
        except Exception as error:
            say(("delivered", str(error)[:60]), "Delivered Tasks could not be read from GitHub: " + " ".join(str(error).split())[:160])
            return []
        if not isinstance(found, dict):
            # a reader that names the delivered Tasks only: merged when it has a pull request, else closed
            found = {n: ("merged" if rows.get(n) else "closed") for n in found}
        marked = []
        for key in sorted(set(found) & set(rows)):
            task = state["tasks"][str(key)]
            if found[key] == "merged":
                task.setdefault("publication", {})["merged"] = True
                marked.append(key)
            elif found[key] == "closed":
                if not task.get("closedOnGithub"):
                    marked.append(key)
                task["closedOnGithub"] = True
            elif task.pop("closedOnGithub", None):
                marked.append(key)
        if not marked:
            return []
        try:
            store.append(tip, state)
        except Conflict:
            continue
        return marked
    return []


def returned_wait(state, issue):
    """The Tasks a Task returned to the backlog still waits for (a blocker not delivered, or a Task that still edits the files it needs):
    selection does not start it again while any is. Said before any read of the tracker."""
    return [n for n, _ in returned_holds(state, issue)]


def returned_why(state, issue):
    """Why a returned Task is passed over, naming only the Tasks that hold it and the kind of hold ('' when none does)."""
    held = returned_holds(state, issue)
    parts = []
    for kind, text in (("blocked", "blocked by %s, not delivered"), ("files", "waits for files %s still edits")):
        names = ", ".join(f"#{n}" for n, k in held if k == kind)
        if names:
            parts.append(text % names)
    return "; ".join(parts)


def returned_held(state, issue):
    """What held a Task returned to the backlog for a blocker of any kind (a Task, a Requirement, a Feature) when it was returned:
    selection does not start it again until the sweep finds the readiness test passing. Said before any read of the tracker."""
    return list(((state.get("backlogReturns") or {}).get(str(issue)) or {}).get("held") or [])


def returned_passing(binding, state, *, ready=None):
    """The returned Tasks whose hold is over: delivered, registered again, or the readiness test selection runs (ancestors asked)
    names no blocker for them. A Task that cannot be measured stays returned."""
    if ready is None:
        from .tracker import task_readiness as ready
    over = set()
    for key, row in sorted((state.get("backlogReturns") or {}).items()):
        if key in (state.get("landedTasks") or {}) or key in (state.get("tasks") or {}):
            over.add(key)
        elif row.get("held") and not returned_wait(state, key):
            try:
                if not any(blocker_gap(g) for g in ready(binding["root"], int(key), ancestors=True)["gaps"]):
                    over.add(key)
            except Exception as error:
                say(("measure", key, str(error)[:60]), f"Task #{key} could not be measured for blockers: " + " ".join(str(error).split())[:160])
    return over


def returned_released(binding, state, *, ready=None):
    """The returned Tasks whose recorded blockers GitHub no longer shows: the journal named a blocker that is not delivered, but the
    readiness test selection runs (the same call as returned_passing and measure, asked here only for a Task a journal blocker still
    holds) finds no blocker gap, so the blocked-by link is gone from GitHub while the blocker stays open. GitHub is the record: the
    Task stops waiting for it. A Task that cannot be measured keeps waiting."""
    if ready is None:
        from .tracker import task_readiness as ready
    freed = set()
    for key, row in sorted((state.get("backlogReturns") or {}).items()):
        if key in (state.get("landedTasks") or {}) or key in (state.get("tasks") or {}):
            continue
        if not any(kind == "blocked" for _, kind in returned_holds(state, key)):
            continue
        try:
            if not any(blocker_gap(g) for g in ready(binding["root"], int(key), ancestors=True)["gaps"]):
                freed.add(key)
        except Exception as error:
            say(("measure", key, str(error)[:60]), f"Task #{key} could not be measured for blockers: " + " ".join(str(error).split())[:160])
    return freed


def blocker_gap(gap):
    """Whether a readiness gap is a blocker: the ready-check blocker condition, an ancestor (Requirement or Feature) block, or an
    open dependency of the Task's Requirement. Any other gap (a Question, a lane, sizing) is not a reason to take a Task out."""
    reason = str(gap.get("reason") or "")
    return bool(gap.get("ancestor") or reason.startswith(("Condition 5 failed", "open question dependency",
                                                           "open same-parent-peer dependency")))


def named(reason):
    """The issue a blocker gap names first: after "blocked by <kind> #N" for an ancestor, else the first #N."""
    import re
    found = re.search(r"blocked by \w+ #(\d+)", reason) or re.search(r"#(\d+)", reason)
    return int(found.group(1)) if found else None


def candidates(state):
    """The registered Tasks the journal lets the sweep take out: not delivered, no work to keep, no turn out, no Question
    they wait on. A Task with a live lead is stood down first by the sweep (it is not a candidate until that lead is settled)."""
    from .admission import turn_out
    from .question_hold import waiting
    asked = waiting(state)
    return [key for key, task in sorted((state.get("tasks") or {}).items())
            if key.isdigit() and key not in (state.get("landedTasks") or {}) and not work_to_keep(state, key, task)
            and not task.get("active") and not turn_out(state, key) and int(key) not in asked
            and not (task.get("ownerDecision") or {}).get("waitsOn")]


def journal_waits(state):
    """{Task: the registered, undelivered Tasks it waits for}: a park on Tasks or the claimant of its files, as the journal says."""
    from .seat_chain import waiting
    try:
        return {int(k): sorted(v) for k, v in waiting(state).items() if v}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {}


def measure(binding, state, *, ready=None, say_fault=None):
    """{Task: [(blocker number, its gap reason)]} for each candidate that the readiness test selection runs refuses for a blocker.
    A Task whose readiness cannot be measured is left as it is (selection would not start it either, and is told why)."""
    if ready is None:
        from .tracker import task_readiness as ready
    waits = journal_waits(state)
    found = {}
    for key in candidates(state):
        if waits.get(int(key)):
            continue
        try:
            gaps = ready(binding["root"], int(key), ancestors=True)["gaps"]
        except Exception as error:
            say(("measure", key, str(error)[:60]), f"Task #{key} could not be measured for blockers: " + " ".join(str(error).split())[:160])
            continue
        held = [(named(g["reason"]), g["reason"]) for g in gaps if blocker_gap(g)]
        if held:
            found[key] = held
    return found


def withdraw(state, key):
    """Take the Task out of the journal's registered Tasks and free what it holds. Its turns stay in `actions` and `stages`
    as history, which is what keeps any verdict it already has from being asked for again."""
    task = state["tasks"].pop(key)
    from .workflow import keep_plan
    keep_plan(state, key, task)
    for field in ("taskRecovery", "issueTeams", "fileWaits", "slotLent"):
        (state.get(field) or {}).pop(key, None)
    receipt = (task.get("ownerDecision") or {}).get("receipt")
    for ident in (receipt, (task.get("ownerDecision") or {}).get("asked")):
        (state.get("reviewAssignments") or {}).pop(ident, None)
    return task


RETURN_WINDOW = 3600   # a Task returned twice within this many seconds is a process fault: something started it past its blockers


def start_path(task):
    """How the Task that was withdrawn came to be registered, from what its registration recorded."""
    if task.get("startGroup") is not None:
        return f"a net new start group (position {task.get('groupOrder')})"
    if task.get("registrationOrigin"):
        return "a selection registration"
    return "a registration with no recorded origin (queue, repair or an earlier broker)"


def note_return(state, key, task, now):
    """Record the return; the line naming the process fault when the Task came back a second time within the hour, else ''."""
    log = state.setdefault("backlogReturnLog", {})
    times = [t for t in log.get(key, []) if now - t < RETURN_WINDOW] + [now]
    log[key] = times
    if len(times) != 2:
        return ""
    return (f"Process fault: Task #{key} was returned to the backlog twice within an hour; it was started again by "
            f"{start_path(task)} while its blocker was still undelivered")


def sweep_state(state, held, now, passing=(), released=()):
    """(changed, lines): stand a live lead of a blocked Task down, and withdraw each Task that selection's readiness test refuses for
    a blocker (`held`, from measure) or that waits for a registered Task (a park, the claimant of its files) and has no work to
    keep. The Task is recorded as returned, waiting for the registered Tasks only: selection does not start it while any of them
    is registered and undelivered, and the record clears the moment the last is delivered or returned."""
    waits = journal_waits(state)
    lines, changed = [], False
    for key in released:
        row = (state.get("backlogReturns") or {}).get(key)
        if row and row.get("blockers"):
            row["blockers"] = []
            changed = True
    for key in [k for k, row in (state.get("backlogReturns") or {}).items()
                if k in passing or (not returned_wait(state, k) and not row.get("held"))]:
        state["backlogReturns"].pop(key)
        changed = True
    for key in candidates(state):
        own = held.get(key) or []
        queued = waits.get(int(key)) or []
        if not own and not queued:
            continue
        lead = live_lead(state, key)
        if lead:
            lead.update(status="settled", disposition="returned-to-backlog")
            changed = True
            continue
        from .admission import claimed_files
        from .seat_chain import edges
        try:
            files = claimed_files(state["tasks"][key], state, key)
        except (KeyError, TypeError, ValueError, AttributeError):
            files = None
        parked = edges(state, False).get(int(key), set())
        task = withdraw(state, key)
        blocker = queued[0] if queued else own[0][0]
        state.setdefault("backlogReturns", {})[key] = dict(waitsOn=queued, at=now, blockers=[n for n in queued if n in parked],
                                                           files=files,
                                                           held=[" ".join(str(r).split())[:200] for _, r in own])
        fault = note_return(state, key, task, now)
        if fault:
            lines.append(fault)
        lines.append(f"Task #{key} returned to the backlog: blocked by #{blocker}, which is not delivered; it is selected "
                     f"again by itself when #{blocker} is delivered")
        changed = True
    return changed, lines


def return_blocked(store, snapshot, enabled, held, *, status=None, write=None, binding=None, clock=time.time, out=None, passing=(), released=()):
    """One journal write for the Tasks that go back to the backlog; the board returns to Todo for each that the process had
    moved to In Progress (the one board write made here), and each is said once. Returns the Tasks returned."""
    from .dispatch import check_epoch
    from .journal import Conflict
    for _ in range(8):
        tip, state = store.read()
        check_epoch(state, snapshot["epoch"])
        if not enabled() or state["owner"] != snapshot["owner"]:
            return []
        before = set(state["tasks"])
        changed, lines = sweep_state(state, held, int(clock()), passing, released)
        if not changed:
            return []
        try:
            store.append(tip, state)
        except Conflict:
            continue
        gone = sorted(before - set(state["tasks"]), key=int)
        for key in gone:
            restore_board(binding, int(key), status, write)
        for line in lines:
            print(line, file=out or sys.stderr, flush=True)
        return gone
    return []


def restore_board(binding, issue, status=None, write=None):
    """Todo again on the board for a Task whose registration moved it to In Progress; any other status is left as it is."""
    if binding is None:
        return False
    try:
        if status is None:
            from .task_completion import task_status as status
        if write is None:
            from .plan_limit import native_status as write
        from .tracker import status_names
        names = status_names()
        started = names["spelled"]("In Progress", names["names_of"](binding["project"].get("tracker")))
        if status(binding, issue) != started:
            return False
        write(binding, issue, names["spelled"]("Todo", names["names_of"](binding["project"].get("tracker"))), lambda: None)
        return True
    except Exception as error:
        say(("board", issue, str(error)[:60]), f"Task #{issue} board status was not set back to Todo: " + " ".join(str(error).split())[:160])
        return False


class Structure:
    """The sweep on its own thread, every INTERVAL seconds: read the open issues once, correct the cross-parent edges, then
    take back every registered Task that an open blocker holds and that has nothing to keep."""

    def __init__(self, cfg, store, enabled, *, clock=time.monotonic, read=None, ready=None, link=None, unlink=None, status=None, write=None, delivered=None):
        self.delivered = delivered
        self.cfg, self.store, self.enabled, self.clock = cfg, store, enabled, clock
        self.read, self.ready, self.link, self.unlink, self.status, self.write = read, ready, link, unlink, status, write
        self.due, self.thread = 0, None

    def poll(self):
        if self.clock() < self.due or (self.thread and self.thread.is_alive()):
            return
        self.due = self.clock() + INTERVAL
        self.thread = threading.Thread(target=self.run, name="backlog-structure", daemon=True)
        self.thread.start()

    def run(self):
        try:
            self.sweep()
        except Exception as error:
            from .seat_yield import fault
            say(("sweep", fault(error), str(error)[:60]), "Backlog structure sweep pending " + fault(error) + " "
                + " ".join(str(error).split())[:300])

    def sweep(self):
        from .config import project_binding
        if not self.enabled():
            return
        _, state = self.store.read()
        if not state or (state.get("owner") or {}).get("machine") != self.cfg["machine"]:
            return
        binding = project_binding(self.cfg["worktree"])
        if binding["slug"] != state["project"]:
            raise Refused("backlog structure belongs to another registered checkout")
        nodes = read_graph(binding, read=self.read)
        record_delivered(self.store, state, self.enabled, read=self.delivered)
        _, state = self.store.read()
        # The block holds until it is repaired (the readiness test counts a cross-parent edge): the Tasks it holds are taken back
        # first, then the edge is moved to its level.
        held = measure(binding, state, ready=self.ready)
        return_blocked(self.store, state, self.enabled, held, status=self.status, write=self.write, binding=binding,
                       passing=returned_passing(binding, state, ready=self.ready),
                       released=returned_released(binding, state, ready=self.ready))
        from .iteration_limits import feature_mode
        correct(binding, nodes, features=feature_mode(binding) != "order", link=self.link, unlink=self.unlink)
