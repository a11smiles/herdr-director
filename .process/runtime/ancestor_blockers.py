"""Whether a Task may start while a parent of it is blocked.

Items under one parent cannot block items under another parent: a dependency across parents is recorded at the
parent level (a Task by a Task only within one Requirement, a Requirement by a Requirement only within one Feature,
otherwise a Feature by a Feature). So a block on a parent holds for every child, and a Task waits for it:

* Requirement rule (always): while its Requirement or Bug is blocked by a Requirement or Bug that is not delivered. A
  blocking Requirement is delivered when it is closed, or when every Task under it has a merged closing change (the
  `delivered` notion of the readiness check, without a branch start); one with no Tasks counts only when closed.
* Feature rule, by the project's `tracker.featureBlockers` (runtime/iteration_limits.feature_mode):
  "order" never holds a Task (the default); "planned" holds while the Feature is blocked by an open Feature that
  still has an undelivered Requirement or Bug without the project's debt label; "all" holds while the blocking
  Feature has any undelivered Requirement or Bug, debt included, or is open with none. A Feature blocked by a
  blocked Feature is blocked (a cycle ends the walk).

The rule applies to STARTING and SELECTING a Task only. A Task already under work (seated, In Progress, with an open
pull request) is never stopped by it: the readiness of started work (tracker.started_gaps, admission) does not ask
for it, and selection reaches the check only for a Task that has no earlier delivery to resume.

Cost: one pass of selection reads each Requirement's and Feature's issue, blockers and children at most once
(`Pass`, begun by selection), through tracker.query and so through the rate-limited GitHub gateway. A read that fails
leaves the Task "not startable: cannot verify ancestor blockers" for that pass and is logged once, never startable
by default."""
import runpy
import sys
import time
from pathlib import Path

from .dispatch import Refused

UNVERIFIED = "not startable: cannot verify ancestor blockers"
KINDS = ("Requirement", "Bug")
MODES = ("order", "planned", "all")
TTL = 60  # seconds a pass that selection did not begin stays valid


def native():
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/ready-check.py"))


def numbers(items):
    return ", ".join("#%d" % item for item in items)


def number_of(url):
    return None if not url else int(str(url).rstrip("/").rsplit("/", 1)[-1])


