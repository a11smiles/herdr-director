"""Pure project selection and rollup predicates. The caller supplies a complete tracker snapshot."""

from dataclasses import dataclass

from .dispatch import Refused


@dataclass(frozen=True)
class Task:
    number: int
    requirement: int
    iteration: str
    status: str
    blockers: tuple
    priority: int


def choose(
    tasks, *, iteration, active_requirements, claimed, available, all_pages_read
):
    if not all_pages_read:
        raise Refused("board coverage incomplete")
    if not available:
        return None
    scoped = [task for task in tasks if task.iteration == iteration]
    queue = "Not Ready" if any(task.status == "Not Ready" for task in scoped) else "Planned"
    eligible = [
        task
        for task in scoped
        if task.status == queue
        and task.number not in claimed
        and not task.blockers
    ]
    return min(
        eligible,
        default=None,
        key=lambda t: (
            t.requirement not in active_requirements,
            t.priority,
            t.number,
        ),
    )


def requirement_fits(children, iteration):
    return 0 < len(children) <= 10 and all(
        task.iteration == iteration for task in children
    )


def merged_parent(children, current):
    if (
        current == "Done"
        or not children
        or any(c not in {"Merged", "Done"} for c in children)
    ):
        return current
    return "Merged"


def reconcile_verified_merge(tracker, issue, *, verified):
    """Tracker reads must paginate fully or raise. Writes must preserve concurrent owner-set Done."""
    if verified is not True:
        raise Refused("train has not verified the task merge")
    child_kind = None
    child_issue = None
    for kind in ("Task", "Requirement", "Feature"):
        observed_kind, status = tracker.read(issue)
        if observed_kind != kind or not status:
            raise Refused("incomplete or inconsistent tracker hierarchy")
        if child_kind:
            children = tracker.read_children(issue)
            if child_issue not in children:
                raise Refused("parent and child links disagree")
            for sibling in children:
                actual_kind, actual_status = tracker.read(sibling)
                if not actual_kind or (sibling == child_issue and actual_kind != child_kind):
                    raise Refused("incomplete child type")
                if actual_kind != child_kind:
                    continue
                if not actual_status:
                    raise Refused("incomplete child status")
                if actual_status not in {"Merged", "Done"}:
                    return
        elif status not in {"Ready", "Merged", "Done"}:
            return
        if status not in {"Merged", "Done"}:
            tracker.set_merged(issue, expected=status)
        if tracker.read(issue)[1] not in {"Merged", "Done"}:
            raise Refused("merged status write has not been verified")
        for dependent in tracker.dependents(issue):
            tracker.remove_block(issue, dependent)
        if tracker.dependents(issue):
            raise Refused("outgoing dependency removal has not been verified")
        if kind == "Feature":
            return
        child_issue, child_kind = issue, kind
        issue = tracker.read_parent(child_issue)
        if issue is None:
            return
