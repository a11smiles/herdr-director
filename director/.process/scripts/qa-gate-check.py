"""The developer's pre-QA check of a pull request. Run through qa-gate-check:
qa-gate-check <pr number> [--no-delivery-check] [--red <red sha> -- <test-command>...]
qa-gate-check --expected-head <sha> <pr number> [--no-delivery-check]

Checks every QA gate line (definitions/qa-gate.md, G1 to G30) and definition-of-complete condition
(definitions/definition-of-complete.md, "DoC <n>") that a script can verify from git, gh and the PR body. The
repository slug and default branch come from the checkout's .process/project.json (beside this script's folder), else
from gh repo view when it has no repository; the matrix and gate ids and the tracker's finished statuses come from
project.json as on the default branch (git show origin/<default branch>:.process/project.json). Nothing else is named.
The fetch of the default branch and the head runs in a session of its own: a stop signal goes on to its process group,
which gets STOP_WAIT seconds before it's killed, so Git removes the ref locks it took (qa-gate-check.py:654–655).

- G1, G20: the body has exactly one Head: line (HEAD_LINE), the PR's head SHA in all 40 characters and the same case;
  exactly one closing keyword (CLOSING), a Refs line (REFS), a Lane: line (LANE) and a QA table. These take the forms
  delivery_check.py and set_status.py take (each pattern cites its source line).
- G16 (its checked part), G20: neither the body nor any line the PR adds holds a local absolute path (LOCAL_PATH).
- G2, G12, G13, DoC 4: the QA tables (HEADER) hold one row for every `gate` id and for each `matrix` row QA runs
  (qa_matrix_ids: all of them, or, when the matrix names streams, the rows of the streams the closed task's labels name;
  the rest of the matrix is Codex's full-matrix run on the train), each Head cell is the
  head SHA, each Result's first word (RESULT_WORD) is in RESULTS, none is FAIL or BLOCKED (HOLDS), and each EXEMPT row
  has a double-quoted ruling in its Summary or Result cell (RULING).
- DoC 9: on a PR into the default branch, the issues GitHub says the PR closes are the body's closing lines; on a PR
  based on another branch, the closing lines count instead and this is skipped.
- G18: the head merges into the default branch (git merge-tree --write-tree) and GitHub reports MERGEABLE.
- G18, DoC 8: queue-sim's replay of every open PR in creation order (queue-sim.py's simulate, loaded as a module)
  merges this PR cleanly at its full head; queue-sim failing to run is bad input.
- G19, DoC 6: the head has at least one check and a code-scanning check (SCANNING: CodeQL or Analyze), every
  code-scanning check passes (finished; skipped isn't passed), every other check passes or is skipped, no code-scanning
  alert is open and no review thread is unresolved (every page of them).
- G29, DoC 10 (its checked part): every issue blocking the closed task is closed, or has a tracker status in
  tracker.completion.finished.
- G17, G8, DoC 2 and 7: the project's delivery check (DELIVERY_CHECKS) exits 0 for the PR, given --red and the test
  command when the arguments have them. --no-delivery-check (NO_DELIVERY) leaves this out and prints DELIVERY_OFF, for
  the delivery check itself to call this script without each calling the other.
- G8: every test runner the PR adds or changes (RUNNER), and the runner of each script it changes (SCRIPT,
  tests/run_<name>.py with - as _; names read raw, git diff -z), passes at the head (a git archive of it) under each
  of INTERPRETERS: it exits 0 and prints a line starting OK. It runs with only the RUNNER_ENV variables, in a session
  of its own; a stop signal goes on to its process group, which gets STOP_WAIT seconds before it's killed. A relative
  alias to a regular file in the archive is materialized with that file's contents. An unsafe name, an unsupported
  member type, or an alias without a regular target fails G8 before extraction (qa-gate-check.py:580–613,616–643).

The lines and conditions it can't check are printed as "needs QA: ..." lines (NEEDS_QA, NEEDS_QA_COMPLETE), which
don't change the exit code. The repository comes from the checkout's project.json; every other key it reads (matrix,
gate, tracker) comes from the default branch's copy.
Exit codes: 0 every check passes; 1 one line per failed check, each starting with its gate line or condition
("G18: ...", "DoC 9: ..."); 2 bad input (bad arguments, no such PR, an unreadable or not regular project.json, a gh
or git failure, queue-sim failing to run), with one line on stderr; 128 + the signal's number when SIGINT, SIGTERM
or SIGHUP (STOP_SIGNALS) stops it, with "qa-gate-check: interrupted by <signal>" on stderr, a running runner stopped
and its temporary folder removed. The first stop sent (a kqueue's EVFILT_SIGNAL events, in the order the kill calls
were made) is the signal; later stops are ignored.
A lock file under refs/remotes/origin that was there when the run started is never removed or written: on every
exit, each one still there gets a LEFT line, just before the interrupted line or last.
"""
import contextlib
import copy
import importlib.util
import io
import itertools
import json
import os
import posixpath
import re
import runpy
import select
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
# G5: L37-L38 -> L520-L577,L585-L613,L616-L643; L39 -> L580-L613,L616-L643
# G5: L24-L25 -> L344-L393,L665; L46 -> L352,L354,L378,L380
# G5: L9-L10 -> L654-L655,L157-L169,L520-L539,L556-L566; L50-L51 -> L112,L674-L720
USAGE = "usage: qa-gate-check <pr number> [--no-delivery-check] [--red <red sha> -- <test-command>...]"
NO_DELIVERY = "--no-delivery-check"
RUNNER = re.compile(r"(\.(?:process|claude)/scripts)/tests/run_[^/]+\.py")
SCRIPT = re.compile(r"(\.(?:process|claude)/scripts)/([^/]+?)(?:\.py|\.sh)?")
# project.json's harnesses entries have no interpreter key (project.schema.json: name, adapter and stubs only), so
# every runner runs under python3.
INTERPRETERS = ("python3",)
RUNNER_TIMEOUT = 900  # seconds each runner may take
STOP_WAIT = 5  # seconds a stopped runner's process group gets to clean up before it's killed
HEADER = ["Row", "Command", "Head", "Exit", "Summary", "Result"]
RESULTS = ("PASS", "FAIL", "BLOCKED", "EXEMPT")
HOLDS = ("FAIL", "BLOCKED")  # results that hold Complete (G13, DoC 4)
RESULT_WORD = re.compile(r"[*`\s]*([A-Za-z]+)")  # a Result cell's first word; anything after it is allowed
RULING = re.compile(r"\"[^\"]+\"|“[^”]+”")  # a double-quoted ruling, in the Summary or Result cell
SHA = re.compile(r"[0-9a-fA-F]{40}")
SHORT_SHA = re.compile(r"[0-9a-fA-F]{7,39}")
# GitHub's closing keywords, as .claude/scripts/set_status.py:69 CLOSING, counted anywhere in the body as
# .claude/scripts/delivery_check.py:255 counts them.
CLOSING = re.compile(r"(?<![A-Za-z0-9_])(?a:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*"
                     r"(?:(?:(?P<repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#(?P<number>[0-9]+))"
                     r"|https?://(?:www\.)?github\.com/(?P<url_repository>[^/\s]+/[^/\s]+)"
                     r"/issues/(?P<url_number>[0-9]+))", re.IGNORECASE)
