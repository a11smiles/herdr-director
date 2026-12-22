"""A Task the train merged has its issue closed by the merge. A merged Task whose issue stays open is closed here with a
comment naming the merge, and its status is written Merged (never Done: the project's "Item closed" workflow is off, and
only the product owner sets Done)."""
import subprocess
import sys
import time

from .dispatch import Refused

EVERY = 300           # one batched read serves a pass; no oftener than this
BOUND = 1800          # a merged Task's issue may stay open this long after it is first seen merged
BATCH = 40
MAX_READS = 12  # GitHub calls one read_states may make, bisection included
LAST, SEEN, SAID, MEMORY = {}, {}, {}, {}
COMMENT = ("Merged: this Task's change landed on the default branch with merge commit %s (pull request #%s). Its issue is "
           "closed by the process and its status is set to Merged.")


def candidates(state):
    """{issue: pull request} for each Task the process finished and published and the owner has not closed: its change is
    on a train or already merged. (The train does not record a landed receipt; a merged Task simply stays `complete`.)"""
    landed = state.get("landedTasks", {})
    rows = {}
    for key, task in state.get("tasks", {}).items():
        pr = (task.get("publication") or {}).get("pr") if isinstance(task.get("publication"), dict) else None
        if str(key).isdigit() and task.get("stage") == "complete" and type(pr) is int and key not in landed:
            rows[int(key)] = pr
    return rows


def read_open(state, rows):
    """{issue: (pull request, merge commit)} for the issues that are still open although their pull request is merged,
    one read for each batch."""
    from .tracker import query
    owner, _, name = str(state["project"]).partition("/")
    found_open = {}
    issues = sorted(rows)
    for at in range(0, len(issues), BATCH):
        chunk = issues[at:at + BATCH]
        fields = " ".join(f"i{n}: issue(number:{n}){{ state }} p{n}: pullRequest(number:{rows[n]}){{ merged mergeCommit{{ oid }} }}"
                          for n in chunk)
        found = query(["api", "graphql", "-f", f"query=query($o:String!,$r:String!){{ repository(owner:$o,name:$r){{ {fields} }} }}",
                       "-f", f"o={owner}", "-f", f"r={name}"])["data"]["repository"]
        for n in chunk:
            pr, issue = found.get(f"p{n}") or {}, found.get(f"i{n}") or {}
            if issue.get("state") == "OPEN" and pr.get("merged") and (pr.get("mergeCommit") or {}).get("oid"):
                found_open[n] = (rows[n], pr["mergeCommit"]["oid"])
    return found_open


