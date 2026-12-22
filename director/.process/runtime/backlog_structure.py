"""No Task with an undelivered blocker is under work, and every blockedBy edge sits at the level the backlog rules give it.

The rule, as plain if/then statements:

  IF an issue has an open blocker (its own blockedBy, or the blockedBy of its parent Requirement or that Requirement's
     Feature, which holds for all of its children) THEN it is not started: it is not selected, registered, seated or queued.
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
         "after:$cursor){pageInfo{hasNextPage endCursor}nodes{number issueType{name}parent{number}labels(first:30){nodes{name}}"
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
                                         labels=sorted(l["name"] for l in (node.get("labels") or {}).get("nodes") or []),
                                         blockers=sorted(b["number"] for b in (node.get("blockedBy") or {}).get("nodes") or []
                                                         if b.get("state") == "OPEN"))
        if not page["pageInfo"]["hasNextPage"]:
            return nodes
        cursor = page["pageInfo"]["endCursor"]
    raise Refused("the open issues are more than the backlog read allows")


def feature_holds(nodes, feature, mode, debt="debt"):
    """Whether an open Feature blocker holds the Tasks of the Feature it blocks, under the project's featureBlockers mode:
    "order" never; "all" always; "planned" while it has an open Requirement or Bug that is not debt."""
    if mode == "all":
        return True
    if mode != "planned":
        return False
    return any(node["parent"] == feature and node["kind"] in ("Requirement", "Bug") and debt not in node.get("labels", [])
               for node in nodes.values())


def held_by(nodes, number, features="all", debt="debt"):
    """{blocker: the issue whose edge it is}: the open blockers of this issue, of its parent and of that parent's
    parent. An edge of the parent holds for every child; an open blocker is undelivered whatever it waits on itself.
    A Feature's edge holds a blocker under the project's featureBlockers mode (`features`; True is "all", False "order"):
    selection holds a Task on a Feature's block under the same mode, and the two never disagree."""
    mode = {True: "all", False: "order"}.get(features, features)
    found, here, seen = {}, number, set()
    while here is not None and here in nodes and here not in seen:
        seen.add(here)
        for blocker in nodes[here]["blockers"]:
            if nodes[here]["kind"] != "Feature" or feature_holds(nodes, blocker, mode, debt):
                found.setdefault(blocker, here)
        here = nodes[here]["parent"]
    return found


def chain(nodes, blocker, limit=6):
    """The open blockers a blocker itself waits on, for the line that names it."""
    waits, front = [], [blocker]
    while front and len(waits) < limit:
        for number in nodes.get(front.pop(0), {}).get("blockers", []):
            if number not in waits:
                waits.append(number)
                front.append(number)
    return waits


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


def returned_wait(state, issue):
    """The Tasks a Task returned to the backlog still waits for (a blocker or the claimant of its files that is registered and
    not delivered): selection does not start it again while any is. Said before any read of the tracker."""
    row = (state.get("backlogReturns") or {}).get(str(issue)) or {}
    return [n for n in row.get("waitsOn", []) if str(n) in (state.get("tasks") or {}) and str(n) not in (state.get("landedTasks") or {})]


def blocked_tasks(state, nodes, features=True, debt="debt"):
    """{Task: {blocker: via}} for each registered, undelivered Task that an open blocker holds: a blocker the tracker records
    (its own, its Requirement's, its Feature's), a Task it waits for in the journal, or the claimant of its files."""
    from .seat_chain import waiting
    try:
        waits = waiting(state)
    except (KeyError, TypeError, ValueError, AttributeError):
        waits = {}
    found = {}
    for key, task in sorted((state.get("tasks") or {}).items()):
        if not key.isdigit() or key in (state.get("landedTasks") or {}) or int(key) not in nodes:
            continue
        held = held_by(nodes, int(key), features, debt)
        for number in waits.get(int(key), ()):
            held.setdefault(number, int(key))
        if held:
            found[key] = held
    return found


def withdraw(state, key):
    """Take the Task out of the journal's registered Tasks and free what it holds. Its turns stay in `actions` and `stages`
    as history, which is what keeps any verdict it already has from being asked for again."""
    task = state["tasks"].pop(key)
    for field in ("taskRecovery", "issueTeams", "fileWaits", "slotLent"):
        (state.get(field) or {}).pop(key, None)
    receipt = (task.get("ownerDecision") or {}).get("receipt")
    for ident in (receipt, (task.get("ownerDecision") or {}).get("asked")):
        (state.get("reviewAssignments") or {}).pop(ident, None)
    return task


def sweep_state(state, nodes, now, features=True, debt="debt"):
    """(changed, lines): stand a live lead of a blocked planning Task down, and withdraw each blocked Task that has no work
    to keep and a blocker nobody is working on."""
    from .admission import turn_out
    from .question_hold import waiting
    asked = waiting(state)
    lines, changed = [], False
    for key in [k for k in (state.get("backlogReturns") or {}) if not returned_wait(state, k)]:
        state["backlogReturns"].pop(key)
        changed = True
    for key, held in blocked_tasks(state, nodes, features, debt).items():
        task = state["tasks"][key]
        if (work_to_keep(state, key, task) or task.get("active") or turn_out(state, key) or int(key) in asked
                or (task.get("ownerDecision") or {}).get("waitsOn")):
            continue
        lead = live_lead(state, key)
        if lead:
            lead.update(status="settled", disposition="returned-to-backlog")
            changed = True
            continue
        withdraw(state, key)
        blocker = sorted(held)[0]
        state.setdefault("backlogReturns", {})[key] = dict(waitsOn=sorted(held), at=now)
        lines.append(f"Task #{key} returned to the backlog: blocked by #{blocker}, which is not delivered; it is selected "
                     f"again by itself when #{blocker} is delivered")
        changed = True
    return changed, lines


def return_blocked(store, snapshot, enabled, nodes, *, features=True, debt="debt", status=None, write=None, binding=None, clock=time.time, out=None):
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
        changed, lines = sweep_state(state, nodes, int(clock()), features, debt)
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

    def __init__(self, cfg, store, enabled, *, clock=time.monotonic, read=None, link=None, unlink=None, status=None, write=None):
        self.cfg, self.store, self.enabled, self.clock = cfg, store, enabled, clock
        self.read, self.link, self.unlink, self.status, self.write = read, link, unlink, status, write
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
        from .iteration_limits import feature_mode
        nodes = read_graph(binding, read=self.read)
        # The block holds until it is repaired: the Tasks it holds are taken back first, then the edge is moved.
        features = feature_mode(binding)
        return_blocked(self.store, state, self.enabled, nodes, features=features, debt=binding["project"].get("labels", {}).get("debt", "debt"), status=self.status,
                       write=self.write, binding=binding)
        correct(binding, nodes, features=features != "order", link=self.link, unlink=self.unlink)