# A line's start, with an optional list bullet, before a field name: .claude/scripts/delivery_check.py:59 LINE.
LINE = r"(?m)^[ \t]*(?:[-*][ \t]+)?"
# .claude/scripts/delivery_check.py:60 HEAD, with upper-case hex also taken so that an upper-case Head is reported as
# G1 (not the head) rather than as no Head line; both refuse it.
HEAD_LINE = re.compile(LINE + r"Head:[ \t]*`?([0-9a-fA-F]{7,40})(?![0-9A-Za-z_])")
LANE = re.compile(LINE + r"Lane:[ \t]*([A-Za-z]+)")  # .claude/scripts/delivery_check.py:61 LANE
REFS = re.compile(LINE + r"Refs[ \t]+#([0-9]+)")  # .claude/scripts/delivery_check.py:62 REFS
# .claude/scripts/delivery_check.py:68 LOCAL_PATH's boundaries (not part of a relative path or a URL's host path), with
# the home and var/folders roots added beside its Users, private and tmp roots, and a Windows user folder.
LOCAL_PATH = re.compile(r"(?<![\w.])(?<![\w.]/)/(?:Users|home|private|tmp|var/folders)/|[A-Za-z]:\\Users\\")
DELIVERY_CHECKS = (".process/scripts/delivery-check", ".claude/scripts/delivery-check.sh")
DELIVERY_OFF = "G17: off (--no-delivery-check)"
RUNNER_ENV = ("PATH", "HOME", "LANG", "TMPDIR")  # the only variables a runner gets
PASSING_CHECKS = ("pass", "skipping")  # any other check; a code-scanning check (SCANNING) must be "pass"
SCANNING = re.compile(r"CodeQL|Analyze(?: \([^()]*\))?")  # a code-scanning check's whole name
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # each ends the run with one line, cleaned up
STOP_TURNS = itertools.count()  # the one interrupted() call that gets 0 takes the stop; every other call returns
LEFT = "qa-gate-check: refs/remotes/origin/%s was there before this run; left in place"  # a lock from before the run
NEEDS_QA = ("G3", "G4", "G5", "G6", "G7", "G9", "G10", "G11", "G14", "G15", "G16 (secrets and private data)",
            "G21", "G22", "G23", "G24", "G25", "G26", "G27", "G28", "G30")
NEEDS_QA_COMPLETE = ("1", "3", "5", "10 (documentation written)")
THREADS = ("query($owner:String!,$name:String!,$number:Int!,$after:String){repository(owner:$owner,name:$name){"
           "pullRequest(number:$number){reviewThreads(first:100,after:$after){nodes{isResolved}"
           "pageInfo{hasNextPage endCursor}}}}}")


class BadInput(Exception):
    """Input this script can't use: exit 2 with the message."""


class Interrupted(BaseException):
    """One of STOP_SIGNALS was sent first: exit 128 + its number with one line, after every cleanup has run."""


stop_events = None  # main()'s kqueue: one EVFILT_SIGNAL event per STOP_SIGNALS member, in the order each was sent


def interrupted(number, frame):
    """The first call (next() on STOP_TURNS is one C call, so no other handler runs inside it) blocks STOP_SIGNALS
    for the rest of the run and raises Interrupted with the stop sent first: the first event in stop_events, read once
    without waiting, else `number`. Every other call returns without raising and without reading stop_events."""
    if next(STOP_TURNS):
        return
    signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    events = stop_events.control(None, len(STOP_SIGNALS), 0) if stop_events is not None else []
    raise Interrupted(events[0].ident if events else number)


