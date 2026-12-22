"""A train's name and title state the promotion at which it merges, under the schedule in force.

A draft train is named for the next promotion time when it is built. Two things make that name untrue afterwards: the
schedule changes while the train is open, and a promotion is run by hand ahead of its slot. Both are met by renaming the
train, not by rebuilding it: the branch is renamed through the host (its open pull request stays attached), and the
pull request's title and the `train` field of its two blocks are rewritten to the same name, so everything that reads
the name from the description sees the one the branch has. The build that follows republishes the train under that name."""
from datetime import datetime, timezone
import json
import re
import subprocess
import sys
from datetime import timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .dispatch import Refused
from .tracker import query
from .train_cleanup import RECORD, build_branch, members, open_trains, promotions

METADATA = re.compile(r"<!-- train-metadata:[ \t]*\r?\n(.*?)\r?\n[ \t]*-->", re.DOTALL)


def minute_branch(config, at):
    """The train branch named for an instant, to its minute, in the project's zone."""
    local = at.astimezone(ZoneInfo(config["timeZone"])).replace(second=0, microsecond=0)
    return config["branchPrefix"] + local.strftime("%Y-%m-%d-%H%M")


def renamed_body(body, name):
    """The description with the `train` of its train-record and train-metadata blocks set to `name`; the rest as it was."""
    def restate(found):
        try:
            value = json.loads(found.group(1))
        except ValueError:
            return found.group(0)
        if not isinstance(value, dict) or "train" not in value:
            return found.group(0)
        text = json.dumps(dict(value, train=name), indent=2, ensure_ascii=False).replace(">", "\\u003e")
        whole, start = found.group(0), found.start(0)
        return whole[:found.start(1) - start] + text + whole[found.end(1) - start:]
    return METADATA.sub(restate, RECORD.sub(restate, body or ""))


ADOPT_WINDOW = timedelta(minutes=15)


def rename_train(binding, node, name, *, run=subprocess.run):
    """Make the open train `node` the train `name`: its branch, then its title and description. Each half is written only
    when it is not already so, so a rename that applied one half is completed by running it again. Refused, with the
    host's words, when either step fails; a branch renamed whose description could not be written is completed by the
    next run that finds it (a promotion, or the next build's check). The branch is sent percent-encoded: a slash in a
    path segment of the host's route is otherwise read as another segment."""
    config, slug, old = binding["project"]["train"], binding["slug"], node["headRefName"]
    renaming = old != name
    if renaming:
        reply = run(["gh", "api", "--method", "POST", f"repos/{slug}/branches/{quote(old, safe='')}/rename", "-f",
                     f"new_name={name}"], text=True, capture_output=True, timeout=90)
        if reply.returncode:
            raise Refused(f"train #{node['number']} could not be renamed to {name}: " + reply.stderr.strip()[:300])
    body = renamed_body(node.get("body"), name)
    if body == (node.get("body") or "") and not (renaming and RECORD.search(node.get("body") or "") is None):
        return name
    data = dict(title=f'[train] {name.removeprefix(config["branchPrefix"])}: {len(members(node.get("body")))} PRs', body=body)
    reply = run(["gh", "api", "--method", "PATCH", f"repos/{slug}/pulls/{node['number']}", "--input", "-"],
                input=json.dumps(data), text=True, capture_output=True, timeout=90)
    if reply.returncode:
        raise Refused(f"train #{node['number']} was renamed to {name} but its title could not be written: "
                      + reply.stderr.strip()[:300])
    return name


def adopt(binding, state, now, *, read=query, run=subprocess.run):
    """The slot of a draft train a promotion run ahead of its slot already renamed for its own minute, as (slot, number),
    or None. It is the train of a run that stopped after the rename (a read that did not show it, a title that could not
    be written), of a second request in that minute, or one named for a time the schedule dropped: a draft named for a
    minute on no schedule, not later than now and within ADOPT_WINDOW of it, that no promotion on record has taken. It
    is named for the minute it is promoted (a half-written description is completed under that name)."""
    config, prefix = (binding.get("project") or {}).get("train") or {}, binding["slug"] + "/train-promotion/"
    if "branchPrefix" not in config or "timeZone" not in config or "promotions" not in config:
        return None
    at = now.astimezone(timezone.utc).replace(second=0, microsecond=0)
    held = promotions(binding, state)
    rows = open_trains(binding, read=read)
    for node in sorted(rows, key=lambda row: row["number"]):
        instant = node["instant"]
        if (not node["isDraft"] or instant.strftime("%H:%M") in config["promotions"] or instant in held
                or not at - ADOPT_WINDOW <= instant.astimezone(timezone.utc) <= at):
            continue
        slot = prefix + at.isoformat()
        if instant.astimezone(timezone.utc) != at:
            # A name that is neither a schedule time nor this minute (a time the schedule dropped, or a run that stopped
            # before): the train that merges now says the minute it merges.
            name = minute_branch(config, at)
            if at in held:
                raise Refused(f"the {at.strftime('%H:%M')} UTC promotion is already {held[at].get('state')}")
            if any(row["headRefName"] == name for row in rows):
                raise Refused(f"a train named {name} is already open")
            rename_train(binding, node, name, run=run)
        else:
            rename_train(binding, node, node["headRefName"], run=run)
        return slot, node["number"]
    return None


