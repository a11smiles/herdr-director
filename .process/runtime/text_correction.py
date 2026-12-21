"""A review rejection answered unchanged on its head, because the tracker issue TEXTS are what is wrong, is corrected in
the texts by the business analyst.

A conformance review rejected a head whose code was right because other issues did not yet
hold the criterion line the Task's criterion requires. A development turn could change no issue (it has no tracker), so it
answered the head unchanged; the review refused the same head as already judged; nothing was left that could end it.

When the rejection is answered unchanged on the head and the finding, or the Governor's ruling on it, names issue texts as
what is wrong, the process sends the registered business analyst for exactly the issues named, through the same worker
and issue writer as a Requirement's correction (requirement_correction). Who may change a text follows the written rules:

- an issue no team has taken up is not dispatched: its criteria are clarified before dispatch (definition-of-ready.md rule
  2, roles/business-analyst.md "Before dispatch, never after a verdict"), so the analyst writes it;
- a criterion of an issue that was dispatched is never reworded to fit a verdict: that is the product owner's, asked as the
  product Question the kit already files (description_rewrite.raise_question), and the Task waits on it by the existing rule.
  Once the owner answered it, the analyst writes the answer into that issue's text.

The turn is bounded to TURNS for each rejection. What settles it is the digest of the edited issues' bodies, read back
from the tracker, recorded on the Task (`textDigest`); a review of the same head and plan is then admissible, because the
review receipt carries the digest of the texts it judged (workflow.held_receipt). A correction that is spent, and a
rejection that names no text, is the Governor's: `escalate` opens the one case by the existing route."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused
from .issue_text import numbers
from .journal import Conflict
from .tracker import query

SUBJECT = "text"
STAGE = "requirement-review"
ARCHIVE = "requirement-evidence"
TURNS = 2
WORKING = ("turn", "question")
FAILURES = (Refused, Conflict, OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError)
TEXTY = re.compile(r"(?i)\b(issue texts?|issue bod(?:y|ies)|issue descriptions?|tracker issues?|github issues?|issues? (?:is|are) "
                   r"(?:missing|lacking)|acceptance criteria section of|criteria? of (?:each|every|the)\b[\w ]*\bissues?)")
REFERENCE = re.compile(r"(?i)\b(?:the|a|an|its|their|this|that)\s+#(\d+)")
BRIEF = """Acknowledge your assignment with process-worker ack. Read /run/process-grant/packet.json. A review of the head
of Task packet.task rejected it, and the development turn that answered the rejection could change no tracker issue: the
issue TEXTS named in packet.issues are what the finding, or the Governor's ruling on it, calls wrong. packet.finding is the
review's finding and packet.ruling the Governor's ruling (either may be empty). packet.issues holds each issue as it reads
now (number, title, body). Edit only those issues, and change nothing else: keep every section, keep every existing criterion
exactly as written, and add or correct only what the ruling or the finding states, in the same line form
"- [ ] <n>. <observable result>" numbered from 1 in order. Change no criterion's meaning beyond what the ruling states: a ruling
that gives the line itself is copied word for word. packet.answers holds an owner's recorded answer to a product Question about
a started issue; write that answer, and only that, into the issue. Write {"text":<packet.text>,"bodies":[{"issue":<number>,
"body":"<the complete new description>"}]} to /tmp/text.json with one entry for each issue you changed. If every issue in
packet.issues already reads as the ruling states, change nothing and write {"text":<packet.text>,"bodies":[],"current":true}.
Submit it with
process-worker settle approved /tmp/text.json. The worker has no network. Nobody answers questions in this terminal."""


def flat(value):
    """Every string inside a recorded finding, in order."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in flat(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in flat(item)]
    return []