def first_line(text):
    lines = text.strip().splitlines()
    return lines[0] if lines else "no output"


def run(args, codes=(0,), raw=False):
    """Runs `args`, returning (exit code, stdout text, or bytes when `raw`, stderr text); an exit code outside `codes`
    is BadInput."""
    def start():
        done = subprocess.run(args, capture_output=True)
        return done.returncode, done.stdout, done.stderr
    return completed(args, start, codes, raw)


def completed(args, start, codes=(0,), raw=False):
    """Runs `start`, which runs `args` and returns (exit code, stdout, stderr) as bytes, and returns them as run does:
    `args` that can't be started, or an exit code outside `codes`, is BadInput."""
    try:
        code, stdout, stderr = start()
    except OSError as error:
        raise BadInput("%s can't be run: %s" % (args[0], error.strerror))
    stdout = stdout if raw else stdout.decode("utf-8", "replace")
    stderr = stderr.decode("utf-8", "replace")
    if code not in codes:
        shown = [args[0]] + args[3:5] if args[1:2] == ["-C"] else args[:4]  # never the checkout's path
        raise BadInput("%s exited %d: %s" % (" ".join(shown), code, first_line(stderr)))
    return code, stdout, stderr


def parse(text, what):
    try:
        return json.loads(text)
    except ValueError:
        raise BadInput("%s isn't JSON" % what)


def gh(*args):
    return parse(run(["gh", *args])[1], "gh %s %s" % args[:2])


def need(value, kind, what):
    if not isinstance(value, kind) or isinstance(value, bool):
        raise BadInput("%s isn't %s" % (what, {list: "a list", dict: "an object", str: "text"}[kind]))
    return value


def project_json(text, where):
    try:
        return need(json.loads(text), dict, where)
    except ValueError as error:
        raise BadInput("%s can't be read: %s" % (where, error))


def repository(root):
    """The slug and default branch: the checkout's project.json repository, else gh repo view's."""
    path = os.path.join(root, ".process", "project.json")
    try:
        # Opened without blocking (a FIFO would wait for a writer), then refused unless it's a regular file.
        with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise BadInput("%s can't be read: not a regular file" % path)
            text = f.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BadInput("%s can't be read: %s" % (path, getattr(error, "strerror", None) or error))
    project = project_json(text, path)
    scripts = os.path.dirname(os.path.realpath(__file__))
    if os.path.isfile(os.path.join(scripts, "..", "config.json")):
        sys.path.insert(0, scripts)
        from train_project import effective_project
        project = effective_project(project)
    found = project.get("repository")
    if found is None:
        found = need(gh("repo", "view", "--json", "nameWithOwner,defaultBranchRef"), dict, "gh repo view")
        branch = need(found.get("defaultBranchRef"), dict, "defaultBranchRef").get("name")
        return need(found.get("nameWithOwner"), str, "nameWithOwner"), need(branch, str, "defaultBranchRef.name")
    found = need(found, dict, "project.json repository")
    return (need(found.get("slug"), str, "repository.slug"),
            need(found.get("defaultBranch"), str, "repository.defaultBranch"))


def ids(project, key):
    return [need(need(entry, dict, "a %s entry" % key).get("id"), str, "a %s id" % key)
            for entry in need(project.get(key, []), list, key)]


def qa_matrix_ids(project, closed, slug):
    """The `matrix` ids QA must show a row for. A matrix with no `stream` field keeps every row QA's. Otherwise
    QA's rows are the ones whose `stream` the closed task's labels name (labels.stream, as "stream:<name>"); every other
    row belongs to Codex's full-matrix run on the train before it merges into the default branch, so no row is required for it, and a task with no stream label needs
    none. An extra row for a Codex-only id is allowed."""
    entries = [need(entry, dict, "a matrix entry") for entry in need(project.get("matrix", []), list, "matrix")]
    if not any("stream" in entry for entry in entries):
        return ids(project, "matrix")
    names = need((project.get("labels") or {}).get("stream", []), list, "labels.stream")
    touched = set()
    for number in closed:
        found = need(gh("api", "repos/%s/issues/%s" % (slug, number)), dict, "issue %s" % number).get("labels") or []
        for label in need(found, list, "the labels of issue %s" % number):
            name = need(label, dict, "a label").get("name")
            if name in names:
                touched.add(name.split(":", 1)[-1])
    return [need(entry.get("id"), str, "a matrix id") for entry in entries if entry.get("stream") in touched]


def finished(project):
    tracker = need(project.get("tracker") or {}, dict, "tracker")
    found = need(tracker.get("completion") or {}, dict, "tracker.completion").get("finished") or []
    return [need(name, str, "a finished status") for name in need(found, list, "tracker.completion.finished")]


def cells(line):
    """Raw GFM table cells: escaped pipes stay in content, including code spans; outer pipes are optional.
    GFM's table scanner accepts a pipe immediately after a backslash regardless of preceding backslashes.
    See https://github.github.com/gfm/#example-200. Only one outer separator is removed at each edge."""
    row = re.split(r"(?<!\\)\|", line.strip())
    if len(row) == 1:
        return None
    if row[0] == "":
        row = row[1:]
    if row[-1] == "":
        row = row[:-1]
    return [cell.strip() for cell in row]