def open_names(binding, *, read=query):
    """The open trains in words, for a refusal that says what is open: "none", or each branch with its state."""
    try:
        rows = open_trains(binding, read=read)
    except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return f"the open trains could not be read ({str(error)[:120]})"
    return ", ".join(f"{row['headRefName']} (#{row['number']}{'' if row['isDraft'] else ', not a draft'})"
                     for row in rows) or "none"


def bring_forward(binding, state, coming, now, *, read=query, run=subprocess.run, say=None):
    """The slot a promotion started at `now` takes. The slot is the coming one when `now` has reached it. Run ahead of it,
    the open train of the coming slot is renamed for this minute and the minute's own slot is returned, so the train
    that merges now says the time it merges. The coming slot is then served by the train the next build makes of
    whatever is Ready, or ends empty; nothing it carried is left Ready, so nothing can merge twice."""
    say = say or (lambda line: print(line, file=sys.stderr, flush=True))
    config, prefix = (binding.get("project") or {}).get("train") or {}, binding["slug"] + "/train-promotion/"
    if "branchPrefix" not in config or "timeZone" not in config:
        return coming
    due = datetime.fromisoformat(coming[len(prefix):])
    at = now.astimezone(timezone.utc).replace(second=0, microsecond=0)
    if due <= at:
        return coming
    slot = prefix + at.isoformat()
    if slot in (state.get("jobs") or {}):
        raise Refused(f"the {at.strftime('%H:%M')} UTC promotion is already {state['jobs'][slot].get('state')}")
    old, name = minute_branch(config, due), minute_branch(config, at)
    rows = open_trains(binding, read=read)
    node = next((row for row in rows if row["headRefName"] == old), None)
    if node is None or not node["isDraft"]:
        raise Refused("no draft train is open for the coming promotion")
    if any(row["headRefName"] == name for row in rows):
        raise Refused(f"a train named {name} is already open")
    rename_train(binding, node, name, run=run)
    say(f"Train #{node['number']} renamed {old} to {name}: promoted now, ahead of its slot, so its name states the time it merges")
    return slot


def correct_names(binding, state, slot, *, read=query, run=subprocess.run, say=None, noted=None):
    """The check of `check_names`, which never fails or changes a build: a project whose train assembly is off (the
    assembler's Exit with code 0) or whose train settings are incomplete has nothing to check and says nothing; any other
    failure says one "Train name check pending" line and returns what was said."""
    config = (binding.get("project") or {}).get("train") or {}
    if not all(key in config for key in ("branchPrefix", "timeZone", "promotions")):
        return []
    try:
        return check_names(binding, state, slot, read=read, run=run, say=say, noted=noted)
    except Exception as error:
        if getattr(error, "code", None) != 0:
            print("Train name check pending", str(error)[:300], file=sys.stderr, flush=True)
        return []


def check_names(binding, state, slot, *, read=query, run=subprocess.run, say=None, noted=None):
    """Report and correct each open train whose name is not the promotion at which it can merge: the build of this slot
    names the next promotion under the schedule in force. A draft named for a later time than the next, or for a time
    that is on no schedule, with no promotion at work on it, is renamed to the next. One "Train fault:" line for each says
    why and what was done. A read or a host that fails says so and leaves the train as it was for the next build. Returns
    the lines said."""
    say = say or (lambda line: print(line, file=sys.stderr, flush=True))
    lines = []
    def tell(line):
        lines.append(line)
        say(line)
    try:
        config, want = binding["project"]["train"], build_branch(binding, slot)
        at, held = datetime.fromisoformat(slot.rsplit("/", 1)[-1]), promotions(binding, state)
        rows = open_trains(binding, read=read)
    except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print("Train name check pending", str(error)[:300], file=sys.stderr, flush=True)
        return lines
    for node in sorted(rows, key=lambda row: row["number"]):
        name, instant = node["headRefName"], node["instant"]
        record = held.get(instant)
        if name == want or (record and record.get("state") != "complete"):
            continue
        scheduled = instant.strftime("%H:%M") in config["promotions"]
        if scheduled and instant <= at:
            continue
        why = (f"the next promotion is {want.removeprefix(config['branchPrefix'])}" if scheduled
               else f"{instant.strftime('%H:%M')} is on no promotion schedule")
        head = f"Train fault: train #{node['number']} is named {name} but {why}"
        if not node["isDraft"]:
            tell(f"{head}; it is out of draft and is left as it is")
            continue
        try:
            if any(row["headRefName"] == want for row in rows):
                raise Refused(f"a train named {want} is already open")
            rename_train(binding, node, want, run=run)
            tell(f"{head}; renamed to {want}")
        except (Refused, OSError, subprocess.SubprocessError) as error:
            closed = close(binding, node, name, want, run)
            if closed and noted:
                noted(node["number"])
            tell(f"{head}; not renamed ({str(error)[:200]}), closed so that the next build carries its members under the right name"
                 if closed else f"{head}; not renamed ({str(error)[:200]}) and not closed: tried again next build")
    return lines


def close(binding, node, name, want, run):
    """True when the train `node` was closed with a comment saying why; its branch and members are untouched."""
    note = (f"This draft train was named {name}, which is not the promotion at which it can merge; it could not be renamed "
            f"to {want}, so it is closed. Its member pull requests are untouched: every one that is still Ready rides "
            "the next train.")
    reply = run(["gh", "pr", "close", str(node["number"]), "--repo", binding["slug"], "--comment", note],
                text=True, capture_output=True, timeout=90)
    return reply.returncode == 0