class Pass:
    """The reads of one selection pass, each made once. `read` is tracker.query; `delivered(task_row)` says whether
    a Task has a merged closing change."""

    def __init__(self, binding, *, read=None, delivered=None, parents=None, mode=None, clock=time.time, out=None):
        from .tracker import query
        self.binding, self.read, self.clock = binding, read or query, clock
        self.out = out or (lambda text: print(text, file=sys.stderr, flush=True))
        self.born = clock()
        self.parents = dict(parents or {})
        self.memo = {}
        self.logged = False
        self.delivery = delivered
        self.mode_value = mode
        self.loaded = None

    @property
    def native(self):
        if self.loaded is None:
            self.loaded = native()
        return self.loaded

    @property
    def labels(self):
        return self.binding["project"].get("labels", {})

    @property
    def debt(self):
        return self.labels.get("debt", "debt")

    def deliver(self, row):
        return (self.delivery or (lambda found: self.native["delivered"](found, None)))(row)

    # -- cached reads ---------------------------------------------------------------------------------------------
    def once(self, key, fetch):
        if key not in self.memo:
            try:
                self.memo[key] = ("ok", fetch())
            except Exception as error:  # a failed read is remembered, so that the pass asks GitHub once
                self.memo[key] = ("error", error)
        state, value = self.memo[key]
        if state == "error":
            raise value
        return value

    def mode(self):
        if self.mode_value is None:
            from .iteration_limits import feature_mode
            self.mode_value = feature_mode(self.binding)
        return self.mode_value

    def node(self, number):
        """{number, type, parent, edges}: the issue and its recorded blockers."""
        def fetch():
            from .blockers import blocker_node
            record, report = blocker_node(self.binding, number, read=self.read)
            return dict(number=number, type=(record.get("type") or {}).get("name"),
                        parent=number_of(record.get("parent_issue_url")), edges=report["relationships"])
        return self.once(("node", number), fetch)

    def children(self, number):
        """Each sub-issue that is neither a Question nor closed as not planned: {number, state, type, labels, url}."""
        def fetch():
            path = "repos/%s/issues/%d/sub_issues?per_page=100" % (self.binding["slug"], number)
            pages = self.read(["api", "--paginate", "--slurp", path])
            if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
                raise Refused("sub-issue listing is incomplete")
            rows = []
            for page in pages:
                for sub in page:
                    if self.native["is_question"](sub, self.labels) or sub.get("state_reason") == "not_planned":
                        continue
                    rows.append(dict(number=sub["number"], state=sub["state"], type=(sub.get("type") or {}).get("name"),
                                     labels=self.native["label_names"](sub), url=sub["url"]))
            return rows
        return self.once(("children", number), fetch)

    def task_delivered(self, row):
        return self.once(("delivered", row["number"]), lambda: bool(self.deliver(row)))

    def requirement(self, row):
        """(delivered, why not): closed, or every Task under it merged; a Requirement with no Tasks only when closed."""
        if row["state"] == "closed":
            return True, ""
        tasks = [child for child in self.children(row["number"]) if child["type"] == "Task"]
        late = [child["number"] for child in tasks if not self.task_delivered(child)]
        if late:
            return False, "Tasks %s not merged" % numbers(late)
        return bool(tasks), "it has no Tasks and is not closed"

    # -- the rules ------------------------------------------------------------------------------------------------
    def parent_of(self, number):
        if number not in self.parents:
            self.parents[number] = self.node(number)["parent"]
        return self.parents[number]

    def peers(self, node, kinds):
        """The open recorded blockers of `node` of these kinds. A blocker of no known type cannot be judged."""
        found = []
        for edge in node["edges"]:
            if edge["rule"] == "question":
                continue
            if not edge["type"]:
                raise Refused("can't verify the type of native dependency #%d" % edge["number"])
            if edge["type"] in kinds and edge["state"] == "open":
                found.append(edge)
        return found

    def requirement_reason(self, task):
        """Why the Task's Requirement is held back by a Requirement that is not delivered, or ''."""
        parent = self.parent_of(task)
        if parent is None:
            return ""
        node = self.node(parent)
        if node["type"] not in KINDS:
            return ""
        for edge in self.peers(node, KINDS):
            row = dict(number=edge["number"], state=edge["state"], url="https://api.github.com/repos/%s/issues/%d"
                       % (edge["repository"], edge["number"]))
            delivered, why = self.requirement(row)
            if not delivered:
                return "%s #%d is blocked by %s #%d: %s" % (node["type"], parent, edge["type"], edge["number"], why)
        return ""

    def holds(self, feature, mode):
        """What keeps a blocking Feature from being finished under `mode`, or ''."""
        late = []
        children = [child for child in self.children(feature) if child["type"] in KINDS]
        for child in children:
            if mode == "planned" and self.debt in child["labels"]:
                continue
            if not self.requirement(child)[0]:
                late.append(child["number"])
        if late:
            return "Requirements %s not delivered" % numbers(late)
        if mode == "all" and not children:
            return "it is open with no Requirements"
        return ""

    def feature_blocked(self, feature, mode, seen=()):
        node = self.node(feature)
        for edge in self.peers(node, ("Feature",)):
            held = self.holds(edge["number"], mode)
            if held:
                return "Feature #%d is blocked by Feature #%d: %s (featureBlockers=%s)" % (feature, edge["number"], held, mode)
            if edge["number"] not in seen and edge["number"] != feature:
                deeper = self.feature_blocked(edge["number"], mode, (*seen, feature))
                if deeper:
                    return "Feature #%d is blocked by Feature #%d, which waits: %s" % (feature, edge["number"], deeper)
        return ""

    def feature_reason(self, task, mode=None):
        mode = mode or self.mode()
        if mode == "order":
            return ""
        parent = self.parent_of(task)
        if parent is None:
            return ""
        node = self.node(parent)
        feature = parent if node["type"] == "Feature" else None
        if node["type"] in KINDS:
            above = self.parent_of(parent)
            feature = above if above is not None and self.node(above)["type"] == "Feature" else None
        if feature is None:
            return ""
        return self.feature_blocked(feature, mode)

    def reason(self, task):
        """Why the Task may not start under its ancestors' blockers: '' when it may. A read that failed is
        UNVERIFIED, said once for the pass."""
        try:
            return self.requirement_reason(task) or self.feature_reason(task)
        except Exception as error:
            if not self.logged:
                self.logged = True
                from .seat_yield import fault
                detail = ": " + str(error) if isinstance(error, Refused) and str(error) else ""
                self.out("Ancestor blockers could not be read for #%d: %s%s" % (task, fault(error), detail))
            return UNVERIFIED


PASSES = {}


def begin_pass(binding, parents=None, **options):
    """Start the cache of one selection pass for the project; `parents` is {Task: its parent} as selection read it."""
    PASSES[binding["slug"]] = found = Pass(binding, parents=parents, **options)
    return found