def check_lines(text, head, approved=None):
    """G1, G16, G20: the Head, closing, Refs and Lane lines and local paths. Returns (problems, closed numbers)."""
    problems = []
    heads = HEAD_LINE.findall(text)
    if len(heads) != 1:
        problems.append("G20: the body has %d Head: lines, not 1" % len(heads))
    elif heads[0] != head and heads[0] != approved:
        problems.append("G1: Head: %s is not the PR head %s" % (heads[0], head))
    closed = [match.group("number") or match.group("url_number") for match in CLOSING.finditer(text)]
    if len(closed) != 1:
        problems.append("G20: the body has %d closing lines, not 1" % len(closed))
    if not REFS.search(text):
        problems.append("G20: the body has no Refs line")
    if not LANE.search(text):
        problems.append("G20: the body has no Lane: line")
    problems.extend("G20: body line %d names a local path" % number
                    for number, line in enumerate(text.splitlines(), 1) if LOCAL_PATH.search(line))
    return problems, closed


def check_tables(lines, head, required, approved=None):
    """G2, G12, G13, DoC 4: the QA tables' rows, Head cells and Result words."""
    problems, seen, tables, in_table = [], {}, 0, False
    for line in lines:
        row = cells(line)
        if row is None:
            in_table = False
        elif row == HEADER:
            in_table, tables = True, tables + 1
        elif in_table and not set("".join(row)) <= set("-: "):
            name = row[0].strip("`").split(" ")[0]
            seen[name] = seen.get(name, 0) + 1
            cell = row[2].strip("`") if len(row) > 2 else ""
            if cell != head and cell != approved:
                kind = "short SHA" if SHORT_SHA.fullmatch(cell) else "Head"
                problems.append("G2: row %s: %s %s is not the PR head %s" % (name, kind, cell or "(empty)", head))
            result = row[5] if len(row) > 5 else ""
            match = RESULT_WORD.match(result)
            word = match.group(1) if match else result.strip()
            if word not in RESULTS:
                problems.append("G12: row %s: Result %s isn't one of %s" % (name, word or "(empty)", ", ".join(RESULTS)))
            elif word in HOLDS:
                problems.append("G13: row %s is %s" % (name, word))
            elif word == "EXEMPT" and not RULING.search(row[4] + " " + result):
                problems.append("G13: row %s is EXEMPT without a quoted ruling" % name)
    if not tables:
        problems.append("G20: the body has no QA table (%s)" % " | ".join(HEADER))
    problems.extend("G12: no QA row for %s" % name for name in required if name not in seen)
    problems.extend("G12: row %s appears %d times" % (name, count) for name, count in seen.items() if count > 1)
    return problems


def check_added_paths(root, branch, head):
    """G16: no line the PR adds holds a local path."""
    problems, path = [], None
    for line in run(["git", "-C", root, "diff", "--unified=0", "origin/%s...%s" % (branch, head)])[1].splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and LOCAL_PATH.search(line):
            problems.append("G16: %s adds a local path" % path)
    return list(dict.fromkeys(problems))


def check_closing(pr, closed, branch):
    """DoC 9: on a PR into the default branch, GitHub's closing list matches the body's closing lines."""
    if pr.get("baseRefName") != branch:
        return []
    listed = sorted(str(need(issue, dict, "a closing issue").get("number"))
                    for issue in need(pr.get("closingIssuesReferences"), list, "closingIssuesReferences"))
    if listed == sorted(closed):
        return []
    return ["DoC 9: GitHub closes %s, but the body's closing lines name %s"
            % (", ".join("#" + n for n in listed) or "nothing", ", ".join("#" + n for n in sorted(closed)) or "nothing")]


def check_merge(root, head, branch, mergeable):
    """G18: the head merges into the default branch, and GitHub reports MERGEABLE."""
    problems = [] if mergeable == "MERGEABLE" else ["G18: GitHub reports %s, not MERGEABLE" % mergeable]
    if run(["git", "-C", root, "merge-tree", "--write-tree", "origin/" + branch, head], codes=(0, 1))[0]:
        problems.append("G18: %s doesn't merge into origin/%s without conflict" % (head, branch))
    return problems


