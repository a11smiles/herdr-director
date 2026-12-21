"""Show a task's Codex-approved plan in the Herdr plan tab and keep each step's state there. Run through the
plan-tab wrapper and the plan-tracking skill; agents never call director-plan directly.

  submit <n>                     clear the tab, then send every step of the approved plan as idle (pending)
  update <n> <step> <state>      set one step to pending, in progress or done
  clear <n>                      clear the tab

Step N is the plan record's Nth criterion and its title that criterion's text. The record is read
through plan_review and never written; "approved" means what `plan-review gate` means. Outside Herdr (no
HC_TERMINAL_ID) every mode prints the skip line and exits 0 doing nothing. director-plan writes to the terminal that
runs it and its clear wipes that terminal's whole plan, so the tab's state is one file per terminal,
.plans/plan-tab/terminal-<terminal>.json, naming the one issue submitted there, its approval identity (approved.sha256
and approved.version) and every step's title and state. update and clear for any other issue are refused, and update
is refused once the approved plan differs from the one submitted.

One line per run: success and the skip on stdout, refusals and failures on stderr.
Exit codes: 0 done or skipped; 1 bad arguments; 2 refused; 3 a director-plan, gh or git call failed.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import plan_review  # noqa: E402

USAGE = "usage: plan-tab submit <n> | update <n> <step> <state> | clear <n>"
DIRECTOR_PLAN = os.path.expanduser("~/.config/herdr-app/director/bin/director-plan")
STATES = {"pending": "idle", "in progress": "working", "done": "done"}
TAB_STATE = os.path.join(".plans", "plan-tab")
SKIPPED = "plan-tab: skipped: not in Herdr (HC_TERMINAL_ID is not set)"
NOT_SUBMITTED = "the plan was not submitted in this terminal"
CHANGED = "the approved plan changed since it was submitted; run submit again"


class Stop(Exception):
    """The run's one line on stderr and its exit code."""

    def __init__(self, line, code):
        super().__init__(line)
        self.code = code


def refused(number, cause, code=2):
    return Stop("plan-tab: #%d refused: %s" % (number, cause), code)


def herdr_terminal(environ):
    """The Herdr terminal ID (HC_TERMINAL_ID) when it is set and non-empty, else None; the only place the environment
    is read."""
    return environ.get("HC_TERMINAL_ID") or None


def argv_for(*parts):
    """[interpreter..., path, *args] for a kit script (see launch_argv.py): a `#!` file is never exec'd, so the process
    started is not one with a shebang history (a macOS kernel leak)."""
    import runpy
    return runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "launch_argv.py"))["argv_for"](*parts)


def run_director_plan(number, where, args):
    """Run director-plan with `args` (an argv list, no shell); a missing binary or a nonzero exit stops the run as
    `failed at <where>` with exit 3."""
    try:
        done = subprocess.run(argv_for(DIRECTOR_PLAN, *args), capture_output=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise Stop("plan-tab: #%d failed at %s: %s" % (number, where, error), 3)
    if done.returncode != 0:
        raise Stop("plan-tab: #%d failed at %s: director-plan exited %d: %s"
                   % (number, where, done.returncode, done.stderr.strip()), 3)


def issue_number(text):
    """The issue number as plan_review reads it; anything else is a usage error."""
    try:
        return plan_review.issue_number(text)
    except plan_review.Refused:
        raise Stop(USAGE, 1)


def approved_record(number):
    """(repository root, record) of the issue's approved plan record; refused with plan_review's own cause."""
    try:
        root = plan_review.repository_root()
        title, body = plan_review.fetch_issue(root, number)
        _, record = plan_review.require_record(root, number, title, body)
        plan_review.require_current_approval(root,number,record,body)
    except plan_review.Refused as refusal:
        raise refused(number, str(refusal).removeprefix("plan-review: "), refusal.code)
    return root, record


def steps_of(record):
    """[(k, title)]: step k is the record's kth criterion, its title that criterion's text unchanged."""
    return [(k, criterion["text"]) for k, criterion in enumerate(record["criteria"], 1)]


def parse_state(number, word):
    if word not in STATES:
        raise refused(number, "unknown state %r; use pending, in progress or done" % word)
    return word


def parse_step(number, text, steps):
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= len(steps)):
        raise refused(number, "step %s is not in the plan record (steps 1 to %d)" % (text, len(steps)))
    return int(text)


