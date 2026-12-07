"""Run one of Codex's slowest full matrix rows as workers inside its one matrix row, and check that every test ran
exactly once across them (#2105). Run through suite-split, from the train checkout's root:

suite-split run --row <id> --record <file> [--offsets <n,...>]
suite-split check --row <id> --before <manifest> --worker <manifest>...
suite-split check --row <id> --list

Which rows split is data: codex.splitRows of the checkout's .process/project.json, an object of matrix ids, each with
how that row splits:

- a dotnet row with no keys: its class terms are the terms of its own --filter (each FullyQualifiedName~<class>.,
  joined by |), which list every test it runs;
- a dotnet row with "classes": FullyQualifiedName~<class>. for each fully qualified class name listed; the last worker
  runs every other test of the row, FullyQualifiedName!~<class>. for each class the other workers take, joined by &,
  so a class added later still runs, in that worker;
- a row with "build", "runner", "shard", "together", "servers" and "manifest": its build once, then worker k runs
  <runner> --project=<shard> --shard=k/n with servers.shard in its environment, and worker 1 then runs <runner>
  --project=<together> with servers.together; each run's report goes to the file the variable "manifest" names.

parts() gives a split's build and its workers as argument lists, never through a shell. n is row-runner's heavy_cap(),
at most one worker per class term. Class terms are dealt in order, term i to worker i mod n, so each class, and every
test in it, is in one worker. whole() gives a split row run unsplit with only its manifest added (row-runner run
--whole). admits() is what the project's heavy-run hook asks: whether a command is exactly one of those.

run runs the build, then the n workers at once, each its own process inside the row, each through the heavy-run
wrapper (heavyRuns.wrapper) so each holds its own slot, and each step timed by row-timing into
<id>.workers.jsonl beside the record, its output in <id>.<label>.log (labels build, w1..wn and, for a "together" run,
dev). A SQL row's (matrixFixture.rows) build runs as WRAPPER <build>, and each worker on row-runner's SQL row chain
with its own lease: WRAPPER TEST_ENVIRONMENT train --task <id>-w<k> ROW_RUNNER on-fixture --in-place -- ROW_TIMING
... -- WRAPPER <worker k> (row-runner's fixture_step: the worker keeps the checkout's build and gets its fixture's
variables through qa-matrix.py:658–671, suite-split.py:277–302); a
worker refused with LEASE_REFUSED and no record line hasn't run and starts again after RETRY seconds, so it runs
once. Any other split row runs its build and each step as ROW_TIMING ... -- WRAPPER --pool codex --port-offset <o>
<step>, worker k on the k-th of --offsets, the build on the first. The artifacts (TRX folders, reports) go to
ARTIFACTS/<the record's folder name> under the checkout, a relative folder the heavy-run wrapper admits.
<id>.workers.json beside the record holds each step's command, exit, summary (its log's last non-empty line) and
result (row-runner's result_for). stdout: one line per worker, "w<k>: <result> <summaries>", then the last line
"suite-split: <n> workers, <p> passed, <f> failed, <b> blocked". A build that doesn't pass runs no worker; the last
line is then "suite-split: build <result> (exit <code>), no worker run".

check compares what ran: coverage() passes only when every identity occurs once in the manifest before the split,
once across all the workers' manifests together, and the two sets are equal; otherwise it prints an ambiguous:,
repeated:, missing: or extra: line for each fault. A dotnet row's manifests are TRX files (or folders of them): one
identity per UnitTestResult not NotExecuted, its testId (testName is only printed). Any other row's are its runner's
JSON reports: one identity per result not skipped, the project name and the spec's id. --list compares
<runner> --list unsplit with each worker step's --list, one identity per "[project] › file:line:col › title" line;
it starts no server and runs no test.

Exit codes: run, 0 when the build and every worker passed, else 1; check, 0 when every test ran exactly once, 1 for
a mismatch; both 2, with one line on stderr and nothing run, for a bad argument (USAGE), a row not in
codex.splitRows, a project.json that can't be read, a record folder that isn't one, or a manifest that can't be read.
"""
import json
import os
import re
import runpy
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree
# G5: L26,L28-L30,L33 -> L277-L302,L321-L352 row-runner.py:L166-L169 qa-matrix.py:L658-L671; L31 -> L277-L302,L321-L352 row-runner.py:L166-L169 qa-matrix.py:L658-L671 L277-L302
USAGE = ("usage: suite-split run --row <id> --record <file> [--offsets <n,...>] | suite-split check --row <id> "
         "(--before <manifest> --worker <manifest>... | --list)")
HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT = os.path.join(".process", "project.json")
ARTIFACTS = ".row-manifests"  # under the checkout: the TRX folders and reports of every split and --whole run
PART = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_.-]*")  # one plain part of a relative folder
TRX = "{http://microsoft.com/schemas/VisualStudio/TeamTest/2010}"
INCLUDE, EXCLUDE = "FullyQualifiedName~%s.", "FullyQualifiedName!~%s."
LISTED = re.compile(r"\s*(\[[^\]]+\] › .+?)\s*")
MOST = 12  # at most one worker per reviewer-band offset (row-runner's REVIEWER_BAND)
POLL = 0.05
RUNNER = None


class Refusal(Exception):
    """A bad argument, row, project or manifest: one line on stderr, exit 2, nothing run."""


def runner():
    """row-runner.py beside this script, loaded once, never copied."""
    global RUNNER
    if RUNNER is None:
        RUNNER = runpy.run_path(os.path.join(HERE, "row-runner.py"), run_name="row_runner")
    return RUNNER


def split_rows(project):
    found = (project.get("codex") or {}).get("splitRows") or {}
    if not isinstance(found, dict):
        raise Refusal("suite-split: codex.splitRows must be an object of matrix ids")
    return found


def entry_of(project, row):
    """(the row's codex.splitRows entry, its matrix entry); a Refusal for a row that doesn't split."""
    found = [entry for entry in project.get("matrix") or () if isinstance(entry, dict) and entry.get("id") == row]
    if row not in split_rows(project) or len(found) != 1:
        raise Refusal("suite-split: %s is not a matrix row in codex.splitRows" % row)
    return split_rows(project)[row], found[0]


def step(label, argv, environment=None):
    return {"label": label, "argv": list(argv), "environment": dict(environment or {})}


def unfiltered(command):
    """The row's command without its --filter and value."""
    command = list(command)
    if "--filter" in command:
        at = command.index("--filter")
        del command[at:at + 2]
    return command


def deal(terms, n):
    """terms dealt in order, term i to share i mod n."""
    return [terms[k::n] for k in range(n)]

# G5: L122-L123 -> L124-L128
def class_filters(names, n):
    """The --filter of each worker of a split with "classes": the classes dealt to all but the last worker, and the
    last worker every test the others don't take (None when they take none)."""
    names = list(names)
    shares = deal(names, max(1, min(n, len(names) + 1)))
    taken = [name for share in shares[:-1] for name in share]
    return (["|".join(INCLUDE % name for name in share) for share in shares[:-1]]
            + ["&".join(EXCLUDE % name for name in taken) or None])

# G5: L132-L133 -> L134-L135
def term_filters(command, n):
    """The --filter of each worker of a split with no keys: the terms of the row's own --filter, dealt to at most one
    worker per term."""
    terms = command[command.index("--filter") + 1].split("|")
    return ["|".join(share) for share in deal(terms, max(1, min(n, len(terms))))]


def filters(split, command, n):
    """The --filter of each of the dotnet split's workers (None: no filter)."""
    if "classes" in split:
        names = split["classes"]
        if "namespace" in split:
            names = [split["namespace"] + "." + name for name in names]
        return class_filters(names, n)
    return term_filters(command, n)


def manifest(split, checkout, folder, row, name):
    return {split["manifest"]: os.path.join(os.path.realpath(checkout), folder, "%s.%s.json" % (row, name))}