def queue_sim():
    """queue-sim.py beside this script, loaded as a module, as merge-replay.py loads it; failing to load is BadInput."""
    try:
        spec = importlib.util.spec_from_file_location("queue_sim", os.path.join(os.path.dirname(
            os.path.abspath(__file__)), "queue-sim.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except OSError as error:
        raise BadInput("queue-sim: %s" % (error.strerror or error))
    except Exception as error:  # any other error loading the module is queue-sim failing to run
        raise BadInput("queue-sim: can't be loaded: %s" % error)
    return module


def check_queue(root, number, head):
    """G18, DoC 8: queue-sim's replay of every open PR merges this PR cleanly at its full head. For the one simulate
    call, the module's replay is wrapped to keep the full heads it replays, and its print is shadowed to keep each
    call's text as one record (nothing reaches stdout), so a conflict file's name can't pass for a PR's line.
    queue-sim's own exit value is ignored: another PR's conflict doesn't fail this one."""
    module = queue_sim()
    replayed, records = {}, []
    original = module.replay

    def recording_replay(scratch, base_name, base, prs, heads):
        replayed.update(heads)
        return original(scratch, base_name, base, prs, heads)

    def recording_print(*args, sep=" ", **kwargs):
        records.append(sep.join(map(str, args)))

    module.replay, module.print = recording_replay, recording_print
    try:
        module.simulate(root)
    except OSError as error:
        raise BadInput("queue-sim: %s" % (error.strerror or error))
    except Exception as error:  # Failure or any other error is queue-sim failing to run; interrupts go on
        raise BadInput("queue-sim: %s" % error)
    finally:
        module.replay = original
        del module.print
    lines = [record for record in records if record.startswith("#%d " % number)]
    if number not in replayed or not lines:
        why = "#%d isn't in the replay" % number
    elif replayed[number] != head:
        why = "replayed %s" % replayed[number]
    elif len(lines) == 1 and lines[0].split(" ")[2:3] == ["replay=clean"]:
        return []
    else:
        why = lines[0]
    return ["G18, DoC 8: queue-sim doesn't merge #%d cleanly at %s (%s)" % (number, head, why)]


BILLING_REFUSAL = "The job was not started because recent account payments have failed or your spending limit needs to be increased"


def billing_disabled(slug,head,names,read,*,expected_runs=None):
    """Identify failed security checks that GitHub explicitly refused to start for billing."""
    prefix = "repos/%s/" % slug
    results = {name:[] for name in names}
    seen = set()
    page = 1
    while True:
        reply = read("api",prefix+"commits/%s/check-runs?filter=latest&per_page=100&page=%d" % (head,page))
        batch = need(reply.get("check_runs"),list,"head check runs")
        for check in batch:
            run = check["id"]
            if type(run)!=int or run<1 or run in seen or check.get("head_sha")!=head:
                raise BadInput("check run inventory changed during billing verification")
            seen.add(run)
            if check.get("name") not in results or check.get("conclusion")=="success":
                continue
            name = check["name"]
            exempt = False
            issuer = (check.get("app") or {}).get("slug")
            if (check.get("status")=="completed" and check.get("conclusion")=="failure"
                    and issuer in {"github-advanced-security","github-actions"}
                    and (check.get("output") or {}).get("annotations_count")==1):
                annotations = read("api",prefix+"check-runs/%d/annotations" % run)
                if len(annotations)==1 and annotations[0].get("annotation_level")=="failure":
                    message = " ".join(str(annotations[0].get("message","")).split())
                    exempt = message in (BILLING_REFUSAL,BILLING_REFUSAL+".",
                        BILLING_REFUSAL+". Please check the 'Billing & plans' section in your settings.")
                if exempt and issuer=="github-actions":
                    job = read("api",prefix+"actions/jobs/%d" % run)
                    exempt = (job.get("id")==run and job.get("head_sha")==head and job.get("steps")==[]
                              and job.get("runner_id") in (0,None) and "runner_id" in job)
            results[name].append((run,exempt))
        if len(batch)<100:
            if len(seen)!=reply.get("total_count"):
                raise BadInput("incomplete check run inventory for billing verification")
            break
        page+=1
    return {name for name,values in results.items() if values and all(ok for _,ok in values)
            and (expected_runs is None or {run for run,_ in values}==expected_runs.get(name))}


def check_scanning(number, slug,head=None,allow_billing=False):
    """G19, DoC 6: a passing code-scanning check; other checks passing or skipped;
    no open alerts or unresolved review threads."""
    code, out, err = run(["gh", "pr", "checks", number, "--repo", slug, "--json", "name,bucket"], codes=(0, 1, 8))
    if not out.strip() and "no checks reported" in err:
        checks = []
    elif not out.strip():
        raise BadInput("gh pr checks exited %d: %s" % (code, first_line(err)))
    else:
        checks = need(parse(out, "gh pr checks"), list, "gh pr checks")
    return scanning_problems(number,slug,head,checks,allow_billing)


def scanning_problems(number,slug,head,checks,allow_billing=False,threads=True):
    problems = check_problems(checks)
    failed = {c["name"] for c in checks if SCANNING.fullmatch(str(c.get("name"))) and c.get("bucket")=="fail"}
    if allow_billing and failed:
        exempt = billing_disabled(slug,head,failed,gh)
        problems = check_problems([dict(c,bucket="pass") if c["name"] in exempt and c["bucket"]=="fail" else c for c in checks])
    problems += alert_problems(gh("api", "repos/%s/code-scanning/alerts?ref=refs/pull/%s/head&state=open" % (slug, number)))
    # A train carries its review threads to the backlog, so its check reading leaves them out.
    return problems + (thread_problems(review_threads(number, slug)) if threads else [])


def classify_checks(checks):
    """G19's check rules as (kind, bucket, text) per problem, for a list of {name, bucket}: kind is "none" (no checks at
    all), "check" (another check that isn't pass or skipping), "scanning" (a code-scanning check that isn't pass) or
    "no-scanning" (checks, but no code-scanning check); bucket is the check's, and None for "none" and "no-scanning"."""
    found = [] if checks else [("none", None, "G19: the head has no checks")]
    scanned = False
    for check in checks:
        bucket = need(check, dict, "a check").get("bucket")
        scanning = SCANNING.fullmatch(str(check.get("name")))
        scanned = scanned or bool(scanning)
        if bucket not in (("pass",) if scanning else PASSING_CHECKS):
            found.append(("scanning" if scanning else "check", bucket, "G19: check %s is %s" % (check.get("name"), bucket)))
    if checks and not scanned:
        found.append(("no-scanning", None, "G19: no code-scanning check (CodeQL or Analyze)"))
    return found


def check_problems(checks):
    """G19's check problems: no checks, a check that isn't passing, a code-scanning check that isn't pass, no
    code-scanning check."""
    return [text for _, _, text in classify_checks(checks)]


def alert_problems(alerts):
    """G19's alert problem: the open code-scanning alerts, a list, when it isn't empty."""
    count = len(need(alerts, list, "the code-scanning alerts"))
    return ["G19: %d code-scanning alerts are open" % count] if count else []


def thread_problems(threads):
    """G19's thread problem: the review threads, a list of {isResolved}, that aren't resolved, when there is one."""
    unresolved = sum(1 for node in threads if not need(node, dict, "a review thread").get("isResolved"))
    return ["G19: %d review threads are unresolved" % unresolved] if unresolved else []


def review_threads(number, slug):
    """Every review thread of the PR, read page by page until GitHub says there's no next page. Every cursor is kept,
    so a cursor given twice (A → A, or A → B → A) is refused before it is requested a second time."""
    owner, name = slug.split("/", 1)
    nodes, after, seen = [], None, set()
    while True:
        found = gh("api", "graphql", "-f", "query=" + THREADS, "-F", "owner=" + owner, "-F", "name=" + name,
                   "-F", "number=" + number, *(["-f", "after=" + after] if after is not None else []))
        try:
            threads = found["data"]["repository"]["pullRequest"]["reviewThreads"]
            nodes += need(threads["nodes"], list, "review threads")
            more, cursor = threads["pageInfo"]["hasNextPage"], threads["pageInfo"]["endCursor"]
        except (KeyError, TypeError):
            raise BadInput("gh api graphql gave no review threads")
        if more is not True:
            return nodes
        if need(cursor, str, "endCursor") in seen:  # a page asked for again could loop forever
            raise BadInput("gh api graphql gave review-thread cursor %s twice" % cursor)
        seen.add(cursor)
        after = cursor


def check_blockers(closed, slug, statuses):
    """G29, DoC 10: every issue blocking the task is closed or has a finished tracker status."""
    if len(closed) != 1:
        return []
    problems = []
    for blocker in need(gh("api", "repos/%s/issues/%s/dependencies/blocked_by" % (slug, closed[0])), list,
                        "the blocked-by list"):
        number = need(blocker, dict, "a blocker").get("number")
        if blocker.get("state") == "closed":
            continue
        items = need(gh("issue", "view", str(number), "--repo", slug, "--json", "projectItems"), dict,
                     "issue %s" % number).get("projectItems") or []
        names = [(need(item, dict, "a project item").get("status") or {}).get("name")
                 for item in need(items, list, "projectItems")]
        if not set(names) & set(statuses):
            problems.append("G29: blocker #%s is open with status %s" % (number, ", ".join(map(str, names)) or "none"))
    return problems


def check_delivery(root, number, red):
    """G17, G8, DoC 2 and 7: the project's delivery check exits 0, with the red-commit check when given."""
    for relative in DELIVERY_CHECKS:
        path = os.path.join(root, relative)
        if os.path.isfile(path):
            code = subprocess.run(["bash", path, number, *red], capture_output=True, cwd=root).returncode
            return [] if code == 0 else ["G17: %s exited %d" % (" ".join([relative, number, *red]), code)]
    return ["G17: no delivery check (%s)" % ", ".join(DELIVERY_CHECKS)]


def runners(names):
    """The runners to try: each changed runner, and the runner of each changed script, once each, in diff order."""
    found = []
    for name in names:
        if RUNNER.fullmatch(name):
            found.append(name)
        else:
            match = SCRIPT.fullmatch(name)
            if match:
                found.append("%s/tests/run_%s.py" % (match.group(1), match.group(2).replace("-", "_")))
    return list(dict.fromkeys(found))


@contextlib.contextmanager
def stops_held():
    """STOP_SIGNALS wait (blocked) until the block ends, then arrive. Yields the mask from before."""
    held = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        yield held
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)


def stoppable(args, timeout, **options):
    """Runs `args` in a session of its own and returns (exit code, stdout, stderr), as bytes. When one of STOP_SIGNALS
    arrives, its process group gets the same signal and STOP_WAIT seconds to clean up before the group is killed, and
    the Interrupted goes on; after `timeout` seconds the group is killed and TimeoutExpired goes on."""
    process = None
    try:
        # STOP_SIGNALS wait until the child is held, so the handlers below always reach it; the child itself starts
        # with the mask from before.
        with stops_held() as held:
            process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                       preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, held), **options)
        stdout, stderr = process.communicate(timeout=timeout)
    except Interrupted as stop:
        if process is not None:
            ended(process, stop.args[0])
        raise
    except subprocess.TimeoutExpired:
        ended(process, signal.SIGKILL)
        raise
    return process.returncode, stdout, stderr