def state_path(root, terminal):
    """The terminal's one tab-state file: a clear wipes the terminal's whole plan, whichever issue it showed."""
    return os.path.join(root, TAB_STATE, "terminal-%s.json" % terminal)


def read_state(number, path):
    """The tab state of this terminal's last submit; refused when there is none or it is another issue's."""
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        raise refused(number, NOT_SUBMITTED)
    if state["issue"] != number:
        raise refused(number, NOT_SUBMITTED)
    return state


def approval_identity(record):
    """What names the approved plan a submit showed: the stored approval's sha256 and version."""
    return {"sha256": record["approved"]["sha256"], "version": record["approved"]["version"]}


def refuse_changed_plan(number, state, record, steps):
    """Refuse when the approved record is no longer the one submitted: its approval identity or a title differs."""
    if state["approved"] != approval_identity(record) or state["titles"] != [title for _, title in steps]:
        raise refused(number, CHANGED)


def remove_state(path):
    if os.path.exists(path):
        os.remove(path)


def command_submit(terminal, arguments):
    if len(arguments) != 1:
        raise Stop(USAGE, 1)
    number = issue_number(arguments[0])
    root, record = approved_record(number)
    steps = steps_of(record)
    if not steps:
        return "plan-tab: #%d nothing sent: the plan has no steps" % number
    path = state_path(root, terminal)
    run_director_plan(number, "clear", ["clear"])
    remove_state(path)
    for k, title in steps:
        run_director_plan(number, "step %d" % k, ["step", str(k), STATES["pending"], title])
    plan_review.write_record(path, {"issue": number, "terminal": terminal, "approved": approval_identity(record),
                                    "titles": [title for _, title in steps],
                                    "steps": [{"state": "pending", "before": "pending"} for _ in steps]})
    return "plan-tab: #%d submitted %d steps" % (number, len(steps))


def command_update(terminal, arguments):
    if len(arguments) != 3:
        raise Stop(USAGE, 1)
    number = issue_number(arguments[0])
    word = parse_state(number, arguments[2])
    root, record = approved_record(number)
    steps = steps_of(record)
    k = parse_step(number, arguments[1], steps)
    path = state_path(root, terminal)
    state = read_state(number, path)
    refuse_changed_plan(number, state, record, steps)
    step = state["steps"][k - 1]
    if step["state"] != word:
        run_director_plan(number, "step %d" % k, ["step", str(k), STATES[word], steps[k - 1][1]])
        step.update(state=word, before=step["state"])
        plan_review.write_record(path, state)  # the same whole-file write as the record's, to the tab-state file
    return "plan-tab: #%d step %d: %s -> %s" % (number, k, step["before"], step["state"])


def command_clear(terminal, arguments):
    if len(arguments) != 1:
        raise Stop(USAGE, 1)
    number = issue_number(arguments[0])
    root, _ = approved_record(number)
    path = state_path(root, terminal)
    read_state(number, path)
    run_director_plan(number, "clear", ["clear"])
    remove_state(path)
    return "plan-tab: #%d cleared" % number


COMMANDS = {"submit": command_submit, "update": command_update, "clear": command_clear}


def main(argv):
    if not argv or argv[0] not in COMMANDS:
        sys.stderr.write(USAGE + "\n")
        return 1
    terminal = herdr_terminal(os.environ)
    if terminal is None:
        print(SKIPPED)
        return 0
    try:
        print(COMMANDS[argv[0]](terminal, argv[1:]))
    except Stop as stop:
        sys.stderr.write(str(stop) + "\n")
        return stop.code
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
