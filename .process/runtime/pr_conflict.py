"""A finished Task whose published pull request GitHub reports as conflicting with the default branch goes back to work.

The place audit already reads every open pull request's `mergeable` (places.open_pulls); `note` keeps that reading on the
Task (`prConflict`) while the pull request still holds the head it was read on. The publication pass then acts on it
(task_publication._pr_conflict), once for each (published head, default-branch tip) (`prConflictHandled`):

- the merge of the default branch into the head is clean here: the process pushes that merge commit to the pull
  request's branch itself (a fast-forward) and the Task is measured again on the new head, with no developer turn;
- it conflicts in files: the Task returns to development with the merge prepared and the files named
  (base_merge.route), and waits for a seat like any correction.

The ordinary base refresh (base_refresh.due) never reaches such a Task: it runs only for a Task owed a development
turn, and a finished Task in stage `complete` is owed none."""
import time

from .base_merge import default_head, prepare,trailer_for
from .base_refresh import measure, repository
from .dispatch import Refused
from .journal import Conflict
from .train_source import git


def source_of(cfg, state, issue):
    from .worker_receipts import source_for
    return source_for(cfg, state, issue)


def lane_of(cfg, task):
    from .scope_intake import delivery_lane
    return delivery_lane(cfg, task)


def push(binding, repo, ref, merge):
    """Fast-forward the pull request's branch to the merge commit; never over another writer's commits."""
    url = git(binding["root"], "remote", "get-url", "origin")
    git(repo, "push", url, merge+":refs/heads/"+ref)


def note(store, rows, *, now=None):
    """Record on each Task whose published pull request is among `rows` (the audit's open pull requests) what GitHub
    reports of its merge with the default branch. Writes only when that changed. True when it wrote."""
    import time
    seen = {entry["number"]: entry for entry in rows}
    for _ in range(8):
        tip, state = store.read()
        changed = False
        for key, task in (state or {}).get("tasks", {}).items():
            published = task.get("publication") if isinstance(task.get("publication"), dict) else {}
            entry = seen.get(published.get("pr"))
            if not entry or entry.get("headRefOid") != published.get("head"):
                continue
            mark = task.get("prConflict")
            if entry.get("mergeable") == "CONFLICTING":
                if not mark or (mark["pr"], mark["head"]) != (published["pr"], published["head"]):
                    task["prConflict"] = dict(pr=published["pr"], head=published["head"], ref=entry.get("headRefName"),
                                              at=int(time.time() if now is None else now))
                    changed = True
            elif entry.get("mergeable") == "MERGEABLE" and mark:
                task.pop("prConflict")
                changed = True
        if not changed:
            return False
        try:
            store.append(tip, state)
            return True
        except Conflict:
            continue
    return False


def due(state, key, task):
    """The conflict reading of a finished Task that nobody is working on and that has not been dealt with, or None."""
    mark = task.get("prConflict")
    published = task.get("publication") if isinstance(task.get("publication"), dict) else {}
    delivered = (state.get("actions") or {}).get(task.get("artifact")) or {}
    if (not mark or task.get("stage") != "complete" or task.get("active") or task.get("correction")
            or task.get("gateCorrection") or key in state.get("landedTasks", {}) or published.get("merged")
            or (mark.get("pr"), mark.get("head")) != (published.get("pr"), published.get("head"))
            or delivered.get("head") != published.get("head")):
        return None
    return mark


def changes(cfg, binding, state, issue, storage, base, *, make=None, prepared=None, pusher=None):
    """The journal changes that put Task `issue` back into work for its conflicting pull request, or None when it
    is not due or this (head, default-branch tip) was dealt with. Nothing is written here."""
    key = str(issue)
    task = state["tasks"][key]
    mark = due(state, key, task)
    head = (task.get("publication") or {}).get("head")
    if not mark or (task.get("prConflictHandled") or {}) == dict(head=head, base=base):
        return None
    handled = dict(prConflict=None, prConflictHandled=dict(head=head, base=base))
    made = (make or measure)(cfg, source_of(cfg, state, issue), head, base, binding["branch"],
                             trailer_for(issue, lane_of(cfg, task)))
    if not made:
        return handled
    if made.get("merge"):
        (pusher or push)(binding, repository(cfg, made), mark["ref"], made["merge"])
        return dict(handled, publication=dict(task["publication"], head=made["merge"]), stage="verify-task-completion",
                    completionCheck=None, publicationError=None)
    from .base_merge import route
    sent = route(cfg, binding, state, issue, storage, head_of=lambda _: base, make=prepared or prepare,
                 source_of=lambda *args: source_of(cfg, state, issue), lane_of=lane_of)
    if not sent:
        return handled
    # Like head_retarget: the Task waits in the slot queue for a seat, and the seat's lead takes its development turn.
    return dict(handled, slotWait=int(time.time()), slotResumed=None, **sent)