def ended(process, number):
    """Sends signal `number` to the child's process group, waits up to STOP_WAIT seconds for the child, then kills
    whatever is left in the group. STOP_SIGNALS wait meanwhile, so a second one can't cut the cleanup short."""
    with stops_held():
        group(process.pid, number)
        try:
            process.communicate(timeout=STOP_WAIT)
        except subprocess.TimeoutExpired:
            # The graceful wait expired; continue below with SIGKILL and reap the child.
            pass
        group(process.pid, signal.SIGKILL)
        process.communicate()


def group(pid, number):
    """Sends signal `number` to process group `pid`, unless every process in it has ended."""
    try:
        os.killpg(pid, number)
    except ProcessLookupError:
        # The process group has already exited, so no signal is needed.
        pass
    except PermissionError:
        # On macOS a group whose processes have all exited but aren't yet reaped refuses any signal with EPERM; it
        # needs none. The group is this script's own child's session, so no other user's process can be in it.
        pass


def runs_ok(python, path):
    """Whether the runner at `path` exits 0 and prints a line starting OK under `python`, within RUNNER_TIMEOUT."""
    try:
        code, stdout, stderr = stoppable([python, "-I", "-B", path], RUNNER_TIMEOUT, cwd=os.path.dirname(path),
                                         env={name: os.environ[name] for name in RUNNER_ENV if name in os.environ})
    except (OSError, subprocess.TimeoutExpired):
        return False
    lines = (stdout + stderr).decode("utf-8", "replace").splitlines()
    return code == 0 and any(line.startswith("OK") for line in lines)

