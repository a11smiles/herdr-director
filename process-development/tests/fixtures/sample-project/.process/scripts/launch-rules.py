"""One live launch admission snapshot; see launch-rules.md for inputs, settings and exits.

This does not reserve resources or check task readiness. Actual acquisition belongs to
sql-lease and heavy-lock. Component settings are reread for every decision.
"""
import importlib.util
import math
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PROJECT = os.path.join(os.path.dirname(HERE), "project.json")
MEMINFO = "/proc/meminfo"
TIMEOUT = 30
USAGE = "usage: launch-rules <task> [--sql] [--heavy] [--file <repository-relative-path>]..."
# Closing issues, not arbitrary issue mentions, determine whether an open PR is Ready.
PRS = ("query($owner:String!,$name:String!,$after:String){"
       "rateLimit{cost remaining} repository(owner:$owner,name:$name){"
       "pullRequests(first:100,states:OPEN,after:$after){pageInfo{hasNextPage endCursor} nodes{id number state}}}}")
LINKS = ("query($id:ID!,$after:String){rateLimit{cost remaining} node(id:$id){... on PullRequest{"
         "closingIssuesReferences(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{id}}}}}")
ITEMS = ("query($id:ID!,$field:String!,$after:String){rateLimit{cost remaining} node(id:$id){... on Issue{"
         "projectItems(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{"
         "project{number owner{... on Organization{login} ... on User{login}}} "
         "fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name}}}}}}}")


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if os.path.basename(os.path.dirname(HERE)) != ".process" or os.path.isfile(os.path.join(HERE, "..", "release-manifest.json")):
    PROJECT = load("train_project").project_file(HERE)
    ROOT = os.path.dirname(os.path.dirname(PROJECT))

STATE = load("director_settings")
HEAVY = STATE.HEAVY_LOCK
READY = load("ready-check")
HOT = load("hot-files")
TaskLimit = load("task_cap").TaskLimit


class Failure(Exception):
    """A launch measurement could not be obtained."""


def need(value, kind):
    """Validate external JSON without including its content in diagnostics."""
    if type(value) is not kind:
        raise Failure("invalid measurement shape")
    return value


def result(value):
    found = need(value, dict)
    if found.get("errors"):
        raise Failure("incomplete GraphQL response")
    return need(found.get("data"), dict)


def connection(value):
    found = need(value, dict)
    nodes = need(found.get("nodes"), list)
    info = need(found.get("pageInfo"), dict)
    more = need(info.get("hasNextPage"), bool)
    cursor = info.get("endCursor")
    if more and (not isinstance(cursor, str) or not cursor):
        raise Failure("incomplete GraphQL connection")
    return nodes, more, cursor


def pages(query, variables, parent, key):
    """One flat connection at a time; never multiply PR, link and project page sizes."""
    after, seen = None, set()
    while True:
        args = ["api", "graphql", "-f", "query=" + query]
        for name, value in variables.items():
            args += ["-f", name + "=" + value]
        if after is not None:
            args += ["-f", "after=" + after]
        data = result(READY.gh(*args, timeout=TIMEOUT))
        nodes, more, cursor = connection(need(data.get(parent), dict).get(key))
        for node in nodes:
            yield need(node, dict)
        if not more:
            return
        if cursor in seen:
            raise Failure("repeated GraphQL page")
        seen.add(cursor)
        after = cursor


def identity(node):
    value = need(node.get("id"), str)
    if not value:
        raise Failure("missing GraphQL identity")
    return value


def issue_ready(issue, tracker):
    """Use the configured project identity and status field, as board.project_item does."""
    for node in pages(ITEMS, {"id": issue, "field": tracker["statusField"]}, "node", "projectItems"):
        project = need(node.get("project"), dict)
        owner = need(project.get("owner"), dict)
        number = need(project.get("number"), int)
        login = need(owner.get("login"), str)
        value = node.get("fieldValueByName")
        name = None if value is None else need(need(value, dict).get("name"), str)
        if number == tracker["number"] and login == tracker["owner"]:
            return name is not None and name.casefold() == "ready"
    return False


def open_prs(project):
    repository = need(project.get("repository"), dict)
    slug = need(repository.get("slug"), str)
    tracker = need(project.get("tracker"), dict)
    if repository.get("host") != "github" or not READY.SLUG.fullmatch(slug):
        raise Failure("unsupported repository")
    for key in ("owner", "statusField"):
        if not need(tracker.get(key), str):
            raise Failure("missing tracker field")
    if need(tracker.get("number"), int) < 1:
        raise Failure("invalid project number")
    owner, name = slug.split("/")
    count, numbers, statuses = 0, set(), {}
    for pr in pages(PRS, {"owner": owner, "name": name}, "repository", "pullRequests"):
        number = need(pr.get("number"), int)
        state = pr.get("state")
        if number < 1 or number in numbers or state not in ("OPEN", "CLOSED", "MERGED"):
            raise Failure("invalid or repeated pull request")
        numbers.add(number)
        if state != "OPEN":
            continue
        ready = []
        for issue in pages(LINKS, {"id": identity(pr)}, "node", "closingIssuesReferences"):
            identifier = identity(issue)
            if identifier not in statuses:
                statuses[identifier] = issue_ready(identifier, tracker)
            ready.append(statuses[identifier])
        if not ready or not all(ready):
            count += 1
    return count