def texts(cfg, state, task, stop):
    """The review's finding and the Governor's ruling on the Task's rejection, as text."""
    from .worker_receipts import load_review
    action = state["actions"].get(stop["receipt"]) or {}
    try:
        finding = " ".join(flat(load_review(cfg, action)))
    except (OSError, KeyError, TypeError, ValueError, Refused):
        finding = ""
    rows = [row for row in task.get("governorRulings", []) if row.get("stage") == stop["stage"]
            and (row.get("receipt") == stop["receipt"] or row.get("heldAsDefect"))]
    ruling = " ".join(str(row.get(key) or "") for row in rows for key in ("statement", "heldAsDefect"))
    return finding, ruling


def named(task, issue, finding, ruling):
    """The issues the finding or the ruling names as having wrong text, that the Task's own criteria name: an issue it only
    refers to ("the #12 widget") is no text to correct."""
    said = f"{finding} {ruling}"
    criteria = " ".join(task.get("criteria") or [])
    refers = {int(n) for n in REFERENCE.findall(f"{said} {criteria}")}
    return [n for n in numbers(said) if n in set(numbers(criteria)) and n not in refers and n != issue]


def pending(cfg, state, key, task):
    """What this Task owes: its answered rejection, the issues named, the finding and ruling; or None when the rejection is
    not one about issue texts, was not answered unchanged, or its text correction is already settled."""
    from .answered_correction import answered
    stop = task.get("reviewStop") or {}
    done = task.get("textCorrection") or {}
    if (not stop or key in state.get("landedTasks", {}) or not answered(state, task, stop)
            or (done.get("receipt") == stop["receipt"] and done.get("status") in ("settled", "spent"))):
        return None
    finding, ruling = texts(cfg, state, task, stop)
    if not TEXTY.search(f"{finding} {ruling}"):
        return None
    issues = named(task, int(key), finding, ruling)
    return dict(stop=stop, issues=issues, finding=finding, ruling=ruling) if issues else None


def started(state, number):
    """Whether a team took this issue up: its criteria are then the owner's to change, not the analyst's."""
    from .requirement_correction import untouched
    key = str(number)
    # A turn of this correction on the issue is no team taking it up.
    state = dict(state, actions={k: v for k, v in state.get("actions", {}).items() if v.get("planningSubject") != SUBJECT})
    return (key in state.get("landedTasks", {}) or key in state.get("migrationInventory", {})
            or (key in state.get("tasks", {}) and not untouched(state, number)))


def verify_text(packet, assigned, report, disposition):
    """Validate the analyst's signed report against the issues it was given: only those issues, each complete, with every
    section and every criterion it had still there."""
    from .description_rewrite import check_body
    from .requirement_correction import criteria_texts, headings
    if disposition != "approved":
        raise Refused("settle approved: with the corrected bodies, or with bodies [] and current true when every issue in "
                      "packet.issues already reads as the ruling states; a settlement with another disposition is not accepted here")
    if (assigned["issue"] != packet["text"] or assigned["contextDigest"] != packet["digest"]
            or assigned["inputHead"] != packet["revision"]):
        raise Refused("issue text correction differs from its measured packet or assignment: it was measured for another "
                      "issue, digest or revision than the turn it settles")
    if (not isinstance(report, dict) or not {"text", "bodies"} <= set(report) <= {"text", "bodies", "current"}
            or report["text"] != packet["text"]):
        raise Refused('return {"text": <packet.text>, "bodies": [{"issue", "body"}]}, or {"text", "bodies": [], "current": true} '
                      "when every issue in packet.issues already reads as the ruling states")
    bodies = report["bodies"]
    if report.get("current") is True and bodies == []:
        return
    originals = {row["number"]: row["body"] for row in packet["issues"]}
    if (not isinstance(bodies, list) or not bodies or any(not isinstance(row, dict) or set(row) != {"issue", "body"} for row in bodies)
            or len({row["issue"] for row in bodies}) != len(bodies) or any(row["issue"] not in originals for row in bodies)):
        raise Refused("each corrected text names once one of the issues the packet holds")
    for row in bodies:
        before = originals[row["issue"]]
        check_body(row["body"])
        if row["body"].strip() == before.strip():
            raise Refused(f"the corrected text of #{row['issue']} is the text that failed")
        kept = iter(criteria_texts(row["body"]))
        if headings(before) - headings(row["body"]) or not all(any(text == new for new in kept) for text in criteria_texts(before)):
            raise Refused(f"the corrected text of #{row['issue']} dropped a section or changed a criterion it had")