# G5: L581 -> L582-L582
def safe_archive_name(name):
    """Git archive member paths are relative and contain no parent traversal."""
    return bool(name) and not name.startswith("/") and ".." not in name.replace("\\", "/").split("/")

# G5: L586 -> L587-L594
def archive_alias(member, files):
    """An ordinary-file member at the alias name, with the target's archived bytes and mode."""
    if not member.issym() or not member.linkname or posixpath.isabs(member.linkname):
        return None
    target = posixpath.normpath(posixpath.join(posixpath.dirname(member.name), member.linkname))
    if target not in files:
        return None
    result = copy.copy(files[target])
    result.name = member.name
    return result

# G5: L598 -> L599-L613
def archive_members(tar):
    """The extraction plan and refused member names for the head's archive."""
    members = tar.getmembers()
    regular = (tarfile.REGTYPE, tarfile.AREGTYPE)
    files = {posixpath.normpath(m.name): m for m in members if m.type in regular and safe_archive_name(m.name)}
    plan, refused, seen = [], [], set()
    for member in members:
        name = posixpath.normpath(member.name)
        selected = None
        if name not in seen and safe_archive_name(member.name):
            selected = member if member.isdir() or member.type in regular else archive_alias(member, files)
        seen.add(name)
        if selected is None:
            refused.append(member.name)
        else:
            plan.append(selected)
    return plan, refused


def check_runners(root, branch, head):
    """G8: each changed runner and each changed script's runner passes at the head under each interpreter."""
    # -z: NUL-separated raw names; without it git C-quotes a name that isn't plain ASCII.
    listed = run(["git", "-C", root, "diff", "--name-only", "-z", "origin/%s...%s" % (branch, head)], raw=True)[1]
    names = runners([os.fsdecode(name) for name in listed.split(b"\0") if name])
    if not names:
        return []
    tree = None
    try:
        with stops_held():  # until the folder's name is held, so the finally below always removes it
            tree = tempfile.mkdtemp(prefix="qa-gate-check-")
        archive = run(["git", "-C", root, "archive", "--format=tar", head], raw=True)[1]
        try:
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                members, refused = archive_members(tar)
                if refused:
                    return ["G8: the archive of %s holds an unsafe member %s" % (head, name) for name in refused]
                # Python 3.12 and later (and some patch releases before) also filter each member themselves.
                tar.extractall(tree, members=members, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        except (tarfile.TarError, OSError) as error:
            raise BadInput("git archive of %s can't be unpacked: %s" % (head, error))
        return ["G8: runner %s failed on %s" % (name, python) for name in names
                if os.path.isfile(os.path.join(tree, name))  # a deleted runner or a script without one
                for python in INTERPRETERS if not runs_ok(python, os.path.join(tree, name))]
    finally:
        if tree is not None:
            with stops_held():  # until the folder is gone, so an interrupt can't stop the removal partway
                shutil.rmtree(tree, True)


def narrow_verified(slug, branch, number, head, named):
    """Whether the project's signed journal records `head` of PR #`number` as a narrow correction of `named`
    (pr-metadata's signed_narrow: the same proof the hosted metadata check uses)."""
    tools = runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "pr-metadata.py"))
    try:
        return tools["signed_narrow"](slug, branch, int(number), head, named)
    except Exception as error:  # pr-metadata's own Failure: GitHub did not serve the journal, which is not a missing record
        if type(error).__name__ != "Failure":
            raise
        raise BadInput("the signed journal could not be read: %s" % error)


def approved_head(root, head, slug=None, branch="main", number=0):
    """The head whose QA rows the process names for this PR head (PROCESS_QA_APPROVED_HEAD), or None. The process sets it
    only for a head that carries its sealed narrow-correction record (narrow_correction.base_for); the rows of that head
    count for this one only when it is a full SHA that is an ancestor of the PR head."""
    named = os.environ.get("PROCESS_QA_APPROVED_HEAD")
    if not named or named == head:
        return None
    if not SHA.fullmatch(named):
        raise BadInput("PROCESS_QA_APPROVED_HEAD is not a full SHA")
    if subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", named, head], capture_output=True).returncode:
        raise BadInput("PROCESS_QA_APPROVED_HEAD is not an ancestor of the PR head")
    if not (slug and narrow_verified(slug, branch, number, head, named)):
        # The variable and ancestry are not proof: whoever can set the first and name an ancestor would otherwise
        # have the rows of an old head accepted for new code.
        raise BadInput("PROCESS_QA_APPROVED_HEAD names a head the signed journal does not record as approved for this PR head")
    return named