# G5: L150 -> L151-L157
def runner_parts(split, row, n, folder, checkout):
    """(build, workers) of a split with a runner: its build, n shards and, in worker 1, the together run."""
    runner_words, servers = list(split["runner"]), split["servers"]
    workers = [[step("w%d" % k, runner_words + ["--project=" + split["shard"], "--shard=%d/%d" % (k, n)],
                     dict(servers["shard"], **manifest(split, checkout, folder, row, "w%d" % k)))]
               for k in range(1, n + 1)]
    workers[0].append(step("dev", runner_words + ["--project=" + split["together"]],
                           dict(servers["together"], **manifest(split, checkout, folder, row, "dev"))))
    return step("build", split["build"]), workers

# G5: L161-L162 -> L163-L173 L68-L68
def dotnet_parts(split, entry, row, n, folder):
    """(build, workers) of a dotnet split: one build of the row's target, then one filtered --no-build test run per
    worker, its TRX in its own folder."""
    command = unfiltered(entry["command"])
    shares = filters(split, entry["command"], n)
    if "paired" in split:
        exclude = "FullyQualifiedName!=" + split["paired"]["test"]
        shares = ["(%s)&%s" % (text, exclude) if text else exclude for text in shares]
    workers = [[step("w%d" % k, command + ["--no-build"] + (["--filter", text] if text else [])
                     + ["--logger", "trx", "--results-directory", "%s/%s.w%d" % (folder, row, k)])]
               for k, text in enumerate(shares, 1)]
    if "paired" in split:
        workers[-1].append(step("pair", ["bash", split["paired"]["driver"]]))
    return step("build", ["dotnet", "build"] + command[2:]), workers


def parts(project, row, n, folder, checkout="."):
    """(build, workers) for `row` split n ways: build a step, workers one list of steps per worker, each step
    {"label", "argv", "environment"}; `folder` the run's artifact folder, relative to `checkout`."""
    split, entry = entry_of(project, row)
    if "runner" in split:
        return runner_parts(split, row, n, folder, checkout)
    return dotnet_parts(split, entry, row, n, folder)


def whole(project, row, folder, checkout="."):
    """(command, environment additions): the split row run unsplit, as the matrix gives it, with its manifest added."""
    split, entry = entry_of(project, row)
    if "paired" in split:
        return ["bash", split["paired"]["driver"]], {}
    if "runner" in split:
        return list(entry["command"]), manifest(split, checkout, folder, row, "whole")
    return list(entry["command"]) + ["--logger", "trx", "--results-directory", "%s/%s.whole" % (folder, row)], {}


def relative(folder):
    """Whether `folder` is a relative path of plain parts, none of them . or .."""
    return bool(folder) and all(PART.fullmatch(part) and part not in (".", "..") for part in folder.split("/"))

# G5: L212 -> L213-L214 L200-L219
def admits(project, command):
    """Whether `command` is exactly a build, a worker step or a --whole command of a codex.splitRows row, for n from 1
    to MOST, its artifact folder relative() (the folder its --results-directory names, else ARTIFACTS)."""
    command = list(command)
    folders = {os.path.dirname(command[at + 1]) for at, word in enumerate(command[:-1])
               if word == "--results-directory"} or {ARTIFACTS}
    if len(folders) != 1 or not relative(next(iter(folders))):
        return False
    folder = folders.pop()
    for row in split_rows(project):
        paired = split_rows(project)[row].get("paired")
        if paired and command == ["bash", paired["driver"]]:
            continue  # only the project's fixed admission can authorize a paired driver
        if command == whole(project, row, folder)[0]:
            return True
        for n in range(1, MOST + 1):
            build, workers = parts(project, row, n, folder)
            if command == build["argv"] or any(command == each["argv"] for worker in workers for each in worker):
                return True
    return False


def artifact_folder(record):
    """ARTIFACTS joined with the record's folder name: one folder per run, relative to the checkout."""
    name = os.path.basename(os.path.dirname(os.path.abspath(record)))
    if not relative(name):
        raise Refusal("suite-split: the record's folder name must be one plain part")
    return ARTIFACTS + "/" + name