def digest(bodies):
    return hashlib.sha256(canonical(sorted((int(n), hashlib.sha256(b.encode()).hexdigest()) for n, b in bodies.items()))).hexdigest()


def observe(binding, key, found, state, read, head, answers):
    """The packet: the finding, the ruling and each editable issue as it reads now."""
    prefix = f"repos/{binding['slug']}/issues/"
    editable, asked = [], []
    for number in found["issues"]:
        row = read(["api", prefix + str(number)])
        if row.get("number") != number or row.get("state") != "open":
            continue
        if started(state, number) and number not in answers:
            asked.append(number)
            continue
        editable.append(dict(number=number, title=row.get("title"), body=row.get("body") or ""))
    packet = dict(text=None, task=int(key), finding=found["finding"][:6000], ruling=found["ruling"][:6000], issues=editable,
                  answers=[answers[n] for n in sorted(answers)], receipt=found["stop"]["receipt"])
    return packet, asked


def advance(cfg, store, binding, enabled, key, found, *, read=query, review=None, edit=None, head=None, clock=time.time,
            raise_question=None, out=None):
    """Move one Task's text correction one step. Returns "turn" while the analyst's turn is out or being sent, "question"
    while a product Question about a started issue is open, "settled" once the edited texts are recorded, "spent" when the
    turns are used up, or None when nothing is owed."""
    from .description_rewrite import raise_question as file
    from .question_hold import change
    from .owner_stop import _write
    from .question_hold import recorded_answer
    from .scope_reconciliation import edit_body
    from .requirement_correction import withdraw
    from .task_links import owned_state
    say = out or sys.stderr
    tip, state = owned_state(cfg, store, binding, enabled)
    task = state["tasks"][key]
    stop = found["stop"]
    row = dict(task.get("textCorrection") or {})
    if row.get("receipt") != stop["receipt"]:
        row = dict(receipt=stop["receipt"], status="turn", failed=0)
    def record(**change):
        row.update(change)
        def put(live_state, live):
            held = live.get("textCorrection") or {}
            if held.get("receipt") == row["receipt"] and held.get("status") in ("settled", "spent") and row["status"] != held["status"]:
                # Another pass of the same correction ended it first: an end is never taken back by a pass that began earlier.
                row.update(held)
                return
            live["textCorrection"] = dict(row)
            if "textDigest" in row:
                live["textDigest"] = row["textDigest"]
                action = live_state["actions"].get(live.get("artifact")) or {}
                if row["status"] == "settled" and action.get("head"):
                    from .workflow import permit_dispute
                    permit_dispute(live, action["head"])
        _, current = store.read()
        _write(store, current, enabled, key, current["tasks"][key], put)
    if row["status"] in ("settled", "spent"):
        return row["status"]
    answers = {}
    for ident, entry in sorted(state.get("productQuestions", {}).items()):
        if entry.get("issue") == int(key) and entry.get("textFor") and entry.get("status") == "filed":
            got = recorded_answer(cfg, state, entry)
            if got:
                for number in entry["textFor"]:
                    answers[number] = dict(issue=number, question=got["number"], text=got["text"])
    if head is None:
        from .base_merge import default_head as head
    packet, asked = observe(binding, key, found, state, read, head, answers)
    if asked and not row.get("asked"):
        parent = read(["api", f"repos/{binding['slug']}/issues/{asked[0]}/parent"])
        title = "Reword the written criteria of started " + ", ".join(f"#{n}" for n in asked) + "?"
        body = (f"Task #{key} was rejected by its {stop['stage']} review because the written criteria of "
                + ", ".join(f"#{n}" for n in asked) + " lack what its own criterion requires. Those issues were already taken "
                "up by a team, and a started issue's criteria are not reworded to fit a verdict. Decide whether their written "
                f"criteria are changed as the ruling states.\n\nRuling: {found['ruling'][:3000] or 'none'}\n\nFinding: "
                f"{found['finding'][:3000]}")
        ident = (raise_question or file)(cfg, store, binding, enabled, int(key), stop["receipt"],
                                         dict(requirement=dict(number=parent["number"])), dict(title=title, body=body))
        change(store, state, enabled, lambda live: not live["productQuestions"][ident].update(textFor=list(asked)))
        record(asked=list(asked))
        print(f"Task #{key}: its {stop['stage']} finding names the texts of started " + ", ".join(f"#{n}" for n in asked)
              + "; a started issue's criteria are the owner's to change, so a product Question is filed and the Task waits on it",
              file=say, flush=True)
    if not packet["issues"]:
        if asked:
            return "question"
        record(status="spent")
        return "spent"
    anchor = next((i["number"] for i in packet["issues"] if str(i["number"]) not in state.get("tasks", {})), packet["issues"][0]["number"])
    packet.update(text=anchor, attempt=row.get("failed", 0), revision=head(binding))
    packet["digest"] = hashlib.sha256(canonical(packet)).hexdigest()
    withdraw(cfg, store, binding, enabled, {i["number"] for i in packet["issues"]}, out=say)
    if review is None:
        from .prior_work import planning_review
        review = lambda p: planning_review(cfg, store, binding, p, enabled, None, subject=SUBJECT, stage=STAGE,
                                           archive_name=ARCHIVE, brief=BRIEF, report_fields=("bodies", "current"))
    texts_now = {i["number"]: i["body"] for i in packet["issues"]}
    if task.get("textDigest") and not asked and digest(texts_now) == task["textDigest"]:
        # The texts these issues read as now are the texts a correction of this Task already wrote and recorded: it is settled,
        # and no turn is sent to find that nothing is left to change.
        record(status="settled", textDigest=task["textDigest"], issues=sorted(texts_now))
        print(f"Task #{key}: the issue texts #" + ", #".join(str(n) for n in sorted(texts_now)) + " already read as the correction "
              f"recorded (digest {task['textDigest'][:12]}); no further turn is sent and its {stop['stage']} review judges the head again",
              file=say, flush=True)
        return "settled"
    _, fresh = store.read()
    ended = (fresh["tasks"].get(key, {}).get("textCorrection") or {})
    if ended.get("receipt") == stop["receipt"] and ended.get("status") in ("settled", "spent"):
        return ended["status"]
    sent = state["actions"].get(row.get("action")) or {}
    if (row.get("turns", 0) >= TURNS and sent.get("status") == "settled"
            and not (sent.get("disposition") == "approved" and sent.get("assessment") and sent.get("contextDigest") == packet["digest"])):
        record(status="spent")
        print(f"Process fault: Task #{key}: the business analyst's {TURNS} turns on the issue texts of its {stop['stage']} finding "
              "ended without a recorded correction; no third turn is sent and the Governor holds the Task by the existing route",
              file=say, flush=True)
        return "spent"
    result = review(packet)
    if result["next"].startswith("await-"):
        if row.get("action") != result.get("receipt"):
            record(status="turn", action=result.get("receipt"), turns=row.get("turns", 0) + 1)
            print(f"Task #{key}: the business analyst is sent to correct the issue texts "
                  + ", ".join(f"#{i['number']}" for i in packet["issues"]) + f" that its {stop['stage']} finding names "
                  f"(turn {row.get('turns', 0)} of {TURNS})", file=say, flush=True)
        return "turn"
    if result["next"] != "reviewed":
        failed = row.get("failed", 0) + 1
        if failed >= TURNS:
            record(status="spent", failed=failed)
            print(f"Task #{key}: the business analyst's {TURNS} turns on the issue texts of its {stop['stage']} finding ended without "
                  "a correction; the Governor adjudicates it by the existing route", file=say, flush=True)
            return "spent"
        record(status="turn", failed=failed, action=None)
        return "turn"
    originals = {i["number"]: i["body"] for i in packet["issues"]}
    # "current": every issue already reads as the ruling states, so nothing is written; the texts as they read are recorded.
    bodies = dict(originals) if result.get("current") else {int(e["issue"]): e["body"] for e in result["bodies"]}
    prefix = f"repos/{binding['slug']}/issues/"
    def current(number):
        live = read(["api", prefix + str(number)])
        if live.get("number") != number or live.get("state") != "open":
            raise Refused(f"#{number} changed before its text was corrected")
        return live.get("body") or ""
    for number, body in sorted(bodies.items()):
        live = current(number)
        if live == body:
            continue
        if live != originals[number]:
            record(status="turn", failed=row.get("failed", 0) + 1, action=None)
            return "turn"
        def fence(number=number, before=live):
            if current(number) != before:
                raise Refused(f"#{number} changed before its text was corrected")
        (edit or edit_body)(binding, number, body, head(binding), fence)
    for number, body in bodies.items():
        if current(number) != body:
            raise Refused(f"#{number} does not read back as the text the analyst wrote")
    record(status="settled", textDigest=digest(bodies), issues=sorted(bodies))
    print(f"Task #{key}: the business analyst corrected the texts of " + ", ".join(f"#{n}" for n in sorted(bodies))
          + f" and each reads back as written (digest {row['textDigest'][:12]}); its {stop['stage']} review judges the head again "
          "with those texts", file=say, flush=True)
    return "settled"


