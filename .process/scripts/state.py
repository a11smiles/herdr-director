"""Read and write the session state file. Run through state.sh.

The file is .plans/STATE.md in the selected project checkout. PROCESS_PROJECT_ROOT selects the checkout explicitly.
The file records current state and the event log records changes. It has a title and these sections, in
this order: Session start, Stack heads, Running agents, Retired agents, Decision queue, Next step, Pointers. The
table sections are written only by this script's row commands; set-section replaces any section's body as text.

Every write rereads the file under an exclusive lock (STATE.md.lock), rewrites the whole file to a temporary file in
the same folder and renames it over the old one, so a reader never sees half a file and parallel writers don't lose
each other's changes. A write that would make the file longer than MAX_LINES lines is refused.

show prints the file. When $CLAUDE_CODE_SESSION_ID is set and Session start doesn't hold its first SESSION_PREFIX
characters, show first prints STALE_SESSION on stdout, since an earlier session wrote that section.

Retired agents keeps the KEEP_RETIRED most recent rows. agent-stop appends each older row to the event log
($STATE_EVENT_LOG, relative to the project folder, or .plans/state-events.log) before the file is replaced, so no row
is lost and retired agents never fill the cap. If the log can't be written, STATE.md is left unchanged (exit 3).

Times come from the clock, as `date '+%H:%M:%S %Z'` prints them ("02:26:36 EST"): the Since and Stopped columns and
the event log's stamps. agent-start and agent-stop accept a last time argument only to ignore it; after the write
they say "time argument ignored" on stderr. received appends "<stamp> <event> (received by <stamp>)" to the event log,
without reading or writing STATE.md, and prints only the stamp, for the brief. log appends "<stamp> <text>" to the
event log, also without STATE.md, and prints nothing; its text follows the same one-line rule, so a pipe is refused.

stalled reads STATE.md without the lock and writes nothing. For each Running agents row, in table order, it
prints "<ID> <ROLE> <TASK> <n>m" when the row's <ID>.output file in $STATE_TASKS_DIR (the session's tasks folder,
relative to the project folder) was last modified STALL_MINUTES or more whole minutes ago, following a symlink as
`stat -L` does, and "<ID> <ROLE> <TASK> no output file" when there's no file there. It exits 0 when nothing is listed
too. With $STATE_TASKS_DIR unset or empty it says so on one line and is refused (exit 2) before STATE.md is read; an
output file that can't be read for another reason exits 3, and nothing is listed.

agent-start --task <N>, right after <TASK>, sets issue N and each open ancestor to In Progress as start-task.sh does
(start_task.py's rules, lines and read-backs: only from Todo, Planned or no Status; any other Status is kept and
named, and the row is still added). The Status is set while the lock is held, after the new row and the
line cap are checked and before STATE.md is written, so a refused row sets no Status and a Status set that fails or is
refused adds no row: STATE.md is left byte for byte as it was (exit 2 when start-task refuses the task, else 3). A
role ending in -developer needs --task; without it agent-start is refused (exit 2) before the file is read.

stack-refresh fills Stack heads from `gh stack view --json`, or git's branch and HEAD, run in the project checkout, or
in <TREE> when it's given, such as a scratch worktree a stack is built in. The file written is still the
project's STATE.md, never <TREE>'s. A <TREE> gh and git can't run in is refused (exit 2) before gh runs.

report <ID> <TURN> saves the bytes on stdin as a report of the agent <ID>, a row of Running agents or Retired
agents, and says where. The folder is $PROCESS_SCRATCH_DIR/reports when that variable is set and not empty, else
<project>/.plans/reports; a PROCESS_SCRATCH_DIR that isn't an existing folder is refused (exit 2) before anything is
written. In this order: (0) STATE.md is read without the lock, and an <ID> that isn't a row is refused (exit 2,
"report refused: <ID> is not in the registry") with nothing written, not even the lock file; then, under the lock:
(1) the row is checked again; (2) the folder is created 0700 if it is missing; (3) the file
<ID>-turn<TURN>-<UTC YYYYMMDDTHHMMSSZ>-<8 hex digits>.md is created with O_EXCL, mode 0600, retrying with a new suffix
when the name exists (up to REPORT_TRIES tries, then exit 3), written and fsynced; (4) the Pointers line
"- Report of <ID>: <PATH> (sha256 <HEX>)" replaces the agent's earlier one, or is appended; (5) "report <ID> turn
<TURN> <PATH> sha256 <HEX>" is appended to the event log. Under the lock, "- Report of <ID>:" lines of agents in neither
table (their rows were evicted) are dropped from Pointers; every other line is kept. A relative PROCESS_SCRATCH_DIR is
made absolute. The event is appended only after STATE.md is replaced; if the append fails, STATE.md's previous text
is put back (the log is never rewritten). If step 4 or 5 fails the new file is removed and STATE.md is
unchanged (exit 3). stdout is the absolute path, then "sha256 <HEX>" of the bytes written.

verdict <N> saves the bytes on stdin as the reviewer's verdict comment on item N (a whole number from 1), as
save-verdict-comment.sh sends it, with report's folder, file rules, rollback and stdout, and no registry check: the
file is verdict-<N>-<UTC YYYYMMDDTHHMMSSZ>-<8 hex digits>.md, the Pointers line "- Verdict comment of #<N>: <PATH>
(sha256 <HEX>)" replaces the item's earlier one, or is appended, and "verdict #<N> <PATH> sha256 <HEX>" is appended
to the event log. Report lines are left as they are.

Everything is read and written as UTF-8 whatever the locale: STATE.md, set-section's source, gh and git output, and
show's output. Exit codes: 0 done; 1 bad arguments, a bad table value (including one that isn't UTF-8 text), a heading
line in a section body, a source file (or stdin) that can't be read or isn't UTF-8, or the hook library can't be
loaded (a traceback); 2 refused (over the line cap, a
running agent or queued decision ID that's already there or isn't, a -developer role without --task, a task
start-task.sh refuses, stalled without $STATE_TASKS_DIR, or a stack-refresh <TREE> that doesn't exist, is a broken
link, isn't a folder, can't be opened or isn't in a git work tree, named on one line with the reason); 3 the file is
missing (show), can't be read or
isn't UTF-8, doesn't have the fixed sections, has a table this script didn't write, the lock or the new file can't be
written (STATE.md is unchanged), show's stdout is closed or can't be written, gh or git printed output that isn't
UTF-8, gh and git both failed, or an output file stalled checks can't be read.
"""
import hashlib
import itertools
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import time