def read_project(checkout):
    try:
        with open(os.path.join(checkout, PROJECT), encoding="utf-8") as f:
            project = json.load(f)
        resolver = os.path.join(HERE, "heavy_wrapper.py")
        if os.path.isfile(resolver):
            return runpy.run_path(resolver)["project_with_wrapper"](project, resolve_matrix=True)
        return project
    except (OSError, ValueError):
        raise Refusal("suite-split: %s can't be read" % PROJECT)


def worker_result(results):
    """PASS when every step passed, FAIL when any failed, else BLOCKED."""
    found = [each["result"] for each in results]
    return "PASS" if all(r == "PASS" for r in found) else "FAIL" if "FAIL" in found else "BLOCKED"

# G5: L245 -> L246-L248
def run_record(record):
    """The record's absolute path; a Refusal unless it is a .jsonl file in a folder that exists."""
    if not record.endswith(".jsonl") or not os.path.isdir(os.path.dirname(os.path.abspath(record))):
        raise Refusal("suite-split: the record must be a .jsonl file in a folder that exists")
    return os.path.abspath(record)

# G5: L252-L253 -> L254-L264 L371-L381
def prepare(row, record, offsets, environ):
    """The run's context: its checkout, record, kit, whether the row is SQL, its build and workers, n from heavy_cap;
    a Refusal for a row that doesn't split, a bad record or too few offsets; its artifact folder made."""
    checkout = os.path.realpath(os.getcwd())
    project = read_project(checkout)
    entry_of(project, row)
    absolute, folder, kit = run_record(record), artifact_folder(record), runner()
    sql = row in ((project.get("matrixFixture") or {}).get("rows") or ())
    build, workers = parts(project, row, kit["heavy_cap"](project, environ), folder, checkout)
    if not sql and (offsets is None or len(offsets) < len(workers)):
        raise Refusal("suite-split: %s needs %d reviewer-band offsets (--offsets)" % (row, len(workers)))
    os.makedirs(os.path.join(checkout, folder), mode=0o700, exist_ok=True)
    return {"row": row, "checkout": checkout, "record": absolute, "kit": kit, "sql": sql, "environ": environ,
            "build": build, "workers": workers, "wrapper": project["heavyRuns"]["wrapper"],
            "supervisor": kit["fixture_supervisor"](project),
            "checkoutSqlRowTools": (project.get("codex") or {}).get("checkoutSqlRowTools") is True}

# G5: L268 -> L269-L269
def beside(context, name):
    """`name` in the record's folder."""
    return os.path.join(os.path.dirname(context["record"]), name)

# G5: L273 -> L274-L274 L104-L104
def step_name(context, each):
    """The step's row-timing id: <row>-<label>."""
    return "%s-%s" % (context["row"], each["label"])

# G5: L278-L279 -> L280-L295 row-runner.py:L191-L204 qa-matrix.py:L658-L671
def launch_step(context, each, offset, chained):
    """Chained steps use the round's clone for the pair and keep the checkout for other workers.
    The SQL build uses the heavy wrapper. Other steps use the wrapper's codex pool and assigned offset."""
    checkout, kit, row = context["checkout"], context["kit"], context["row"]
    path = lambda name: os.path.join(checkout, name)
    wrapper = path(context["wrapper"])
    checkout_tools = chained and context.get("checkoutSqlRowTools",False)
    timing = [kit["sql_tool"](checkout,kit["ROW_TIMING"],checkout_tools), "run", "--record", beside(context, row + ".workers.jsonl"), "--output",
              beside(context, "%s.%s.log" % (row, each["label"])), "--row", step_name(context, each), "--"]
    if chained:
        argv = ([wrapper, path(context["supervisor"]), "train", "--task", step_name(context, each)]
                + kit["fixture_step"](checkout, each["label"] != "pair", checkout_tools) + timing + [wrapper] + each["argv"])
    elif context["sql"]:
        argv = timing + [wrapper] + each["argv"]
    else:
        argv = timing + [wrapper, "--pool", "codex", "--port-offset", str(offset)] + each["argv"]
    with open(beside(context, "%s.%s.err" % (row, each["label"])), "wb") as err:
        process = subprocess.Popen(argv, cwd=checkout, env=dict(context["environ"], **each["environment"]),
                                   stdout=subprocess.DEVNULL, stderr=err)
    return argv, process