def set_status_module():
    """Read-only project Task-cap policy, resolved against the current checkout."""
    project = STATE.read_json(PROJECT, "project.json")
    if os.path.isfile(os.path.join(HERE, "..", "config.json")):
        project = load("train_project").effective_project(project)
    return TaskLimit(project, READY.gh)


def task_cap(task):
    """The refusal start-task would print for #task (set_status.start_refusal, the same check), or None when it may
    start: only a new move of a Task into In Progress is refused. Every read is bounded by TIMEOUT. A read that fails
    or times out is a Failure, never echoed."""
    try:
        module = set_status_module()
        return module.start_refusal(task, timeout=TIMEOUT)
    except (KeyError, TypeError, AttributeError, ValueError):
        raise Failure("In Progress Tasks unreadable")


def api_points():
    data = result(READY.gh("api", "graphql", "-f", "query={rateLimit{remaining}}", timeout=TIMEOUT))
    points = need(need(data.get("rateLimit"), dict).get("remaining"), int)
    if points < 0:
        raise Failure("invalid GraphQL budget")
    return points


def free_memory():
    if sys.platform == "darwin":
        done = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=TIMEOUT, check=True)
        sizes = re.findall(r"page size of ([1-9][0-9]*) bytes", done.stdout)
        pages = re.findall(r"^Pages free:\s*([0-9]+)\.\s*$", done.stdout, re.MULTILINE)
        if len(sizes) != 1 or len(pages) != 1:
            raise Failure("invalid vm_stat measurement")
        # macOS keeps almost no page free: it holds reclaimable memory as inactive, speculative and purgeable pages and
        # hands those out on demand. Memory a new run can have is all four together.
        spare = re.findall(r"^Pages (?:inactive|speculative|purgeable):\s*([0-9]+)\.\s*$", done.stdout, re.MULTILINE)
        return int(sizes[0]) * (int(pages[0]) + sum(int(count) for count in spare)) / (1 << 30)
    if sys.platform.startswith("linux"):
        with os.fdopen(HOT.open_plain_file(MEMINFO, os.O_RDONLY), encoding="ascii") as stream:
            text = stream.read(STATE.READ_LIMIT + 1)
        values = re.findall(r"^MemFree:\s*([0-9]+) kB\s*$", text, re.MULTILINE)
        if len(text) > STATE.READ_LIMIT or len(values) != 1:
            raise Failure("invalid %s measurement" % MEMINFO)
        # The kernel's own estimate of memory a new run can have counts reclaimable cache; MemFree alone does not.
        available = re.findall(r"^MemAvailable:\s*([0-9]+) kB\s*$", text, re.MULTILINE)
        return int(available[0] if len(available) == 1 else values[0]) / (1 << 20)
    raise Failure("unsupported memory provider")


def machine_load():
    runs = HEAVY.load_project(PROJECT)
    settings = HEAVY.tuning(runs, HEAVY.load_settings(os.environ))
    return os.getloadavg()[0], HEAVY.ceiling(settings, HEAVY.current_time(settings))


def sql_free():
    import runpy
    argv_for = runpy.run_path(os.path.join(HERE, "launch_argv.py"))["argv_for"]
    done = subprocess.run(argv_for(os.path.join(HERE, "sql-lease"), "free"), capture_output=True,
                          text=True, timeout=TIMEOUT, cwd=ROOT)
    if done.returncode == 3:
        return 0, None
    if done.returncode != 0:
        raise Failure("SQL availability probe failed")
    if done.stdout == "free: no SQL pools configured\n":
        return None, None
    found = re.fullmatch(r"free: ([0-9]+) of ([0-9]+) pools\n?", done.stdout)
    if found is None:
        raise Failure("invalid SQL availability measurement")
    free, capacity = map(int, found.groups())
    if not 1 <= free <= capacity:
        raise Failure("invalid SQL availability count")
    return free, capacity


def heavy_free():
    runs = HEAVY.load_project(PROJECT)
    settings = HEAVY.load_settings(os.environ)
    tuned = HEAVY.tuning(runs, settings)
    path = HEAVY.lock_path(runs, settings)
    folder = HEAVY.open_folder(path)
    try:
        held, _, _ = HEAVY.attempt(folder, tuned, path, reviewer=False)
        if held is not None:
            # release() truncates the record; a snapshot must preserve it.
            held.close()
            return 1
        # Do not expose canonical refusal text: it can include holder commands.
        return 0
    finally:
        os.close(folder)