# Workers mount the shared kit. A desktop installation supplies the same library under the user's home.
sys.dont_write_bytecode = True
scripts = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, scripts)
from train_project import project_file
import state_rows as rows_library

TITLE = rows_library.TITLE
SECTIONS = rows_library.SECTIONS
COLUMNS = rows_library.COLUMNS
MAX_LINES = rows_library.MAX_LINES
HEADING = rows_library.HEADING
Failure = rows_library.Failure
UsageError = rows_library.UsageError
Refused = rows_library.Refused
read_state = rows_library.read_state
load = rows_library.load
strip_blank = rows_library.strip_blank
render = rows_library.render
capped = rows_library.capped
unwritable = rows_library.unwritable
replace_file = rows_library.replace_file
cell = rows_library.cell
header = rows_library.header
table = rows_library.table
put_table = rows_library.put_table
locked = rows_library.locked
Timeout = rows_library.Timeout

KEEP_RETIRED = 5
STACK_TOP = 5
SHORT_SHA = 7
SESSION_PREFIX = 8
STALE_SESSION = "Session start was written by an earlier session; rewrite it with state.sh set-section session -"
TASK_OPTION = "--task"
DEVELOPER_SUFFIX = "-developer"
STALL_MINUTES = 10
REPORT_TRIES = 5
REPORT_ID = re.compile(r"[A-Za-z0-9_-]+")
POINTER_PREFIX = "- Report of %s: "
REPORT_LINE = re.compile(r"- Report of ([A-Za-z0-9_-]+): ")
VERDICT_PREFIX = "- Verdict comment of #%s: "
NUMBER = re.compile(r"[1-9][0-9]*")
USAGE = """usage: state.sh show
       state.sh received <EVENT>
       state.sh log <TEXT>
       state.sh stalled
       state.sh set-section <%s> <FILE|->
       state.sh agent-start <ID> <ROLE> <TASK> [--task <N>] [TIME, ignored]
       state.sh agent-stop <ID> [TIME, ignored]
       state.sh queue-add <ID> <DECISION> <DEFAULT> <IF-APPROVED> <WHO>
       state.sh queue-remove <ID>
       state.sh report <ID> <TURN>
       state.sh verdict <N>
       state.sh stack-refresh [<TREE>]""" %"|".join(slug for slug, _ in SECTIONS)