# G5: L299-L300 -> L301-L301
def lease_refused(kit, code, line):
    """Whether a step that exited `code` with the record `line` (None: none) had its lease refused: test-environment's
    LEASE_REFUSED (every pool held) and no record line, so it never ran."""
    return code == kit["LEASE_REFUSED"] and line is None

# G5: L305 -> L306-L318 L104-L104
def step_outcome(context, each, argv, code):
    """The step's result, or None when a SQL worker's lease was refused before it ran."""
    kit, sql, name = context["kit"], context["sql"], step_name(context, each)
    line = kit["record_line"](beside(context, context["row"] + ".workers.jsonl"), name)
    if sql and each["label"] != "build" and lease_refused(kit, code, line):
        return None
    summary = kit["last_line"](beside(context, "%s.%s.log" % (context["row"], each["label"])))
    stand = kit["Row"](0, {"id": name, "command": each["argv"], "heavy": True}, sql)
    result = kit["result_for"](stand, code, line, summary)
    head = context["environ"].get("PROCESS_MATRIX_HEAD")
    if head is not None and not kit["at_head"](context["checkout"], head):
        result = "BLOCKED"
        summary = "suite-split: could not verify the checkout at " + head
    return {"label": each["label"], "command": argv, "exit": None if line is None else line.get("exit"),
            "outerExit": code, "summary": summary, "result": result}

# G5: L322-L323 -> L324-L340
def advance(context, state, clock):
    """Moves one worker on by one poll: starts its next step when it is due, or takes the outcome of the one that
    ended, a refused one due again RETRY seconds later."""
    if state["at"] >= len(state["steps"]):
        return
    each = state["steps"][state["at"]]
    if state["process"] is None:
        if clock() >= state["after"]:
            state["process"] = launch_step(context, each, state["offset"], context["sql"])
        return
    argv, process = state["process"]
    code = process.poll()
    if code is None:
        return
    state["process"], found = None, step_outcome(context, each, argv, code)
    if found is None:
        state["after"] = clock() + context["kit"]["RETRY"]
        return
    state["results"].append(found)
    state["at"] += 1

# G5: L344 -> L345-L351
def run_workers(context, offsets, clock, sleep):
    """Every worker's state once all of them ran their steps, all the workers at once, worker k on the k-th offset."""
    states = [{"steps": steps, "at": 0, "process": None, "after": 0.0, "results": [],
               "offset": offsets[k] if offsets else None} for k, steps in enumerate(context["workers"])]
    while any(state["at"] < len(state["steps"]) for state in states):
        for state in states:
            advance(context, state, clock)
        sleep(POLL)
    return states

# G5: L355-L356 -> L357-L366
def summarize(context, report, states):
    """Prints each worker's line and the last line, writes <row>.workers.json, and returns 0 only when every worker
    passed, else 1."""
    counts = {"PASS": 0, "FAIL": 0, "BLOCKED": 0}
    for k, state in enumerate(states, 1):
        result = worker_result(state["results"])
        counts[result] += 1
        report["workers"].append({"worker": k, "result": result, "steps": state["results"]})
        print("w%d: %s %s" % (k, result, "; ".join(each["summary"] for each in state["results"])))
    write_report(beside(context, context["row"] + ".workers.json"), report)
    print("suite-split: %d workers, %d passed, %d failed, %d blocked" % (len(states), counts["PASS"], counts["FAIL"],
                                                                       counts["BLOCKED"]))
    return 0 if counts["PASS"] == len(states) else 1

# G5: L370 -> L371-L381
def run(row, record, offsets, environ=None, clock=time.monotonic, sleep=time.sleep):
    """run's exit code: the build, and only when it passed, every worker."""
    environ = os.environ if environ is None else environ
    context = prepare(row, record, offsets, environ)
    build = context["build"]
    argv, process = launch_step(context, build, offsets[0] if offsets else None, False)
    built = step_outcome(context, build, argv, process.wait())
    report = {"build": built, "workers": []}
    if built["result"] != "PASS":
        write_report(beside(context, row + ".workers.json"), report)
        print("suite-split: build %s (exit %s), no worker run" % (built["result"], built["outerExit"]))
        return 1
    return summarize(context, report, run_workers(context, offsets, clock, sleep))