def escalate(cfg, store, snapshot, enabled, key, task, *, write=None):
    """The answered rejection no text correction is working on goes to the Governor now, by the existing route for a loop
    that development answered without a change. Returns whether the Task was handed over."""
    from .convergence import latest_rejection, stop_unchanged
    from .owner_stop import _write
    from .workflow import reviewed_head
    stop = task.get("reviewStop") or {}
    review = latest_rejection(snapshot, int(key))
    if (not review or review["id"] != stop.get("receipt") or task.get("stage") != stop.get("stage") or task.get("active")
            or task.get("disputedReview") or task.get("spentStage") or task.get("gateCorrection") or task.get("publication")
            or (task.get("governorBinding") or {}).get("receipt") == review["id"]
            or (task.get("disputeCase") or {}).get("state") == "pending"
            or not reviewed_head(snapshot, int(key), stop["stage"], task)):
        return False
    from .answered_correction import held_step
    if not held_step(snapshot, task, stop, task.get("disputeCase")):
        return False
    done = []
    def hand(state, live):
        if live.get("stage") == stop["stage"] and not live.get("active") and not live.get("spentStage"):
            stop_unchanged(state, int(key), live, state["actions"][review["id"]])
            done.append(key)
    return bool((write or _write)(store, snapshot, enabled, key, task, hand) and done)