def hot_conflicts(task, files, project):
    if "hotFiles" not in project:
        return []
    hot = need(project["hotFiles"], list)
    if not all(isinstance(path, str) for path in hot):
        raise Failure("invalid hotFiles list")
    wanted = {os.path.relpath(os.path.realpath(os.path.join(ROOT, path)), ROOT) for path in files} & set(hot)
    if not wanted:
        return []
    previous = os.getcwd()
    try:
        os.chdir(ROOT)
        common = os.path.realpath(HOT.git("rev-parse", "--git-common-dir"))
        claims = HOT.load(os.path.join(common, HOT.STORE))
        return [safe("%s: %s" % (claim["file"], HOT.describe(claim))) for claim in claims
                if claim["file"] in wanted and claim["task"] != task and not HOT.stale(claim)]
    finally:
        os.chdir(previous)


def safe(text):
    """Only one diagnostic line, with existing secret/private-data patterns redacted."""
    for _, pattern in STATE.SECRETS:
        text = pattern.sub("[redacted]", text)
    return STATE.CONTROL.sub(lambda match: "\\u%04x" % ord(match.group()), text).replace("\n", "\\n").replace("\t", "\\t")


def arguments(argv):
    if not argv or not re.fullmatch(r"[1-9][0-9]{0,8}", argv[0]):
        raise Failure(USAGE)
    task, sql, heavy, files, index = int(argv[0]), False, False, [], 1
    while index < len(argv):
        word = argv[index]
        if word == "--sql" and not sql:
            sql = True
        elif word == "--heavy" and not heavy:
            heavy = True
        elif word == "--file" and index + 1 < len(argv):
            index += 1
            path = argv[index]
            if (not path or os.path.isabs(path) or STATE.CONTROL.search(path) or "\n" in path or "\t" in path
                    or os.path.commonpath((ROOT, os.path.realpath(os.path.join(ROOT, path)))) != ROOT):
                raise Failure(USAGE)
            files.append(path)
        else:
            raise Failure(USAGE)
        index += 1
    return task, sql, heavy, files


def settings():
    """Validate the optional settings location before the legacy reader's missing-file fallback."""
    folder = STATE.settings_folder(None)
    if os.path.lexists(folder) and not os.path.isdir(folder):
        raise Failure("settings folder %s is not a directory" % folder)
    path = os.path.join(folder, STATE.SETTINGS_FILE)
    if os.path.lexists(path):
        STATE.read_json(path, "settings file")
    return STATE.read_settings(PROJECT)


def measured(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise Failure("invalid numeric measurement")
    return value


def decide(task, sql, heavy, files, project, limits):
    failures, errors = [], []

    def check(name, bound, probe, passes):
        try:
            value = probe()
            if not passes(value):
                failures.append("%s: %s; %s" % (name, value, bound))
        except (Failure, STATE.Failure, HEAVY.Failure, READY.BadInput, HOT.Refused,
                OSError, ValueError, TypeError, OverflowError, RecursionError, subprocess.SubprocessError):
            # Never echo provider stderr, commands, raw records or credentials.
            errors.append("%s: unknown (measurement failed); %s" % (name, bound))

    check("PR count", "limit < %s" % limits["openPrLimit"], lambda: open_prs(project),
          lambda value: measured(value) < limits["openPrLimit"])
    check("In Progress Tasks", "start-task's Task cap", lambda: task_cap(task), lambda value: value is None)
    try:
        value, ceiling = machine_load()
        measured(value)
        if ceiling is not None and value >= measured(ceiling):
            failures.append("load: %s; limit < %s" % (value, ceiling))
    except (Failure, HEAVY.Failure, OSError, ValueError, TypeError, OverflowError, RecursionError):
        errors.append("load: unknown (measurement failed; %s or %s); limit < current heavy-lock ceiling"
                      % (PROJECT, HEAVY.settings_path(os.environ)))
    if sql:
        check("SQL pools", "free >= 1 (free, capacity)", sql_free,
              lambda value: value[0] is None or measured(value[0]) >= 1)
    if heavy:
        check("heavy slots", "availability >= 1 development slot", heavy_free,
              lambda value: measured(value) >= 1)
    check("GraphQL budget", "floor >= %s points" % limits["apiFloorPoints"], api_points,
          lambda value: measured(value) >= limits["apiFloorPoints"])
    check("hot files", "overlaps <= 0", lambda: hot_conflicts(task, files, project), lambda value: not value)
    return (2 if errors else 1 if failures else 0), failures + errors


def main(argv):
    try:
        task, sql, heavy, files = arguments(argv)
        project = STATE.read_json(PROJECT, "project.json")
        if not isinstance(project, dict):
            raise Failure("project.json %s is not an object" % PROJECT)
        if os.path.isfile(os.path.join(HERE, "..", "config.json")):
            project = load("train_project").effective_project(project)
        if "director" not in project:
            return 0
        if not isinstance(project["director"], dict):
            raise Failure("project.json %s: director must be an object" % PROJECT)
        limits = settings()
        code, lines = decide(task, sql, heavy, files, project, limits)
        for line in lines:
            print("launch-rules: " + safe(line), file=sys.stderr)
        if not code:
            print("launch")
        return code
    except (Failure, STATE.Failure, OSError, ValueError, TypeError) as error:
        print("launch-rules: " + safe(str(error)), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("launch-rules: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