def write_report(path, report):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)

# G5: L390 -> L391-L395
def counted(items, names):
    """{identity: how many times it occurs} of (identity, name) items; each identity's first name goes into `names`."""
    found = {}
    for identity, name in items:
        found[identity] = found.get(identity, 0) + 1
        names.setdefault(identity, name)
    return found

# G5: L399 -> L400-L401
def over_counted(counts, names, kind, where):
    """A "<kind>: <name> (<identity>) <n> times <where>" line for each identity counted more than once, by identity."""
    return ["%s: %s (%s) %d times %s" % (kind, names[key], key, count, where)
            for key, count in sorted(counts.items()) if count > 1]

# G5: L405 -> L406-L406
def unmatched(keys, names, kind):
    """A "<kind>: <name> (<identity>)" line for each identity of `keys`, by identity."""
    return ["%s: %s (%s)" % (kind, names[key], key) for key in sorted(keys)]


def coverage(before, workers):
    """The fault lines for `before` (a list of (identity, name)) against `workers` (one such list per worker); []
    only when every identity is once in before, once across the workers together, and the two sets are equal."""
    names = {}
    first, after = counted(before, names), counted([item for worker in workers for item in worker], names)
    return (over_counted(first, names, "ambiguous", "before the split")
            + over_counted(after, names, "repeated", "across the workers")
            + unmatched(set(first) - set(after), names, "missing") + unmatched(set(after) - set(first), names, "extra"))

# G5: L420 -> L421-L425 L68-L68
def trx_files(path):
    """[path] for a TRX file, else every .trx under the folder `path`, sorted; a Refusal when there is none."""
    files = [path] if os.path.isfile(path) else sorted(
        os.path.join(folder, name) for folder, _, names in os.walk(path) for name in names if name.endswith(".trx"))
    if not files:
        raise Refusal("suite-split: no TRX file at %s" % path)
    return files

# G5: L429 -> L430-L433 L68-L68
def trx_results(name):
    """The UnitTestResult elements of the TRX file `name`, or a Refusal when it can't be read as TRX."""
    try:
        return list(ElementTree.parse(name).iter(TRX + "UnitTestResult"))
    except (OSError, ElementTree.ParseError):
        raise Refusal("suite-split: %s can't be read as TRX" % name)

# G5: L437 -> L438-L444
def executed(results, name):
    """(testId, testName) of each result that isn't NotExecuted; a Refusal for one with no testId."""
    found = []
    for result in results:
        if result.get("outcome") != "NotExecuted":
            if not result.get("testId"):
                raise Refusal("suite-split: %s has a result with no testId" % name)
            found.append((result.get("testId"), result.get("testName")))
    return found

# G5: L448 -> L449-L449 L68-L68
def read_trx(path):
    """(testId, testName) of each executed UnitTestResult in the TRX file `path`, or in every .trx under the folder."""
    return [item for name in trx_files(path) for item in executed(trx_results(name), name)]

# G5: L453-L454 -> L455-L462
def report_results(suite, titles, found):
    """Appends to `found` (project and spec id, display name) of each result not skipped in `suite` and the suites
    inside it, `titles` the titles of the suites around it."""
    for spec in suite.get("specs") or ():
        for test in spec.get("tests") or ():
            for result in test.get("results") or ():
                if result.get("status") != "skipped":
                    found.append(("%s %s" % (test["projectName"], spec["id"]), "[%s] › %s › %s" % (
                        test["projectName"], spec.get("file"), " › ".join(titles + [spec["title"]]))))
    for child in suite.get("suites") or ():
        report_results(child, titles + [child.get("title", "")], found)