def check(number, red, root, delivery=True, expected=None):
    slug, branch = repository(root)
    pr = need(gh("pr", "view", number, "--repo", slug, "--json",
                 "headRefOid,body,mergeable,baseRefName,closingIssuesReferences"), dict, "gh pr view")
    head = pr.get("headRefOid")
    if not isinstance(head, str) or not SHA.fullmatch(head):
        raise BadInput("gh pr view gave no head SHA")
    if expected is not None and head != expected:
        raise BadInput("PR #%s expected head %s, observed %s" % (number,expected,head))
    # In a session of its own, so a stop signal reaches the fetch and Git removes the ref locks it took.
    fetch = ["git", "-C", root, "fetch", "--quiet", "origin", branch, head]
    completed(fetch, lambda: stoppable(fetch, None))
    project = project_json(run(["git", "-C", root, "show", "origin/%s:.process/project.json" % branch])[1],
                           "origin/%s:.process/project.json" % branch)
    text = need(pr.get("body"), str, "the PR body")
    lines = text.splitlines()
    approved = approved_head(root, head, slug, branch, number)
    problems, closed = check_lines(text, head, approved)
    problems += check_added_paths(root, branch, head)
    problems += check_tables(lines, head, qa_matrix_ids(project, closed, slug) + ids(project, "gate"), approved)
    problems += check_closing(pr, closed, branch)
    problems += check_merge(root, head, branch, pr.get("mergeable"))
    problems += check_queue(root, int(number), head)
    problems += check_scanning(number,slug,head,project.get("codeScanningBillingException") is True)
    problems += check_blockers(closed, slug, finished(project))
    if delivery:
        problems += check_delivery(root, number, red)
    problems += check_runners(root, branch, head)
    if expected is not None:
        latest = need(gh("pr","view",number,"--repo",slug,"--json","headRefOid,body"),dict,"gh pr view")
        if latest.get("headRefOid") != expected or latest.get("body") != text:
            raise BadInput("PR #%s head or body changed during the QA gate check" % number)
    return head, problems


def earlier_locks(root):
    """The remote-tracking refs folder (git rev-parse --git-path, so a worktree's common folder) and the names of the
    lock files below it, relative to it; nothing is opened or written."""
    found = run(["git", "-C", root, "rev-parse", "--git-path", "refs/remotes/origin"])[1].strip()
    folder = os.path.join(root, found)  # relative to the checkout unless absolute
    return folder, [os.path.relpath(os.path.join(base, name), folder) for base, _, names in os.walk(folder)
                    for name in names if name.endswith(".lock") and os.path.lexists(os.path.join(base, name))]


def report_left(folder, names):
    """One LEFT line on stderr for each lock of `names` still in `folder`; the gate never removes or writes one."""
    for name in names:
        if os.path.lexists(os.path.join(folder, name)):
            print(LEFT % name, file=sys.stderr)


def bad(error):
    print("qa-gate-check: %s" % error, file=sys.stderr)
    return 2


def main(argv):
    global stop_events
    # A kill activates its EVFILT_SIGNAL event before it returns, and a kqueue returns events in activation order, so
    # the events give the order the stops were sent, whatever order they're delivered or handled in. The kqueue
    # isn't inherited by a runner.
    if hasattr(select, "kqueue"):
        stop_events = select.kqueue()
        stop_events.control([select.kevent(number, select.KQ_FILTER_SIGNAL, select.KQ_EV_ADD)
                             for number in STOP_SIGNALS], 0)
    for number in STOP_SIGNALS:
        signal.signal(number, interrupted)
    scripts = os.path.dirname(os.path.realpath(__file__))
    root = os.path.dirname(os.path.dirname(scripts))
    if os.path.basename(os.path.dirname(scripts)) != ".process" or os.path.isfile(os.path.join(scripts, "..", "release-manifest.json")):
        sys.path.insert(0,scripts)
        from train_project import project_file
        try:
            root = os.path.dirname(os.path.dirname(project_file(scripts)))
        except ValueError as error:
            return bad(error)
    folder, earlier = root, []
    try:
        try:
            with stops_held():  # until the list is taken, so every exit below reports what it holds
                folder, earlier = earlier_locks(root)
            return checked(argv, root)
        finally:
            with stops_held():  # until the report is printed, so a second signal can't cut it short
                report_left(folder, earlier)
    except BadInput as error:
        return bad(error)
    except Interrupted as stop:
        print("qa-gate-check: interrupted by %s" % signal.Signals(stop.args[0]).name, file=sys.stderr)
        return 128 + stop.args[0]


def checked(argv, root):
    expected = None
    if argv[:1] == ["--expected-head"]:
        if len(argv) < 3 or not SHA.fullmatch(argv[1]):
            return bad(BadInput("--expected-head requires a full SHA and PR number"))
        expected, argv = argv[1], argv[2:]
    delivery = argv[1:2] != [NO_DELIVERY]
    red = argv[1 if delivery else 2:]
    if not argv or not re.fullmatch(r"[0-9]{1,9}", argv[0]) or (red and (
            len(red) < 4 or red[0] != "--red" or not SHORT_SHA.fullmatch(red[1]) and not SHA.fullmatch(red[1])
            or red[2] != "--")):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        head, problems = check(argv[0], red, root, delivery, expected)
    except BadInput as error:
        return bad(error)
    for problem in problems:
        print(problem)
    if not problems:
        print("PR #%s: every scripted gate line passes at %s" % (argv[0], head))
    if not delivery:
        print(DELIVERY_OFF)
    print("needs QA: " + ", ".join(NEEDS_QA))
    print("needs QA (definition of complete): " + ", ".join(NEEDS_QA_COMPLETE))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