def current(binding):
    """The project's pass, or a new one when selection did not begin one or began it more than TTL seconds ago."""
    found = PASSES.get(binding["slug"])
    if found is None or found.clock() - found.born > TTL:
        found = begin_pass(binding)
    return found


def task_reason(root, issue):
    """The ancestor reason for the Task of the checkout `root` ('' when none holds it)."""
    from .config import project_binding
    return current(project_binding(root)).reason(issue)


def report(binding, *, read=None, iterations=None, make=None, limit=10, out=None):
    """Read-only: for every iteration that still has open Tasks (the earliest first, completed ones included: selection
    works the earliest open iteration first), or only the named `iterations`, which of the Tasks not yet started the
    Requirement rule holds and each Feature mode would hold, and how many would stay startable. A Task already started
    (a status past Todo and Planned, or a pull request) is counted apart: the rule never stops it. A Task whose
    ancestors could not be read counts as held. 'order' holds no Task by Feature blockers by definition."""
    from .tracker import SELECTION, STARTABLE, project_items, query
    read = read or query
    field = binding["project"]["tracker"].get("iterationField", "Iteration")
    _, _, rows, metadata = project_items(binding, SELECTION, read, ["-f", "iteration=" + field])
    if metadata is None or "configuration" not in metadata:
        raise Refused("the Project has no iteration field")
    choices = sorted([*metadata["configuration"]["iterations"], *metadata["configuration"]["completedIterations"]],
                     key=lambda item: item["startDate"])
    titles = {item["id"]: item["title"] for item in choices}
    wanted = None if iterations is None else list(iterations)
    if wanted is not None and set(wanted) - set(titles.values()):
        raise Refused("no such iteration: " + ", ".join(sorted(set(wanted) - set(titles.values()))))
    slug = binding["slug"].casefold()
    tasks, parents = {}, {}
    for row in rows:
        issue = row["content"]
        placed = (row["iteration"] or {}).get("iterationId")
        if issue.get("state") == "OPEN" and (issue.get("issueType") or {}).get("name") == "Task" and placed in titles:
            status = (row.get("status") or {}).get("name")
            pulls = (issue.get("closedByPullRequestsReferences") or {}).get("totalCount", 0)
            tasks.setdefault(placed, []).append((issue["number"], status not in STARTABLE or bool(pulls)))
            parent = issue.get("parent")
            if parent and parent["repository"]["nameWithOwner"].casefold() == slug:
                parents[issue["number"]] = parent["number"]
    found = (make or Pass)(binding, read=read, parents=parents)
    kinds = ["requirement", *[mode for mode in MODES if mode != "order"], "unverifiable"]
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    result = []
    for item in choices:
        if item["id"] not in tasks or (wanted is not None and item["title"] not in wanted):
            continue
        begun = sorted(number for number, started in tasks[item["id"]] if started)
        fresh = sorted(number for number, started in tasks[item["id"]] if not started)
        held = {kind: [] for kind in kinds}
        for number in fresh:
            try:
                checks = [("requirement", found.requirement_reason(number))]
                checks += [(mode, found.feature_reason(number, mode)) for mode in MODES if mode != "order"]
            except Exception as error:
                from .seat_yield import fault
                checks = [("unverifiable", fault(error) + (": " + str(error) if isinstance(error, Refused) and str(error) else ""))]
            for kind, why in checks:
                if why:
                    held[kind].append(dict(issue=number, reason=why))
        base = {entry["issue"] for kind in ("requirement", "unverifiable") for entry in held[kind]}
        startable = {mode: len(fresh) - len(base | {entry["issue"] for entry in held.get(mode, [])}) for mode in MODES}
        result.append(dict(iteration=item["title"], openTasks=len(begun) + len(fresh), started=len(begun), notStarted=len(fresh),
                           startable=startable,
                           **{kind: dict(count=len(entries), examples=entries[:limit]) for kind, entries in held.items()}))
        say("%s: %d open Tasks, %d started (never stopped), %d not started" % (item["title"], len(begun) + len(fresh), len(begun), len(fresh)))
        say("  startable now: " + "; ".join("%s %d of %d" % (mode, startable[mode], len(fresh)) for mode in MODES))
        for kind in kinds:
            say("  held by %s: %d" % (kind if kind in ("requirement", "unverifiable") else "featureBlockers=" + kind, len(held[kind])))
            for entry in held[kind][:limit]:
                say("    #%d: %s" % (entry["issue"], entry["reason"][:300]))
    return dict(iterations=result)