def read_report(path):
    """(project and spec id, display name) of each result not skipped in the JSON report `path`."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        found = []
        for suite in data["suites"]:
            report_results(suite, [], found)
        return found
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Refusal("suite-split: %s can't be read as a JSON report" % path)


def read_list(text):
    """(line, line) of each "[project] › file:line:col › title" line of <runner> --list output."""
    return [(match.group(1), match.group(1)) for match in map(LISTED.fullmatch, text.splitlines()) if match]

# G5: L484 -> L485-L489
def listed(argv, checkout, environ):
    """read_list of `argv --list` run in the checkout; a Refusal when it exits other than 0."""
    found = subprocess.run(argv + ["--list"], cwd=checkout, env=environ, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True)
    if found.returncode != 0:
        raise Refusal("suite-split: %s --list exited %d" % (" ".join(argv), found.returncode))
    return read_list(found.stdout)

# G5: L493 -> L494-L498 L82-L85 L104-L104
def listed_shares(project, row, split, checkout, environ):
    """(the runner's --list unsplit, each worker step's --list) of a split with a runner; a Refusal for any other."""
    if "runner" not in split:
        raise Refusal("suite-split: --list is for a row with a runner")
    _, steps = parts(project, row, runner()["heavy_cap"](project, environ), ARTIFACTS, checkout)
    first = listed(list(split["runner"]), checkout, environ)
    return first, [listed(each["argv"], checkout, environ) for worker in steps for each in worker]

# G5: L502-L503 -> L504-L505 L68-L68
def manifest_shares(split, before, workers):
    """(the manifest before the split, each worker's manifest), read as JSON reports for a split with a runner, else
    as TRX."""
    reader = read_report if "runner" in split else read_trx
    return reader(before), [reader(path) for path in workers]

# G5: L509 -> L510-L516 L412-L416
def verdict(row, first, shares):
    """Prints coverage's fault lines and returns 1, or prints the pass line and returns 0 when there is none."""
    faults = coverage(first, shares)
    for line in faults:
        print(line)
    if faults:
        return 1
    print("suite-split: %s: %d tests, each run exactly once across %d workers" % (row, len(first), len(shares)))
    return 0

# G5: L520 -> L521-L527
def check(row, before, workers, use_list, environ=None):
    """check's exit code for `row`: its listed or manifest shares, compared by verdict."""
    environ = os.environ if environ is None else environ
    checkout = os.path.realpath(os.getcwd())
    project = read_project(checkout)
    split, _ = entry_of(project, row)
    first, shares = (listed_shares(project, row, split, checkout, environ) if use_list
                     else manifest_shares(split, before, workers))
    return verdict(row, first, shares)


def offsets_of(text):
    band = runner()["REVIEWER_BAND"]
    try:
        found = [int(part) for part in text.split(",")]
    except ValueError:
        raise Refusal(USAGE)
    if not found or len(set(found)) != len(found) or any(offset not in band for offset in found):
        raise Refusal("suite-split: --offsets must be distinct reviewer-band offsets")
    return found

# G5: L542 -> L543-L545 L62-L63 L371-L381
def run_command(row, rest):
    """run's exit code for `--record <file> [--offsets <n,...>]`; a Refusal (USAGE) for any other form."""
    if rest[:1] != ["--record"] or len(rest) not in (2, 4) or (len(rest) == 4 and rest[2] != "--offsets"):
        raise Refusal(USAGE)
    return run(row, rest[1], offsets_of(rest[3]) if len(rest) == 4 else None)

# G5: L549 -> L550-L554 L62-L63 L521-L527
def check_command(row, rest):
    """check's exit code for `--list` or `--before <manifest> --worker <manifest>...`; a Refusal (USAGE) otherwise."""
    if rest == ["--list"]:
        return check(row, None, [], True)
    if len(rest) < 4 or rest[0] != "--before" or rest[2::2] != ["--worker"] * (len(rest) // 2 - 1) or len(rest) % 2:
        raise Refusal(USAGE)
    return check(row, rest[1], rest[3::2], False)


def main(args):
    try:
        if len(args) < 3 or args[0] not in ("run", "check") or args[1] != "--row":
            raise Refusal(USAGE)
        command = run_command if args[0] == "run" else check_command
        return command(args[2], args[3:])
    except Refusal as refusal:
        print(refusal, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