def sweep(cfg, store, snapshot, enabled, *, read=query, review=None, write=None, edit=None, head=None, clock=time.time, out=None):
    """Every pass: send the analyst for the issue texts of each rejection answered unchanged that names them; hand to the
    Governor each answered rejection that names none, or whose correction is spent. One Task's failure stops no other."""
    from .config import project_binding
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for key, task in sorted(snapshot.get("tasks", {}).items()):
        if key in snapshot.get("landedTasks", {}) or not (task.get("reviewStop") or {}):
            continue
        try:
            found = pending(cfg, snapshot, key, task)
            if found:
                if task.get("stage") not in ("conformance", "qa", "owner-decision"):
                    continue
                binding = project_binding(cfg["worktree"])
                outcome = advance(cfg, store, binding, enabled, key, found, read=read, review=review, edit=edit, head=head,
                                  clock=clock, out=sys.stderr)
                changed = outcome in ("settled", "spent") or changed
                if outcome != "spent":
                    continue
                task = store.read()[1]["tasks"][key]
            changed = escalate(cfg, store, store.read()[1], enabled, key, task, write=write) or changed
        except FAILURES as error:
            from .seat_yield import fault
            print(f"Task #{key} text correction pending: {fault(error)}; it is tried again on the next pass",
                  file=sys.stderr, flush=True)
    return changed