def project_dir():
    if not os.environ.get("PROCESS_PROJECT_ROOT") and os.environ.get("CLAUDE_PROJECT_DIR"):
        return os.environ["CLAUDE_PROJECT_DIR"]
    return os.path.dirname(os.path.dirname(project_file(scripts)))


def state_path():
    return os.path.join(project_dir(), ".plans", "STATE.md")


def now():
    """The local clock time as `date '+%H:%M:%S %Z'` prints it, for example "02:26:36 EST"."""
    return time.strftime("%H:%M:%S %Z")


def age(seconds):
    """How long ago, in the largest two whole units: "under a minute", "5 min", "2 h 5 min", "1 d 1 h"."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return "%d min" % minutes
    if minutes < 24 * 60:
        return "%d h %d min" % divmod(minutes, 60)
    return "%d d %d h" % (minutes // (24 * 60), minutes % (24 * 60) // 60)


def save(path, text, log_lines=()):
    """Append any log lines to the event log, then replace the file with the text."""
    if log_lines:
        append_log(log_lines)
    replace_file(path, text)


def read_source(source):
    """The text of the file, or of stdin for "-", as UTF-8 whatever the locale."""
    try:
        if source == "-":
            # Python sets sys.stdin to None when the process starts with stdin closed.
            if sys.stdin is None:
                raise UsageError("can't read -: stdin is closed")
            return sys.stdin.buffer.read().decode("utf-8")
        with open(source, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as error:
        raise UsageError("can't read %s: %s" % (source, error))


def set_section(sections, slug, source):
    body = strip_blank(read_source(source).splitlines())
    headings = [line for line in body if HEADING.match(line)]
    if headings:
        raise UsageError("a section body can't hold a heading line (# or ##): %r" % headings[0])
    sections[slug] = body


def agent_start(sections, agent, role, task, ignored_time=None):
    if ignored_time is not None:
        cell(ignored_time)
    row = [cell(agent), cell(role), cell(task), now()]
    rows = table(sections, "running")
    if any(r[0] == agent for r in rows):
        raise Refused("%s is already running; stop it first with agent-stop" % agent)
    put_table(sections, "running", rows + [row])


def task_option(args):
    """(the arguments without agent-start's `--task <N>`, N). The option comes right after <TASK>; without it N is
    None. The arguments are None when N isn't a whole number from 1 or `--task` is in place of a positional value."""
    if args[:1] != ["agent-start"]:
        return args, None
    if TASK_OPTION in args[1:4]:
        return None, None
    if args[4:5] != [TASK_OPTION]:
        return args, None
    if len(args) < 6 or not re.fullmatch(r"[1-9][0-9]*", args[5]):
        return None, None
    return args[:4] + args[6:], int(args[5])


def argv_for(folder, *parts):
    """[interpreter..., path, *args] for a script of the kit (launch_argv.py in `folder`): a `#!` file is never exec'd, so
    the process started is not one with a shebang history (a macOS kernel leak)."""
    import runpy
    return runpy.run_path(os.path.join(folder, "launch_argv.py"))["argv_for"](*parts)


def set_in_progress(number):
    """Set the task and each open ancestor to In Progress as start-task.sh does (only from Todo, Planned or no
    Status; any other Status is kept), through start_task.main, which prints its own lines. Its exit 2 (the task is
    closed or Done) is Refused; any other failure is a Failure. start_task is imported only here, so a copy of
    state.py without it still runs every other command."""
    code = subprocess.run(argv_for(scripts, os.path.join(scripts, "set-status.sh"), "--start-task", str(number)),
                          cwd=project_dir()).returncode
    if code == 2:
        raise Refused("#%d wasn't started; no Running agents row was added" % number)
    if code != 0:
        raise Failure("start-task failed for #%d (exit %d); no Running agents row was added" % (number, code))


def agent_stop(sections, agent, ignored_time=None):
    if ignored_time is not None:
        cell(ignored_time)
    agent, stopped = cell(agent), now()
    rows = table(sections, "running")
    found = [r for r in rows if r[0] == agent]
    if not found:
        raise Refused("%s isn't a running agent" % agent)
    put_table(sections, "running", [r for r in rows if r[0] != agent])
    put_table(sections, "retired", table(sections, "retired") + [found[0] + [stopped]])
    return retire(sections)


def retire(sections):
    """Keep the KEEP_RETIRED most recent retired rows; return event-log lines for the older ones, oldest first."""
    rows = table(sections, "retired")
    put_table(sections, "retired", rows[-KEEP_RETIRED:])
    return ["%s state.sh: retired agent row moved from STATE.md: | %s |" % (now(), " | ".join(row))
            for row in rows[:-KEEP_RETIRED]]


def event_log_path():
    return os.path.join(project_dir(), os.environ.get("STATE_EVENT_LOG") or os.path.join(".plans", "state-events.log"))


def append_log(lines):
    path = event_log_path()
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("".join(line + "\n" for line in lines))
            f.flush()
            os.fsync(f.fileno())
    except OSError as error:
        raise Failure("can't append to the event log %s: %s; STATE.md is unchanged" % (path, error))


def queue_add(sections, decision_id, decision, default, if_approved, who):
    row = [cell(v) for v in (decision_id, decision, default, if_approved, who)]
    rows = table(sections, "queue")
    if any(r[0] == decision_id for r in rows):
        raise Refused("%s is already queued; remove it first with queue-remove" % decision_id)
    put_table(sections, "queue", rows + [row])


def queue_remove(sections, decision_id):
    decision_id = cell(decision_id)
    rows = table(sections, "queue")
    if not any(r[0] == decision_id for r in rows):
        raise Refused("%s isn't queued" % decision_id)
    put_table(sections, "queue", [r for r in rows if r[0] != decision_id])


def run(*args, timeout=None, cwd=None):
    """(exit code, stdout) of a command run in the folder `cwd`, or the project folder without one; a missing program
    or a folder it can't run in counts as a failure. Its stderr is discarded unread, and stdout is read as UTF-8
    whatever the locale; stdout that isn't UTF-8 is a Failure. With a `timeout` in seconds, see bounded_run."""
    if timeout is not None:
        return bounded_run(args, timeout, cwd)
    try:
        done = subprocess.run(list(args), cwd=cwd or project_dir(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              encoding="utf-8")
    except OSError:
        return 127, ""
    except UnicodeDecodeError as error:
        raise Failure("%s printed output that can't be decoded: %s" % (" ".join(args), error))
    return done.returncode, done.stdout


def bounded_run(args, timeout, cwd=None):
    """run() of `args` in the folder `cwd`, or the project folder without one, with stdin from /dev/null, in a
    session and process group of its own. When it runs
    longer than `timeout` seconds, or the wait is stopped (Ctrl-C), the whole group is killed and the command reaped,
    so no process of the group is left; running longer is a Failure naming the command, and a stop goes on."""
    try:
        process = subprocess.Popen(list(args), cwd=cwd or project_dir(), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
                                   start_new_session=True)
    except OSError:
        return 127, ""
    try:
        out, _ = process.communicate(timeout=timeout)
    except UnicodeDecodeError as error:  # raised once it has exited and been reaped
        raise Failure("%s printed output that can't be decoded: %s" % (" ".join(args), error))
    except BaseException as error:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except PermissionError:
            pass  # macOS refuses a group whose only process has exited and not been reaped; nothing is left to kill
        process.wait()
        if isinstance(error, subprocess.TimeoutExpired):
            raise Failure("%s timed out after %s seconds" % (" ".join(args), timeout)) from error
        raise
    return process.returncode, out


def stack_rows(cwd):
    """Open branches of the gh stack seen from the folder `cwd` (None: the project folder), top first, or None when
    gh can't show a stack."""
    code, out = run("gh", "stack", "view", "--json", cwd=cwd)
    if code != 0:
        return None
    try:
        rows = [[cell(b["name"]), cell(branch_sha(b, cwd)), "#%d" % b["pr"]["number"] if b.get("pr") else "-"]
                for b in json.loads(out)["branches"] if not b["isMerged"]]
    except (ValueError, KeyError, TypeError, UsageError) as error:
        raise Failure("gh stack view returned unexpected output: %s" % error)
    return list(reversed(rows))


def branch_sha(b, cwd):
    """The short SHA of a gh stack branch. gh leaves out head for a branch with no commits of its own, so that one
    comes from git's refs/heads/<name> in the folder `cwd` (a tag with the same name doesn't count), or "-" when git
    can't resolve it."""
    if "head" in b:
        return b["head"][:SHORT_SHA]
    code, head = run("git", "rev-parse", "--verify", "refs/heads/" + b["name"], cwd=cwd)
    return head.strip()[:SHORT_SHA] if code == 0 else "-"


def trim_stack(rows):
    if len(rows) <= STACK_TOP + 2:
        return rows
    return rows[:STACK_TOP] + [["(%d more)" % (len(rows) - STACK_TOP - 1), "-", "-"], rows[-1]]


def git_head(cwd):
    """The git branch and HEAD in the folder `cwd`, or the project folder when it's None, for a checkout that isn't
    in a gh stack."""
    code, head = run("git", "rev-parse", "--verify", "HEAD", cwd=cwd)
    if code != 0:
        folder = cwd or project_dir()
        raise Failure("gh stack view failed and git can't read HEAD in %s"
                      % (folder if folder.isprintable() else repr(folder)))
    code, name = run("git", "symbolic-ref", "--short", "-q", "HEAD", cwd=cwd)
    return [[cell(name.strip()) if code == 0 else "(detached)", head.strip()[:SHORT_SHA], "-"]]


def check_tree(tree):
    """Refused, naming the tree and the reason, unless stack-refresh's <TREE> is a folder gh and git can run in that
    is inside a git work tree. A link to a folder is that folder."""
    if not os.path.lexists(tree):
        reason = "doesn't exist"
    elif not os.path.exists(tree):
        reason = "is a broken link"
    elif not os.path.isdir(tree):
        reason = "isn't a folder"
    elif not os.access(tree, os.X_OK):
        reason = "can't be opened"
    else:
        # git prints "true" only inside a work tree, and nothing when it fails; in a .git folder it prints "false".
        _, out = run("git", "rev-parse", "--is-inside-work-tree", cwd=tree)
        if out.strip() == "true":
            return
        reason = "isn't a git worktree"
    raise Refused("the tree %s %s" % (tree if tree.isprintable() else repr(tree), reason))


def stack_refresh(sections, tree=None):
    """Stack heads from the gh stack, or git's branch and HEAD, seen from the worktree `tree`, or else the project
    checkout. STATE.md is the project's either way."""
    if tree is not None:
        check_tree(tree)
    rows = stack_rows(tree)
    put_table(sections, "stack", trim_stack(rows) if rows is not None else git_head(tree))


COMMANDS = {"set-section": (set_section, 2, 2), "agent-start": (agent_start, 3, 4), "agent-stop": (agent_stop, 1, 2),
            "queue-add": (queue_add, 5, 5), "queue-remove": (queue_remove, 1, 1), "stack-refresh": (stack_refresh, 0, 1)}
# Commands whose optional last argument is a time; it's checked as a table value but ignored, since the clock sets it.
TIME_IGNORED = ("agent-start", "agent-stop")


def check_session(text):
    """The STALE_SESSION line when Session start doesn't hold the first SESSION_PREFIX characters of
    $CLAUDE_CODE_SESSION_ID, or else "". The section runs, as in load(), from its heading to the next ## line; without
    the variable the prefix is empty, which every body holds."""
    lines = text.splitlines()
    heading = "## " + dict(SECTIONS)["session"]
    body = lines[lines.index(heading) + 1:] if heading in lines else []
    body = itertools.takewhile(lambda line: not line.startswith("## "), body)
    session = os.environ.get("PROCESS_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if session[:SESSION_PREFIX] not in "\n".join(body):
        return STALE_SESSION + "\n"
    return ""


def write_stdout(text):
    """Write the text to stdout as UTF-8 whatever the locale. A stdout that's closed or can't be written is a Failure;
    after a failed write, stdout is pointed at /dev/null so the exit flush doesn't fail again."""
    # Python sets sys.stdout to None when the process starts with stdout closed.
    if sys.stdout is None:
        raise Failure("can't write to stdout: it's closed")
    try:
        sys.stdout.buffer.write(text.encode("utf-8"))
        sys.stdout.buffer.flush()
    except OSError as error:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise Failure("can't write to stdout: %s" % error)


def show(path):
    text = read_state(path)
    if text is None:
        raise Failure("no state file at %s; any write command creates it" % path)
    write_stdout(check_session(text) + text)
    return 0


def received(event):
    """Append "<stamp> <event> (received by <stamp>)" to the event log, then print the stamp for the brief."""
    # One line of UTF-8 text, checked as a table value, so the log keeps one event per line.
    event, stamp = cell(event), now()
    append_log(["%s %s (received by %s)" % (stamp, event, stamp)])
    write_stdout(stamp + "\n")
    return 0


def log(text):
    """Append "<stamp> <text>" to the event log. It prints nothing."""
    # One line of UTF-8 text, checked as a table value, so the log keeps one event per line.
    text, stamp = cell(text), now()
    append_log(["%s %s" % (stamp, text)])
    return 0


def tasks_dir():
    """The session's tasks folder: $STATE_TASKS_DIR, relative to the project folder. Unset or empty is Refused."""
    folder = os.environ.get("STATE_TASKS_DIR")
    if not folder:
        raise Refused("STATE_TASKS_DIR is unset; set it to the session's tasks folder (nothing was listed)")
    return os.path.join(project_dir(), folder)


def output_age(path):
    """The whole minutes since the file at path was last modified, following a symlink as `stat -L` does, or None
    when there's no file there. Any other error is a Failure."""
    try:
        return int((time.time() - os.stat(path).st_mtime) // 60)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Failure("can't read the output file %s: %s; nothing was listed" % (path, error))


def stalled(path):
    """Print each Running agents row whose output file is STALL_MINUTES or more whole minutes old, or missing."""
    folder = tasks_dir()
    lines = []
    for agent, role, task, _ in table(load(path), "running"):
        minutes = output_age(os.path.join(folder, agent + ".output"))
        if minutes is None:
            lines.append("%s %s %s no output file" % (agent, role, task))
        elif minutes >= STALL_MINUTES:
            lines.append("%s %s %s %dm" % (agent, role, task, minutes))
    write_stdout("".join(line + "\n" for line in lines))
    return 0


def reports_folder():
    """$PROCESS_SCRATCH_DIR/reports, or <project>/.plans/reports when the variable is unset or empty. A PROCESS_SCRATCH_DIR
    that isn't an existing folder is Refused."""
    scratch = os.environ.get("PROCESS_SCRATCH_DIR")
    if not scratch:
        return os.path.join(os.path.abspath(project_dir()), ".plans", "reports")
    if not os.path.isdir(scratch):
        raise Refused("report refused: PROCESS_SCRATCH_DIR %s isn't an existing folder; nothing was written"
                      % (scratch if scratch.isprintable() else repr(scratch)))
    return os.path.join(os.path.abspath(scratch), "reports")


def require_registered(sections, agent):
    """Refused unless the agent is a row of Running agents or Retired agents."""
    if not REPORT_ID.fullmatch(agent) or not any(
            row[0] == agent for slug in ("running", "retired") for row in table(sections, slug)):
        raise Refused("report refused: %s is not in the registry" % agent)


def read_report():
    """The report's bytes from stdin, unchanged."""
    # Python sets sys.stdin to None when the process starts with stdin closed.
    if sys.stdin is None:
        raise UsageError("can't read the report: stdin is closed")
    try:
        return sys.stdin.buffer.read()
    except OSError as error:
        raise UsageError("can't read the report from stdin: %s" % error)


def create_report(folder, stem, data):
    """Create the folder 0700 if it is missing and a new 0600 file <stem>-<UTC stamp>-<8 hex>.md in it holding the
    data, never overwriting a file; return its path. A file that couldn't be completed is removed."""
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        for _ in range(REPORT_TRIES):
            name = "%s-%s-%s.md" % (stem, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), secrets.token_hex(4))
            path = os.path.join(folder, name)
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                continue
            try:
                with os.fdopen(descriptor, "wb") as f:
                    os.fchmod(f.fileno(), 0o600)
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                    if stat.S_IMODE(os.fstat(f.fileno()).st_mode) != 0o600:
                        raise OSError("the file's mode isn't 0600")
            except BaseException:
                os.unlink(path)
                raise
            return path
    except OSError as error:
        raise Failure("can't save the report in %s: %s; STATE.md is unchanged" % (folder, error))
    raise Failure("can't save the report in %s: %d names in a row already exist; STATE.md is unchanged"
                  % (folder, REPORT_TRIES))


def point_to(lines, prefix, pointer):
    """The Pointers lines with the earlier line that starts with the prefix replaced by the pointer, or the pointer
    appended."""
    mine = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    others = [line for line in lines if not line.startswith(prefix)]
    return others + [pointer] if not mine else others[:mine[0]] + [pointer] + others[mine[0]:]


def drop_evicted(sections):
    """The Pointers lines without a report line of an agent in neither Running agents nor Retired agents (its row was
    evicted); every other line is kept. The path of a dropped report stays in the event log."""
    known = {row[0] for slug in ("running", "retired") for row in table(sections, slug)}
    return [line for line in sections["pointers"]
            if not (REPORT_LINE.match(line) and REPORT_LINE.match(line).group(1) not in known)]


def report(path, agent, turn):
    """Save stdin as the agent's report and record it (see the docstring); print its path and digest."""
    agent = cell(agent)
    folder = reports_folder()
    require_registered(load(path), agent)
    return save_pointed(path, folder, "%s-turn%s" % (agent, turn), POINTER_PREFIX % agent,
                        "report %s turn %s" % (agent, turn), lambda sections: require_registered(sections, agent),
                        drop_evicted)


def verdict(path, number):
    """Save stdin as item number's verdict comment and record it (see the docstring); print its path and digest."""
    return save_pointed(path, reports_folder(), "verdict-%s" % number, VERDICT_PREFIX % number, "verdict #%s" % number,
                        lambda sections: None, lambda sections: sections["pointers"])


def save_pointed(path, folder, stem, prefix, event, check, kept):
    """Save stdin to a new file <stem>-... in the folder; under the lock, after check(sections), point the Pointers
    line starting with the prefix at it among kept(sections), then log "<event> <PATH> sha256 <HEX>". A failure removes
    the file and leaves STATE.md as it was. Print the path and digest."""
    data = read_report()
    with locked(path, None):
        sections = load(path)
        check(sections)
        created = create_report(folder, stem, data)
        try:
            digest = "sha256 " + hashlib.sha256(data).hexdigest()
            pointer = cell(prefix + "%s (%s)" % (created, digest))
            stamp = cell("%s %s %s %s" % (now(), event, created, digest))
            sections["pointers"] = point_to(kept(sections), prefix, pointer)
            text, previous = capped(sections), read_state(path)
            replace_file(path, text)
            try:
                # Logged only once STATE.md is replaced; the log is only appended to, so concurrent entries stay.
                append_log([stamp])
            except BaseException:
                replace_file(path, previous)
                raise
        except BaseException:
            os.unlink(created)
            raise
    write_stdout(created + "\n" + digest + "\n")
    return 0


LOG_COMMANDS = {"received": received, "log": log}


def main(args):
    args, task = task_option(args)
    if args is None:
        print(USAGE, file=sys.stderr)
        return 1
    if args == ["show"]:
        command = None
    elif args == ["stalled"]:
        command = stalled
    elif len(args) == 2 and args[0] in LOG_COMMANDS:
        command = LOG_COMMANDS[args[0]]
    elif len(args) == 3 and args[0] == "report" and re.fullmatch(r"[1-9][0-9]*", args[2]):
        command = report
    elif len(args) == 2 and args[0] == "verdict" and NUMBER.fullmatch(args[1]):
        command = verdict
    elif (not args or args[0] not in COMMANDS or not COMMANDS[args[0]][1] <= len(args) - 1 <= COMMANDS[args[0]][2]
          or (args[0] == "set-section" and args[1] not in dict(SECTIONS))):
        print(USAGE, file=sys.stderr)
        return 1
    else:
        command = COMMANDS[args[0]][0]
    path = state_path()
    try:
        if command is None:
            return show(path)
        if command is stalled:
            return stalled(path)
        if command is report:
            return report(path, args[1], args[2])
        if command is verdict:
            return verdict(path, args[1])
        if command in LOG_COMMANDS.values():
            return command(args[1])
        # Ruling Q5: a developer starts on a planned task, so its Status is set with the row.
        if args[0] == "agent-start" and task is None and args[2].endswith(DEVELOPER_SUFFIX):
            raise Refused("%s is a %s role; start it with %s <N>" % (args[2], DEVELOPER_SUFFIX, TASK_OPTION))
        # None: wait as long as it takes, as before, so there's no timeout exit code.
        with locked(path, None):
            sections = load(path)
            log_lines = command(sections, *args[1:])
            text = capped(sections)
            # Set while the lock is held, after the row and the cap are checked, so a row that would be refused sets
            # no Status, and no other write can add the same ID before this one is written.
            if task is not None:
                set_in_progress(task)
            save(path, text, log_lines or ())
        # Said only after the write, so a failure is still reported on one line.
        if args[0] in TIME_IGNORED and len(args) - 1 == COMMANDS[args[0]][2]:
            print("state: time argument ignored", file=sys.stderr)
        return 0
    except UsageError as error:
        print("state: %s" % error, file=sys.stderr)
        return 1
    except Refused as error:
        print("Refused: %s" % error, file=sys.stderr)
        return 2
    except Failure as error:
        print("state: %s" % error, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
