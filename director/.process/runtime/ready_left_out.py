"""The step the process takes for a Ready Task its last train build left out.

A train build records, for each Task on the Ready board column it did not take, the reason. Four reasons are the Task's
own to clear, and a finished Task (stage complete, no lead) has no team that would: its head moved after the delivery
review that gave it Ready (the board still says Ready, and the hourly review lists only Complete), its security review
is owed on this head or base, or its description block is out of compliance. The completion check is what clears each
of them: it returns the board status to Complete for a head no review approved, writes the block from the recorded
verdicts, and sends the security review the head owes (task_publication gives the Task a stage for it).

So the pass that reads the build record takes the step: the Task's completion is measured again. Each Task, head and
reason gets TRIES measurements at least SPACING seconds apart. A Task that is still left out of a later build after
that gets one process-fault line naming it, the reason and what the build recorded, and nothing more is tried: the
fault line is what a person or the Governor reads, never a loop."""
import sys
import time

REASONS = ("head-moved", "missing-ready-head", "security-review-owed", "metadata-out-of-compliance")
RETURNED = ("head-moved", "missing-ready-head")   # the reasons for which the completion check returns it to Complete for its review
TRIES = 2
SPACING = 300

STEPS = {"head-moved": "its head moved after Ready: the process returns it to Complete for its delivery review",
         "missing-ready-head": "no review named the head Ready was given on: the process returns it to Complete for its delivery review",
         "security-review-owed": "the process measures its completion again and sends the security review it owes",
         "metadata-out-of-compliance": "the process measures its completion again and writes its block from the recorded verdicts"}


def step(reason):
    """What the process does about a Ready Task left out of a build for this reason, or None for a reason it has no step for."""
    return STEPS.get(reason)


def latest_build(state):
    """(slot, job) of the newest train build that recorded what it left out, or (None, None)."""
    builds = [(slot, job) for slot, job in (state.get("jobs") or {}).items()
              if job.get("job") == "train-build" and isinstance(job.get("excluded"), list)]
    return max(builds, key=lambda pair: pair[0]) if builds else (None, None)


def build_row(state, key, task, reasons):
    """(slot, row) of the newest train build's record that it left this finished Task's pull request out at its published
    head for one of `reasons`, else (None, None) (or the slot and None when the build did not)."""
    slot, job = latest_build(state)
    published = task.get("publication") or {}
    if (not job or task.get("stage") != "complete" or task.get("active") or key in (state.get("landedTasks") or {})
            or not published.get("head")):
        return None, None
    found = next((row for row in job["excluded"] if isinstance(row, dict) and str(row.get("issue")) == key
                  and row.get("reason") in reasons and row.get("head") == published["head"]
                  and row.get("pr") == published.get("pr")), None)
    return slot, found


class LeftOut:
    """Which finished Tasks the last build left out for a reason their completion check clears, one try at a time."""

    def __init__(self, *, clock=time.time, out=None):
        self.clock = clock
        self.out = out or (lambda line: print(line, file=sys.stderr, flush=True))
        self.tries = {}
        self.said = set()

    def row(self, state, key, task):
        """The build's record of this finished Task's pull request, or None when the build did not leave it out for
        one of REASONS or the record is of another head."""
        return build_row(state, key, task, REASONS)

    def pick(self, state, key, task):
        """The reason this finished Task's completion is measured again for now, or None. A try is counted when it is
        taken."""
        slot, found = self.row(state, key, task)
        if not found:
            return None
        mark = (key, found["head"], found["reason"])
        count, at, tried = self.tries.get(mark, (0, 0, None))
        now = self.clock()
        if count >= TRIES:
            if slot != tried and mark not in self.said:
                self.said.add(mark)
                self.out(f"Process fault: Task #{key}: PR #{found['pr']} at {found['head'][:12]} is still left out of the "
                         f"train build after {TRIES} completion checks ({found['reason']}"
                         f"{': ' + str(found['detail'])[:300] if found.get('detail') else ''}); nothing more is tried for this head")
            return None
        if now - at < SPACING:
            return None
        self.tries[mark] = (count + 1, now, slot)
        self.out(f"Task #{key}: PR #{found['pr']} was left out of the train build ({found['reason']}); {step(found['reason'])} "
                 f"(try {count + 1} of {TRIES})")
        return found["reason"]
