"""An issue that was blocked by an issue that has merged or closed is no longer blocked: the backlog on GitHub is the record, so
the link is removed. A Task's merge removes its links on the paths that record it (the train, the closing of a merged Task's
issue, a manual merge); this sweep repairs every other way a blocker ended (an owner's closing, a link added after the merge,
a removal that failed): once per EVERY seconds it reads the open issues in pages and removes each link whose blocker is closed
(completed, not planned or any other reason) or whose pull request merged. A link to an open issue is never removed."""
import subprocess
import sys
import time
from types import SimpleNamespace

from .backlog import release_dependents
from .dispatch import Refused

EVERY = 300           # one read serves a sweep; no oftener than this
PAGES = 40
LAST, SAID = {}, set()
QUERY = ("query($o:String!,$r:String!,$cursor:String){repository(owner:$o,name:$r){issues(states:OPEN,first:100,after:$cursor){"
         "pageInfo{hasNextPage endCursor}nodes{id number blockedBy(first:50){nodes{id number state stateReason}}}}}}")
NODE = "query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){issue(number:$n){id}}}"
WHY = {"COMPLETED": "merged/closed as completed", "NOT_PLANNED": "closed as not planned"}
ERRORS = (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError)


def kit_tracker(read):
    """The train's tracker (its reads and its removal), speaking through the kit's GitHub read."""
    from .train_tracker import TrainTracker
    run = SimpleNamespace(call=lambda *args: read(list(args)), config=SimpleNamespace(ready="Ready", merged="Merged", done="Done"))
    return TrainTracker(run, None, dict(name="Status"))


def release_task(binding, issue, *, read=None):
    """Remove the blocked-by link from every issue that the merged Task `issue` blocks."""
    if read is None:
        from .tracker import query as read
    owner, _, name = binding["slug"].partition("/")
    found = read(["api", "graphql", "-f", "query=" + NODE, "-f", "o=" + owner, "-f", "r=" + name, "-F", "n=" + str(issue)])
    node = ((found["data"]["repository"] or {}).get("issue") or {}).get("id")
    if not node:
        raise Refused(f"issue #{issue} was not found")
    release_dependents(kit_tracker(read), node)


def read_ended(slug, read):
    """[(blocked number, blocked id, blocker number, blocker id, why)] for each open issue's link to a closed blocker."""
    owner, _, name = slug.partition("/")
    found, cursor = [], None
    for _ in range(PAGES):
        argv = ["api", "graphql", "-f", "query=" + QUERY, "-f", "o=" + owner, "-f", "r=" + name]
        answer = read(argv + (["-f", "cursor=" + cursor] if cursor else []))
        page = (((answer or {}).get("data") or {}).get("repository") or {}).get("issues")
        if not isinstance(page, dict):
            raise Refused("the tracker returned no issue page")
        for node in page.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            for blocker in (node.get("blockedBy") or {}).get("nodes") or []:
                if isinstance(blocker, dict) and blocker.get("state") == "CLOSED":
                    found.append((node["number"], node["id"], blocker["number"], blocker["id"], blocker.get("stateReason")))
        if not page["pageInfo"]["hasNextPage"]:
            return found
        cursor = page["pageInfo"]["endCursor"]
    raise Refused("the open issues are more than the sweep reads")


def sweep(channel, *, clock=time.time, out=None, binding=None, read=None):
    """Remove each blocked-by link to a closed blocker. Idle (nothing stale) it writes and prints nothing; a failed removal
    is left for the next sweep."""
    if not channel.enabled():
        return []
    if read is None:
        from .tracker import query as read
    now = int(clock())
    _, state = channel.store.read()
    slug = (binding or {}).get("slug") or state.get("project")
    if not slug or now - LAST.get(slug, 0) < EVERY:
        return []
    LAST[slug] = now
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    try:
        stale = read_ended(slug, read)
    except ERRORS + (AttributeError,):
        if slug not in SAID:
            SAID.add(slug)
            say(f"The blocked-by sweep could not read the open issues of {slug}; it tries again next time.")
        return []
    SAID.discard(slug)
    tracker, removed = kit_tracker(read), []
    for number, node, blocker, blocker_node, reason in stale:
        try:
            tracker.remove_block(blocker_node, node)
        except ERRORS as error:
            if (number, blocker) not in SAID:
                SAID.add((number, blocker))
                say(f"Issue #{number}: blocked-by #{blocker} could not be released yet: {str(error)[:200]}")
            continue
        SAID.discard((number, blocker))
        removed.append((number, blocker))
        say(f"Issue #{number}: blocked-by #{blocker} removed: #{blocker} is " + WHY.get(reason, "closed"))
    return removed