def read_states(state, rows):
    """{issue: "merged" | "closed" | "open"} as GitHub says, for each issue it could be read for. `rows` is {issue: pull request or
    None}; one aliased query for each batch (as read_open). "merged": the pull request is merged; "closed": the issue is closed and its
    pull request is not merged; "open": neither. A batch GitHub answers with an error (one pull request that cannot be read fails the
    whole answer) is read again in halves until the one item it cannot read is alone; that item is left out and the others stand. Only an error GitHub answered (Answered, or a malformed answer) is bisected; a
    transport failure or timeout stops the read for this sweep, and one read makes at most MAX_READS calls."""
    from .tracker import Answered, query
    owner, _, name = str(state["project"]).partition("/")
    states, calls, stopped = {}, [0], []

    def read(chunk):
        if stopped:
            return
        if calls[0] >= MAX_READS:
            stopped.append(1)
            print(f"merged_close: read_states stopped after {MAX_READS} GitHub calls; the rest is read next sweep", file=sys.stderr)
            return
        calls[0] += 1
        fields = " ".join(f"i{n}: issue(number:{n}){{ state }}" + (f" p{n}: pullRequest(number:{rows[n]}){{ merged }}" if rows[n] else "")
                          for n in chunk)
        try:
            found = query(["api", "graphql", "-f", f"query=query($o:String!,$r:String!){{ repository(owner:$o,name:$r){{ {fields} }} }}",
                           "-f", f"o={owner}", "-f", f"r={name}"])["data"]["repository"]
            if not isinstance(found, dict):
                raise TypeError("no repository in the answer")
        except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
            if not isinstance(error, (Answered, KeyError, TypeError)):
                if not stopped:
                    stopped.append(1)
                    print("merged_close: GitHub could not be read; read_states stops for this sweep and tries again next", file=sys.stderr)
                return
            if len(chunk) == 1:
                return
            read(chunk[:len(chunk) // 2])
            read(chunk[len(chunk) // 2:])
            return
        for n in chunk:
            if (found.get(f"p{n}") or {}).get("merged") is True:
                states[n] = "merged"
            elif isinstance(found.get(f"i{n}"), dict):
                states[n] = "closed" if found[f"i{n}"].get("state") == "CLOSED" else "open"

    issues = sorted(rows)
    for at in range(0, len(issues), BATCH):
        read(issues[at:at + BATCH])
    if issues and not states:
        raise Refused("GitHub could not be read for any Task")
    return states


def read_delivered(state, rows):
    """{issue} that GitHub says are delivered: the pull request is merged or the issue is closed. GitHub is the record: the journal may
    never have seen a merge, and a person may have closed the issue."""
    return {n for n, kind in read_states(state, rows).items() if kind != "open"}


def close_issue(binding, issue, pr, merge):
    from .planning_filing import edit_issue
    from .pull_review import review_checkout
    with review_checkout(binding) as source:
        edit_issue(source, "comment", issue, text=COMMENT % (merge[:12], pr))
        edit_issue(source, "close", issue)


def settle_status(binding, state, issue, pr, say):
    from .merged_status import settle_closed
    settle_closed(binding, state, issue, pr, MEMORY, say)


def release_links(binding, issue, say):
    """The issues this merged Task blocked stop being blocked by it; a failure is said and left to the repair sweep."""
    from .blocker_links import release_task
    try:
        release_task(binding, issue)
    except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        say(f"Merged Task #{issue}: the issues it blocked could not be released yet: {str(error)[:200]}")


def sweep(channel, *, clock=time.time, out=None, read=read_open, close=close_issue, settle=None, binding=None, release=None):
    """Close the issue of each merged Task that is still open past BOUND and write its status Merged. An idle pass
    (nothing merged and open) writes and prints nothing."""
    if not channel.enabled():
        return []
    now = int(clock())
    _, state = channel.store.read()
    key = state.get("project")
    rows = candidates(state)
    if not rows or now - LAST.get(key, 0) < EVERY:
        return []
    LAST[key] = now
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    if binding is None:
        try:
            binding = _binding(channel)
        except (Refused, OSError, KeyError, ValueError, subprocess.SubprocessError):
            binding = None
    try:
        opened = read(state, rows)
    except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return []
    for issue in list(SEEN):
        if issue not in opened:
            SEEN.pop(issue)
    closed = []
    for issue in sorted(opened):
        first = SEEN.setdefault(issue, now)
        if now - first < BOUND or binding is None:
            continue
        pr, merge = opened[issue]
        try:
            close(binding, issue, pr, merge)
        except (Refused, OSError, subprocess.SubprocessError) as error:
            say(f"Merged Task #{issue} is still open {int((now - first) // 60)} min after its merge and could not be closed: {str(error)[:200]}")
            continue
        SEEN.pop(issue, None)
        closed.append(issue)
        try:
            (settle or settle_status)(binding, state, issue, pr, say)
        except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
            say(f"Status of merged Task #{issue} could not be set to Merged: {str(error)[:200]}")
        (release or release_links)(binding, issue, say)
        say(f"Merged Task #{issue}: its issue stayed open {int((now - first) // 60)} min after the train merged it; "
            "closed by the process")
    return closed


def _binding(channel):
    from .config import project_binding
    return project_binding(channel.cfg["worktree"])
