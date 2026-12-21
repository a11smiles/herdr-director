"""A Task the train merged has its issue closed by the merge, and the board's own "Item closed" workflow then sets Done
(the process itself never writes Done). A merged Task whose issue stays open is closed here with a comment naming the
merge, which lets that workflow run; when the workflow itself is off, the one thing left is a single fault line."""
import subprocess
import sys
import time

from .dispatch import Refused

EVERY = 300           # one batched read serves a pass; no oftener than this
BOUND = 1800          # a merged Task's issue may stay open this long after it is first seen merged
WORKFLOWS_EVERY = 3600
BATCH = 40
LAST, SEEN, SAID = {}, {}, {}
WORKFLOW = "Item closed"
COMMENT = ("Merged: this Task's change landed on the default branch with merge commit %s (pull request #%s). Its issue is "
           "closed by the process so the board's \"%s\" workflow records it as finished.")


def merged(state):
    """{issue: (pull request, merge commit)} for each Task the process landed through a train merge."""
    rows = {}
    for key, row in state.get("landedTasks", {}).items():
        record = row.get("record") or {}
        if record.get("merge") and str(key).isdigit():
            rows[int(key)] = (record.get("pr"), record["merge"])
    return rows


def read_open(state, issues):
    """The issues among `issues` that are still open, one read for each batch."""
    from .tracker import query
    owner, _, name = str(state["project"]).partition("/")
    found_open = []
    for at in range(0, len(issues), BATCH):
        chunk = issues[at:at + BATCH]
        fields = " ".join(f"i{n}: issue(number:{n}){{ state }}" for n in chunk)
        found = query(["api", "graphql", "-f", f"query=query($o:String!,$r:String!){{ repository(owner:$o,name:$r){{ {fields} }} }}",
                       "-f", f"o={owner}", "-f", f"r={name}"])["data"]["repository"]
        found_open += [n for n in chunk if (found.get(f"i{n}") or {}).get("state") == "OPEN"]
    return found_open


def read_workflows(binding):
    """{workflow name: enabled} of the project board."""
    from .tracker import query
    tracker = binding["project"]["tracker"]
    kind = "organization" if str(tracker.get("ownerType", "User")).casefold().startswith("org") else "user"
    reply = query(["api", "graphql", "-f", f"query=query($o:String!,$n:Int!){{ {kind}(login:$o){{ projectV2(number:$n){{ "
                   "workflows(first:50){ nodes{ name enabled } } } } }",
                   "-f", "o=" + tracker["owner"], "-F", "n=" + str(tracker["number"])])
    nodes = reply["data"][kind]["projectV2"]["workflows"]["nodes"]
    return {row["name"]: bool(row["enabled"]) for row in nodes}


def close_issue(binding, issue, pr, merge):
    from .planning_filing import edit_issue
    from .pull_review import review_checkout
    with review_checkout(binding) as source:
        edit_issue(source, "comment", issue, text=COMMENT % (merge[:12], pr, WORKFLOW))
        edit_issue(source, "close", issue)


def sweep(channel, *, clock=time.time, out=None, read=read_open, workflows=read_workflows, close=close_issue, binding=None):
    """Close the issue of each merged Task that is still open past BOUND, and say once when the board's "Item closed"
    workflow is not enabled. An idle pass (nothing merged and open, workflow on) writes and prints nothing."""
    if not channel.enabled():
        return []
    now = int(clock())
    _, state = channel.store.read()
    key = state.get("project")
    rows = merged(state)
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
        opened = read(state, sorted(rows))
    except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return []
    for issue in list(SEEN):
        if issue not in opened:
            SEEN.pop(issue)
    closed = []
    for issue in opened:
        first = SEEN.setdefault(issue, now)
        if now - first < BOUND or binding is None:
            continue
        pr, merge = rows[issue]
        try:
            close(binding, issue, pr, merge)
        except (Refused, OSError, subprocess.SubprocessError) as error:
            say(f"Merged Task #{issue} is still open {int((now - first) // 60)} min after its merge and could not be closed: {str(error)[:200]}")
            continue
        SEEN.pop(issue, None)
        closed.append(issue)
        say(f"Merged Task #{issue}: its issue stayed open {int((now - first) // 60)} min after the train merged it; "
            "closed by the process so the board records it as finished")
    if binding is not None and now - SAID.get(("workflows", key), -WORKFLOWS_EVERY) >= WORKFLOWS_EVERY:
        SAID[("workflows", key)] = now
        try:
            enabled = workflows(binding).get(WORKFLOW)
        except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            enabled = None
        if enabled is not True and SAID.get(("fault", key)) != enabled:
            SAID[("fault", key)] = enabled
            say(f"Board workflow \"{WORKFLOW}\" is {'not enabled' if enabled is False else 'not found'} on the project: "
                "merged Tasks reach Merged, and nothing sets Done until it is enabled (the process never writes Done)")
        elif enabled is True:
            SAID.pop(("fault", key), None)
    return closed


def _binding(channel):
    from .config import project_binding
    return project_binding(channel.cfg["worktree"])
