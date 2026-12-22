"""A faithful stand-in for GitHub, as the process sees it through the `gh` command.

One executable `gh` (written by `GitHub.install`) is placed first on PATH for a test. It is backed by a JSON file that holds
a repository model: branches, commits, pull requests, review threads, check runs, releases, tags, issues with parent,
sub-issues and blockedBy edges, and a Project board with status items. It answers

  * REST (`gh api repos/...`, `--method`, `-f`/`-F`, `--input -`, `--paginate [--slurp]`) with the response shapes recorded
    from the real service (tests/fixtures/github/*.json: key structure only) and the failure answers GitHub gives (404, 422,
    403 primary and secondary rate limit, 409, 5xx); and
  * GraphQL (`gh api graphql -f query=...`) through a small executor: the answer holds exactly the fields the query selects,
    a field the model does not have is an `undefinedField` error as on GitHub, and an error answer is printed with the exit
    status 1 that `gh` gives it, `data` kept when it is partial.

Fidelity rule: a REST answer is built from the recorded template with the model's values laid over it, and an override
of a key the template lacks is an error, so the stub cannot invent a key GitHub does not send (tests/unit/test_github_stub.py
checks every answer against the recordings). Write endpoints that cannot be called take their shapes from GitHub's
documentation, cited at each handler.

Switches (state["switches"]): `eventual_consistency` makes the first read after a write answer from the model as it was
before that write; `slash_policy` is "either" (a branch name with a slash may be sent raw or percent-encoded) or "encoded"
(only the encoded form is found). Faults (`GitHub.fault`) answer a matching request with a chosen status and body a number
of times. Every request is logged; `GitHub.writes()` is the exact sequence of writes received."""
import copy
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from urllib.parse import unquote

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "github"
DOCS = "https://docs.github.com/en/rest"


class ShapeError(KeyError):
    """The stub was asked to put a key into an answer that GitHub's recorded answer does not have."""


def fixture(name):
    return json.loads((FIXTURES / (name + ".json")).read_text())["answer"]


_FAKE = {"<sha>": "%040x", "<time>": "2026-01-01T00:00:00Z", "<date>": "2026-01-01", "<url>": "https://api.github.example/x",
         "<text>": "text", "<node-id>": "NODEID"}


_NO = object()


def expand(template, over=_NO, path=""):
    """The template with each token made a value and `over` laid on top. `over` may only name keys the template has; an
    override of None is a value (null), not an absent override."""
    if isinstance(template, dict) and isinstance(over, dict):
        for key in over:
            if key not in template:
                raise ShapeError("%s has no key %r in the recorded answer" % (path or "answer", key))
        return {k: expand(v, over[k] if k in over else _NO, path + "." + k) for k, v in template.items()}
    if isinstance(template, dict):
        return {k: expand(v, _NO, path + "." + k) for k, v in template.items()}
    if isinstance(template, list):
        if over is not _NO:
            return [expand(template[0], item, path + "[]") if template and isinstance(template[0], (dict, list)) else item
                    for item in over]
        return [expand(item, _NO, path + "[]") for item in template]
    if over is not _NO:
        return over
    if isinstance(template, str) and template in _FAKE:
        return _FAKE[template] % 0 if "%" in _FAKE[template] else _FAKE[template]
    return template


def sha_for(text):
    import hashlib
    return hashlib.sha1(text.encode()).hexdigest()


class Failure(Exception):
    def __init__(self, status, body, headers=None):
        self.status, self.body, self.headers = status, body, headers or {}


def not_found(doc="rest"):
    return Failure(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest", "status": "404"})


def invalid(message, errors=None):
    # GitHub's validation-error schema: https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api
    return Failure(422, {"message": message, "errors": errors or [], "documentation_url": "https://docs.github.com/rest",
                         "status": "422"})


def primary_limit():
    return Failure(403, {"message": "API rate limit exceeded for user ID 1.",
                         "documentation_url": "https://docs.github.com/rest/overview/rate-limits-for-the-rest-api",
                         "status": "403"}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 3600)})


def secondary_limit():
    return Failure(403, {"message": "You have exceeded a secondary rate limit. Please wait a few minutes before you try again.",
                         "documentation_url": "https://docs.github.com/rest/overview/rate-limits-for-the-rest-api#about-secondary-rate-limits",
                         "status": "403"}, {"retry-after": "60"})


def empty_model(slug="o/r", default="main"):
    return {"slug": slug, "default": default, "seq": 1000, "branches": {}, "commits": {}, "pulls": {}, "threads": {},
            "checks": {}, "reviews": {}, "annotations": {}, "releases": [], "tags": {}, "tag_objects": {}, "issues": {}, "comments": {},
            "project": {"id": "PVT_1", "number": 1, "owner": "org", "statusField": "Status", "items": {}, "options": {},
                        "iterations": []}, "compare": {}, "reruns": [], "others": {}}


class GitHub:
    """The test side of the stub: seeds the model, installs the `gh` executable and reads back what it received."""

    def __init__(self, directory, slug="o/r", default="main"):
        self.dir = Path(directory)
        self.bin = self.dir / "gh-bin"
        self.state_path = self.dir / "github-state.json"
        self.bin.mkdir(parents=True, exist_ok=True)
        state = {"m": empty_model(slug, default), "log": [], "faults": [], "switches": {"slash_policy": "either"},
                 "snapshot": None, "stale": 0}
        self.state_path.write_text(json.dumps(state))
        gh = self.bin / "gh"
        gh.write_text("#!%s\nimport os, sys\nsys.dont_write_bytecode = True\nsys.path.insert(0, %r)\nimport github_stub\n"
                      "github_stub.main(sys.argv[1:])\n" % (sys.executable, str(Path(__file__).resolve().parent)))
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        self.slug = slug
        self.branch("%s" % default, sha_for("root"))

    # -- environment ----------------------------------------------------------------------------------------------
    def env(self):
        return {"PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""), "GH_STUB_STATE": str(self.state_path)}

    def patch_environment(self):
        """A `unittest.mock.patch.dict(os.environ, ...)` patcher, started; call the returned `stop`."""
        from unittest import mock
        patch = mock.patch.dict(os.environ, self.env())
        patch.start()
        return patch.stop

    # -- state ----------------------------------------------------------------------------------------------------
    def state(self):
        with open(self.state_path) as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)                                  # wait for a write in progress: never half a file
            return json.load(handle)

    def edit(self, change):
        with open(self.state_path, "r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            state = json.load(handle)
            change(state)
            handle.seek(0)
            handle.truncate()
            json.dump(state, handle)

    def model(self):
        return self.state()["m"]

    def mutate(self, change):
        self.edit(lambda s: change(s["m"]))

    def switch(self, **values):
        self.edit(lambda s: s["switches"].update(values))

    def fault(self, match, status=500, body=None, times=1, skip=0, headers=None, transport=False):
        """Answer the next `times` requests whose "METHOD path" matches the regex `match` (after letting `skip` pass)."""
        self.edit(lambda s: s["faults"].append(dict(match=match, status=status, body=body, times=times, skip=skip,
                                                    headers=headers or {}, transport=transport)))

    def on(self, match, status, skip=0, times=1):
        """Before the next matching request is handled, the owner sets issue `status[0]` to `status[1]` on the board (the
        value's creator stays whoever first wrote it)."""
        self.edit(lambda s: s.setdefault("hooks", []).append(dict(match=match, status=list(status) + [None] * (3 - len(status)),
                                                                   skip=skip, times=times)))

    def set_status(self, issue, value, by="owner"):
        """The owner (or anybody) writes a status on the board: the creator stays whoever wrote the first value."""
        def work(m):
            item = m["project"]["items"][str(issue)]
            item["status"] = value
            item["status_by"] = item["status_by"] or by
        self.mutate(work)

    def log(self):
        return self.state()["log"]

    def writes(self):
        """(METHOD, path, body) of each write received, in order; a GraphQL mutation is ("MUTATION", name, variables)."""
        out = []
        for row in self.log():
            if row["write"] and row["status"] < 400:
                out.append((row["method"], row["path"], row["body"]))
        return out

    def attempted_writes(self):
        return [(r["method"], r["path"], r["body"], r["status"]) for r in self.log() if r["write"]]

    def clear_log(self):
        self.edit(lambda s: s.update(log=[]))

    # -- seeding --------------------------------------------------------------------------------------------------
    @staticmethod
    def _repo(m, repo):
        """The model of `repo`: the stub's own repository, or another one (an action's, a dependency's) made on first use."""
        if repo is None or repo == m["slug"]:
            return m
        return m["others"].setdefault(repo, empty_model(repo))

    def branch(self, name, sha=None, repo=None):
        sha = sha or sha_for("branch:%s:%s" % (repo, name))

        def work(m):
            r = self._repo(m, repo)
            r["branches"][name] = {"sha": sha}
            r["commits"].setdefault(sha, {"parents": [], "message": name, "files": []})
        self.mutate(work)
        return sha

    def commit(self, branch, message="change", files=(), parent=None):
        """A new commit on `branch` carrying `files` ({"filename","status","patch","additions","deletions"})."""
        out = []

        def work(m):
            parent_sha = parent or m["branches"][branch]["sha"]
            sha = sha_for("%s:%s:%d" % (branch, message, len(m["commits"])))
            m["commits"][sha] = {"parents": [parent_sha], "message": message, "files": list(files)}
            m["branches"][branch] = {"sha": sha}
            out.append(sha)
        self.mutate(work)
        return out[0]

    def pull(self, head, title="title", body="", draft=False, base=None, state="open", number=None, labels=(), closes=()):
        out = []

        def work(m):
            n = number or m["seq"] + 1
            m["seq"] = max(m["seq"], n)
            m["pulls"][str(n)] = dict(number=n, title=title, body=body, draft=draft, state=state, head=head,
                                      base=base or m["default"], labels=list(labels), merged=False, user="bot", closes=list(closes))
            out.append(n)
        self.mutate(work)
        return out[0]

    def attach_git(self, bare):
        """Back the model's branches and commits with a real bare repository: `sync` copies its heads and commit graph in,
        and a merge through `gh pr merge` is made in it with real git."""
        self.mutate(lambda m: m.__setitem__("git", str(bare)))
        self.sync()

    def sync(self):
        self.mutate(read_git)

    def thread(self, pr, path="a.py", line=10, start=None, original=None, outdated=False, resolved=False, author="rev",
               body="comment", replies=(), side="RIGHT"):
        out = []

        def work(m):
            rows = m["threads"].setdefault(str(pr), [])
            tid = "PRRT_%d_%d" % (pr, len(rows) + 1)
            comments = [dict(author=author, body=body, id="PRRC_%s_0" % tid, dbid=700000 + 100 * len(rows))] + [
                dict(author=a, body=b, id="PRRC_%s_%d" % (tid, i + 1), dbid=700000 + 100 * len(rows) + i + 1)
                for i, (a, b) in enumerate(replies)]
            rows.append(dict(pr=pr, id=tid, isResolved=resolved, isOutdated=outdated, diffSide=side, path=path,
                             line=None if outdated else line, startLine=None if outdated else start,
                             originalLine=original if original is not None else line, comments=comments))
            out.append(tid)
        self.mutate(work)
        return out[0]

    def review(self, pr, author="rev", state="APPROVED", commit=None, body=""):
        """A submitted review of the pull request (GraphQL `reviews`); `commit` defaults to the head it is made on."""
        self.mutate(lambda m: m["reviews"].setdefault(str(pr), []).append(dict(
            id="PRR_%d_%d" % (pr, len(m["reviews"].get(str(pr), [])) + 1), author=author, state=state, body=body, commit=commit,
            submittedAt="2026-01-01T00:00:00Z")))

    def checks(self, sha, runs):
        self.mutate(lambda m: m["checks"].__setitem__(sha, runs))

    def issue(self, number, title="issue", body="", kind="Task", parent=None, blocked_by=(), state="open", labels=(),
              status=None, creator="bot"):
        """An issue; with `status` it is also an item of the Project board whose status value was first written by `creator`."""
        def work(m):
            m["issues"][str(number)] = dict(number=number, title=title, body=body, type=kind, parent=parent, state=state,
                                            blocked_by=list(blocked_by), labels=list(labels), node="I_%d" % number,
                                            iid=number + 5000, created="2026-01-01T00:00:00Z")
            if status is not None:
                m["project"]["items"][str(number)] = dict(id="PVTI_%d" % number, status=status, status_by=creator,
                                                          iteration=None, archived=False)
            m["seq"] = max(m["seq"], number)
        self.mutate(work)

    def release(self, tag, sha, annotated=False, repo=None):
        def work(m):
            r = self._repo(m, repo)
            r["commits"].setdefault(sha, {"parents": [], "message": tag, "files": []})
            r["releases"].insert(0, dict(tag=tag))
            self._tag(r, tag, sha, annotated)
        self.mutate(work)

    def tag(self, tag, sha, annotated=False, repo=None):
        def work(m):
            r = self._repo(m, repo)
            r["commits"].setdefault(sha, {"parents": [], "message": tag, "files": []})
            self._tag(r, tag, sha, annotated)
        self.mutate(work)

    @staticmethod
    def _tag(m, tag, sha, annotated):
        if annotated:
            object_sha = sha_for("tagobject:" + tag)
            m["tag_objects"][object_sha] = dict(tag=tag, target=sha)
            m["tags"][tag] = dict(type="tag", sha=object_sha)
        else:
            m["tags"][tag] = dict(type="commit", sha=sha)


# ---------------------------------------------------------------------------------------------------------------------
# The service side
# ---------------------------------------------------------------------------------------------------------------------

def parse_flags(argv):
    """(method, endpoint, fields, input, paginate, slurp, jq) from the `gh api` arguments."""
    method, fields, source, paginate, slurp, jq, endpoint, headers = None, {}, None, False, False, None, None, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--method", "-X"):
            method = argv[i + 1]; i += 2
        elif a in ("-f", "--raw-field", "-F", "--field"):
            key, _, value = argv[i + 1].partition("=")
            if a in ("-F", "--field"):
                value = True if value == "true" else False if value == "false" else int(value) if re.fullmatch(r"-?\d+", value) else value
            fields[key] = value; i += 2
        elif a == "--input":
            source = argv[i + 1]; i += 2
        elif a == "--paginate":
            paginate = True; i += 1
        elif a == "--slurp":
            slurp = True; i += 1
        elif a in ("--jq", "-q"):
            jq = argv[i + 1]; i += 2
        elif a in ("-H", "--header", "--cache", "--hostname"):
            i += 2
        elif a in ("--silent", "-i", "--include", "--verbose"):
            i += 1
        elif endpoint is None:
            endpoint = a; i += 1
        else:
            i += 1
    return method, endpoint, fields, source, paginate, slurp, jq


class Service:
    def __init__(self, state):
        self.state = state
        self.m = state["m"]
        self.switches = state["switches"]
        self.reading = self.m
        self.write = False

    def view(self):
        """The model reads answer from: the one before the last write while a stale read is owed."""
        return self.reading

    # -- faults ---------------------------------------------------------------------------------------------------
    def apply_faults(self, label):
        for hook in self.state.get("hooks", []):
            if hook["times"] > 0 and re.search(hook["match"], label):
                if hook["skip"] > 0:
                    hook["skip"] -= 1
                    continue
                hook["times"] -= 1
                issue, value, by = hook["status"]
                item = self.m["project"]["items"][str(issue)]
                item["status"] = value
                item["status_by"] = item["status_by"] or by
        for fault in self.state["faults"]:
            if fault["times"] > 0 and re.search(fault["match"], label):
                if fault["skip"] > 0:
                    fault["skip"] -= 1
                    continue
                fault["times"] -= 1
                if fault.get("transport"):
                    raise Failure(0, None)
                body = fault["body"] if fault["body"] is not None else {"message": "Server Error", "status": str(fault["status"])}
                raise Failure(fault["status"], body, fault["headers"])


def api(state, argv):
    """Returns (stdout, stderr, returncode, log row)."""
    method, endpoint, fields, source, paginate, slurp, jq = parse_flags(argv)
    stdin = sys.stdin.read() if source == "-" else (Path(source).read_text() if source else None)
    body = json.loads(stdin) if stdin else dict(fields)
    method = (method or ("POST" if (fields or stdin) else "GET")).upper()
    if endpoint == "graphql":
        out, err, code, row = graphql(state, fields)
        if slurp and out.strip() and not code:
            out = json.dumps([json.loads(out)]) + "\n"        # --paginate --slurp: the pages (here the one) as a list
        return out, err, code, row
    path = endpoint.lstrip("/")
    if method == "GET" and fields:
        # gh turns the fields of a GET into query parameters
        from urllib.parse import quote
        path += ("&" if "?" in path else "?") + "&".join("%s=%s" % (k, quote(str(v), safe=":")) for k, v in fields.items())
        body = {}
    service = Service(state)
    row = dict(method=method, path=path, body=body if method != "GET" else None, status=200, write=method != "GET")
    try:
        service.apply_faults("%s %s" % (method, path))
        if method == "GET" and state["stale"] > 0 and state["snapshot"] is not None:
            state["stale"] -= 1
            service.reading = state["snapshot"]
        if method != "GET" and state["switches"].get("eventual_consistency") and not state["stale"]:
            state["snapshot"] = copy.deepcopy(state["m"])
            state["stale"] = 1
        status, answer = route(service, method, path, body, paginate and method == "GET")
        row["status"] = status
        out = json.dumps(answer) if answer is not None else ""
        if jq and answer is not None:
            out = subprocess.run(["jq", "-r", jq], input=out, capture_output=True, text=True).stdout.rstrip("\n")
        elif slurp and paginate:
            out = json.dumps([answer])
        if "--silent" in argv:
            out = ""                                                            # gh api --silent: no output on success
        return out + "\n" if out else "", "", 0, row
    except Failure as failure:
        row["status"] = failure.status or 599
        if failure.status == 0:
            return "", "error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com\n", 1, row
        text = json.dumps(failure.body)
        message = failure.body.get("message", "") if isinstance(failure.body, dict) else ""
        return text + "\n", "gh: %s (HTTP %d)\n" % (message, failure.status), 1, row


def page_of(items, path):
    return items


QUERYSTRING = re.compile(r"\?(.*)$")


def split_query(path):
    found = QUERYSTRING.search(path)
    query = {}
    if found:
        for part in found.group(1).split("&"):
            key, _, value = part.partition("=")
            query[key] = unquote(value)
        path = path[:found.start()]
    return path, query


def route(sv, method, path, body, paginate):
    path, query = split_query(path)
    m, v = sv.m, sv.view()
    slug = m["slug"]
    found = re.match(r"repos/([^/]+/[^/]+)/", path)
    if found and found.group(1) != slug and found.group(1) in m["others"]:
        slug = found.group(1)
        m, v = m["others"][slug], (v["others"].get(slug) or m["others"][slug])
    head = "repos/%s/" % slug
    if path == "user":
        return 200, {"login": "bot", "id": 1, "type": "User"}
    if path == "rate_limit":
        return 200, {"resources": {"core": {"limit": 5000, "remaining": 4999, "reset": 0, "used": 1}}}
    if not path.startswith("repos/"):
        raise not_found()
    if not path.startswith(head):
        raise not_found()
    rest = path[len(head):]
    for pattern, handler in ROUTES:
        found = re.fullmatch(pattern[1], rest)
        if found and pattern[0] == method:
            numbers = [g == r"(\d+)" for g in re.findall(r"\((?!\?)[^)]*\)", pattern[1])]
            groups = [int(g) if numeric else unquote(g) if g else g for g, numeric in zip(found.groups(), numbers)]
            if sv.switches.get("slash_policy") == "encoded" and any("/" in g for g in found.groups() if g):
                raise not_found()
            sv.write = method != "GET"
            return handler(sv, v, m, query, body, *groups)
    if any(re.fullmatch(p[0][1], rest) for p in ROUTES):
        raise Failure(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest", "status": "404"})
    raise not_found()


# -- builders -----------------------------------------------------------------------------------------------------------

def user(login):
    return {"login": login}


def repo_answer(m):
    """The repository a pull request's head and base live in: the stub's own (no forks)."""
    owner, name = m["slug"].split("/")
    return dict(name=name, full_name=m["slug"], owner=dict(login=owner))


def pr_answer(m, p, full=True):
    base_sha = m["branches"].get(p["base"], {}).get("sha", sha_for("none"))
    head_sha = m["branches"].get(p["head"], {}).get("sha") or p.get("head_sha") or sha_for("none")
    template = fixture("rest-pull" if full else "rest-pull-list")
    if not full and isinstance(template, list):
        template = template[0]
    over = dict(number=p["number"], title=p["title"], body=p["body"], draft=p["draft"], state=p["state"],
                url="https://api.github.com/repos/%s/pulls/%d" % (m["slug"], p["number"]),
                html_url="https://github.com/%s/pull/%d" % (m["slug"], p["number"]),
                head=dict(ref=p["head"], sha=head_sha, repo=repo_answer(m)), base=dict(ref=p["base"], sha=base_sha, repo=repo_answer(m)),
                user=dict(login=p.get("user", "bot")), labels=[dict(name=name) for name in p["labels"]],
                requested_reviewers=[dict(login=login) for login in p.get("requested_reviewers", [])],
                merged_at="2026-01-01T00:00:00Z" if p.get("merged") else None)
    if full:
        over["merged"] = bool(p.get("merged"))
        over["mergeable_state"] = "clean"
    return expand(template, over)


def issue_answer(m, n, shape="rest-issue"):
    i = m["issues"][str(n)]
    template = fixture(shape)
    if isinstance(template, list):
        template = template[0]
    over = dict(number=i["number"], title=i["title"], body=i["body"], state=i["state"], id=i["iid"], node_id=i["node"],
                labels=[dict(name=name) for name in i["labels"]], type=dict(name=i["type"]),
                parent_issue_url=("https://api.github.com/repos/%s/issues/%d" % (m["slug"], i["parent"])) if i["parent"] else None,
                url="https://api.github.com/repos/%s/issues/%d" % (m["slug"], n), html_url="https://github.com/%s/issues/%d" % (m["slug"], n),
                repository_url="https://api.github.com/repos/%s" % m["slug"],
                issue_dependencies_summary=dict(blocked_by=len([b for b in i["blocked_by"] if m["issues"].get(str(b), {}).get("state") == "open"]),
                                                total_blocked_by=len(i["blocked_by"]), blocking=0, total_blocking=0),
                sub_issues_summary=dict(total=len([x for x in m["issues"].values() if x["parent"] == n]), completed=0, percent_completed=0))
    if shape in ("rest-issue-parent", "rest-sub-issues"):
        over["repository"] = {k: v for k, v in [("name", m["slug"].split("/")[1])] if k in template["repository"]}
    return expand(template, over)


def need_pull(m, n):
    p = m["pulls"].get(str(n))
    if not p:
        raise not_found()
    return p


def get_pull(sv, v, m, query, body, n):
    return 200, pr_answer(v, need_pull(v, n))


def list_pulls(sv, v, m, query, body):
    rows = [p for p in v["pulls"].values() if query.get("state", "open") in ("all", p["state"])]
    if "head" in query:
        rows = [p for p in rows if p["head"] == query["head"].split(":", 1)[-1]]
    if "base" in query:
        rows = [p for p in rows if p["base"] == query["base"]]
    return 200, [pr_answer(v, p, full=False) for p in sorted(rows, key=lambda p: -p["number"])]


def create_pull(sv, v, m, query, body):
    head, base = body.get("head"), body.get("base") or m["default"]
    for name in ("title", "head"):
        if not body.get(name):
            raise invalid("Validation Failed", [dict(resource="PullRequest", field=name, code="missing_field")])
    if head not in m["branches"]:
        raise invalid("Validation Failed", [dict(resource="PullRequest", field="head", code="invalid")])
    if any(p["head"] == head and p["base"] == base and p["state"] == "open" for p in m["pulls"].values()):
        raise invalid("Validation Failed", [dict(resource="PullRequest", code="custom",
                                                 message="A pull request already exists for %s:%s." % (m["slug"].split("/")[0], head))])
    if m["branches"][head]["sha"] == m["branches"].get(base, {}).get("sha"):
        raise invalid("Validation Failed", [dict(resource="PullRequest", code="custom", message="No commits between %s and %s" % (base, head))])
    m["seq"] += 1
    m["pulls"][str(m["seq"])] = dict(number=m["seq"], title=body["title"], body=body.get("body") or "",
                                     draft=bool(body.get("draft")), state="open", head=head, base=base, labels=[],
                                     merged=False, user="bot")
    return 201, pr_answer(m, m["pulls"][str(m["seq"])])


def branch_rules(sv, v, m, query, body, name):
    """GET rules/branches/B: the rules of the rulesets that apply to the branch, a list; [] when none does
    (fixtures/github/rest-branch-rules.json, https://docs.github.com/rest/repos/rules#get-rules-for-a-branch)."""
    return 200, list((m.get("rules") or {}).get(name, []))


def request_reviewers(sv, v, m, query, body, n):
    """POST pulls/N/requested_reviewers {reviewers: [...]}: 201 with the pull request, its requested_reviewers listing each login
    (https://docs.github.com/rest/pulls/review-requests#request-reviewers-for-a-pull-request)."""
    p = need_pull(m, n)
    asked = body.get("reviewers[]") or body.get("reviewers") or []
    asked = [asked] if isinstance(asked, str) else list(asked)
    if not asked:
        raise invalid("Validation Failed", [dict(resource="PullRequest", field="reviewers", code="missing")])
    p.setdefault("requested_reviewers", [])
    p["requested_reviewers"] += [a for a in asked if a not in p["requested_reviewers"]]
    return 201, pr_answer(m, p)


def patch_pull(sv, v, m, query, body, n):
    p = need_pull(m, n)
    # https://docs.github.com/en/rest/pulls/pulls#update-a-pull-request : title, body, state (open|closed), base, maintainer_can_modify
    for key in body:
        if key not in ("title", "body", "state", "base", "maintainer_can_modify"):
            raise invalid("Validation Failed", [dict(resource="PullRequest", field=key, code="invalid")])
    if "state" in body and body["state"] not in ("open", "closed"):
        raise invalid("Validation Failed", [dict(resource="PullRequest", field="state", code="invalid")])
    if "base" in body and body["base"] not in m["branches"]:
        raise invalid("Validation Failed", [dict(resource="PullRequest", field="base", code="invalid")])
    if p.get("merged"):
        raise invalid("Validation Failed", [dict(resource="PullRequest", code="custom", message="Pull request is merged")]) if "state" in body else None
    for key in ("title", "body", "state", "base"):
        if key in body:
            p[key] = body[key]
    return 200, pr_answer(m, p)


def branch_answer(m, name):
    b = m["branches"].get(name)
    if not b:
        raise not_found()
    return expand(fixture("rest-branch"), dict(name=name, commit=dict(sha=b["sha"])))


def get_branch(sv, v, m, query, body, name):
    return 200, branch_answer(v, name)


def rename_branch(sv, v, m, query, body, name):
    """https://docs.github.com/en/rest/branches/branches#rename-a-branch : 201 the renamed branch; 403, 404, 422 (validation
    failed, or the endpoint has been spammed). The docs say nothing about a name containing a slash; the stub accepts the
    raw and the encoded form unless `slash_policy` is "encoded"."""
    if name not in m["branches"]:
        raise not_found()
    new = body.get("new_name")
    if not isinstance(new, str) or not new or new.endswith("/") or " " in new or ".." in new:
        raise invalid("Validation Failed", [dict(resource="Repository", field="new_name", code="invalid")])
    if new in m["branches"]:
        raise invalid("Validation Failed", [dict(resource="Repository", field="new_name", code="already_exists",
                                                 message="Branch %s already exists" % new)])
    m["branches"][new] = m["branches"].pop(name)
    for p in m["pulls"].values():
        if p["head"] == name and p["state"] == "open":
            p["head"] = new
        if p["base"] == name and p["state"] == "open":
            p["base"] = new
    if m["default"] == name:
        m["default"] = new
    return 201, branch_answer(m, new)


def ref_answer(m, kind, name, sha, typ="commit"):
    return expand(fixture("rest-git-ref"), dict(ref="refs/%s/%s" % (kind, name),
                  object=dict(sha=sha, type=typ, url="https://api.github.example/git/%ss/%s" % (typ, sha))))


def get_head_ref(sv, v, m, query, body, name):
    if name not in v["branches"]:
        raise not_found()
    return 200, ref_answer(v, "heads", name, v["branches"][name]["sha"])


def create_ref(sv, v, m, query, body):
    ref, sha = body.get("ref", ""), body.get("sha", "")
    if not ref.startswith("refs/heads/") or sha not in m["commits"]:
        raise invalid("Validation Failed", [dict(resource="Issue", code="invalid")]) if sha not in m["commits"] else invalid("Validation Failed")
    name = ref[len("refs/heads/"):]
    if name in m["branches"]:
        raise invalid("Reference already exists")
    m["branches"][name] = dict(sha=sha)
    return 201, ref_answer(m, "heads", name, sha)


def update_head_ref(sv, v, m, query, body, name):
    if name not in m["branches"]:
        raise not_found()
    sha = body.get("sha")
    if sha not in m["commits"]:
        raise invalid("Object does not exist")
    old = m["branches"][name]["sha"]
    if not body.get("force") and old not in ancestry(m, sha):
        raise invalid("Update is not a fast forward")
    m["branches"][name] = dict(sha=sha)
    return 200, ref_answer(m, "heads", name, sha)


def delete_head_ref(sv, v, m, query, body, name):
    if name not in m["branches"]:
        raise invalid("Reference does not exist")
    del m["branches"][name]
    return 204, None


def get_tag_ref(sv, v, m, query, body, tag):
    t = v["tags"].get(tag)
    if not t:
        raise Failure(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest/git/refs#get-a-reference", "status": "404"})
    return 200, ref_answer(v, "tags", tag, t["sha"], t["type"])


def get_tag_object(sv, v, m, query, body, sha):
    """https://docs.github.com/en/rest/git/tags#get-a-tag : tag, sha, url, message, tagger, object{type,sha,url}, verification."""
    t = v["tag_objects"].get(sha)
    if not t:
        raise Failure(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest/git/tags#get-a-tag", "status": "404"})
    return 200, {"node_id": "TAGNODE", "tag": t["tag"], "sha": sha, "url": "https://api.github.example/git/tags/" + sha,
                 "message": "text", "tagger": {"name": "n", "email": "e", "date": "2026-01-01T00:00:00Z"},
                 "object": {"type": "commit", "sha": t["target"], "url": "https://api.github.example/git/commits/" + t["target"]},
                 "verification": {"verified": False, "reason": "unsigned", "signature": None, "payload": None, "verified_at": None}}


def latest_release(sv, v, m, query, body):
    if not v["releases"]:
        raise Failure(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest/releases/releases#get-the-latest-release", "status": "404"})
    r = v["releases"][0]
    return 200, expand(fixture("rest-release-latest")[0] if isinstance(fixture("rest-release-latest"), list) else fixture("rest-release-latest"),
                       dict(tag_name=r["tag"], name=r["tag"], assets=[]))


def get_commit(sv, v, m, query, body, ref):
    sha = v["branches"][ref]["sha"] if ref in v["branches"] else ref
    if ref in v["tags"] and ref not in v["branches"]:
        t = v["tags"][ref]
        sha = v["tag_objects"][t["sha"]]["target"] if t["type"] == "tag" else t["sha"]
    if sha not in v["commits"]:
        raise Failure(422, {"message": "No commit found for SHA: " + ref, "documentation_url": "https://docs.github.com/rest/commits/commits#get-a-commit", "status": "422"})
    return 200, {"sha": sha, "node_id": "C_" + sha[:8], "parents": [{"sha": p} for p in v["commits"][sha]["parents"]],
                 "commit": {"message": v["commits"][sha]["message"]}, "files": v["commits"][sha]["files"]}


def ancestry(m, sha):
    seen, todo = set(), [sha]
    while todo:
        s = todo.pop()
        if s in seen or s not in m["commits"]:
            continue
        seen.add(s)
        todo.extend(m["commits"][s]["parents"])
    return seen


def compare(sv, v, m, query, body, spec):
    base, _, head = spec.partition("...")
    resolve = lambda r: v["branches"][r]["sha"] if r in v["branches"] else r
    base, head = resolve(base), resolve(head)
    if base not in v["commits"] or head not in v["commits"]:
        raise Failure(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest/commits/commits#compare-two-commits", "status": "404"})
    ahead = [s for s in ancestry(v, head) if s not in ancestry(v, base)]
    behind = [s for s in ancestry(v, base) if s not in ancestry(v, head)]
    files, seen = [], set()
    for sha in sorted(ahead, key=lambda s: len(ancestry(v, s))):
        for f in v["commits"][sha]["files"]:
            if f["filename"] not in seen:
                seen.add(f["filename"])
                files.append(f)
    status = "identical" if not ahead and not behind else "ahead" if ahead and not behind else "behind" if behind and not ahead else "diverged"
    template = fixture("rest-compare")
    commit_template = template["commits"][0]
    file_template = template["files"][0]
    return 200, expand(template, dict(status=status, ahead_by=len(ahead), behind_by=len(behind), total_commits=len(ahead),
                                      commits=[dict(sha=s, commit=dict(message=v["commits"][s].get("message", "commit"))) for s in ahead[: int(query.get("per_page", 250))]],
                                      files=[{k: f.get(k, file_template[k]) for k in file_template} for f in files]))


def check_runs(sv, v, m, query, body, sha):
    rows = v["checks"].get(sha, [])
    template = fixture("rest-check-runs")
    return 200, expand(template, dict(total_count=len(rows), check_runs=[dict(
        id=r["id"], name=r["name"], status=r.get("status", "completed"), conclusion=r.get("conclusion", "success"),
        head_sha=sha) for r in rows]))


def get_issue(sv, v, m, query, body, n):
    if str(n) not in v["issues"]:
        raise not_found()
    return 200, issue_answer(v, n)


def patch_issue(sv, v, m, query, body, n):
    i = m["issues"].get(str(n))
    if not i:
        raise not_found()
    for key in ("title", "body", "state"):
        if key in body:
            i[key] = body[key]
    if "labels" in body:
        i["labels"] = list(body["labels"])
    return 200, issue_answer(m, n)


def issue_comments(sv, v, m, query, body, n):
    rows = v["comments"].get(str(n), [])
    template = fixture("rest-issue-comments")[0]
    return 200, [expand(template, dict(id=c["id"], body=c["body"], user=dict(login=c["user"]))) for c in rows]


def add_comment(sv, v, m, query, body, n):
    if str(n) not in m["issues"] and str(n) not in m["pulls"]:
        raise not_found()
    if not body.get("body"):
        raise invalid("Validation Failed", [dict(resource="IssueComment", code="missing_field", field="body")])
    m["seq"] += 1
    row = dict(id=m["seq"], body=body["body"], user="bot")
    m["comments"].setdefault(str(n), []).append(row)
    return 201, expand(fixture("rest-issue-comments")[0], dict(id=row["id"], body=row["body"], user=dict(login="bot")))


def reply_comment(sv, v, m, query, body, pr, comment):
    """https://docs.github.com/en/rest/pulls/comments#create-a-reply-for-a-review-comment : 201 the new review comment; 404 for a
    comment that is not on that pull request; 422 for a body that is missing."""
    for t in m["threads"].get(str(pr), []):
        if t["comments"] and t["comments"][0]["dbid"] == comment:
            if not body.get("body"):
                raise invalid("Validation Failed", [dict(resource="PullRequestReviewComment", code="missing_field", field="body")])
            t["comments"].append(dict(author="bot", body=body["body"], id="%s_r%d" % (t["id"], len(t["comments"])),
                                      dbid=t["comments"][0]["dbid"] + len(t["comments"])))
            c = t["comments"][-1]
            return 201, {"id": c["dbid"], "node_id": c["id"], "pull_request_review_id": 1, "path": t["path"], "body": c["body"],
                         "user": {"login": "bot"}, "in_reply_to_id": comment, "created_at": "2026-01-01T00:00:00Z",
                         "updated_at": "2026-01-01T00:00:00Z", "html_url": "https://github.com/%s/pull/%d#discussion_r%d" % (m["slug"], pr, c["dbid"])}
    raise not_found()


def get_parent(sv, v, m, query, body, n):
    i = v["issues"].get(str(n))
    if not i or not i["parent"]:
        raise Failure(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest/issues/sub-issues#get-parent-issue", "status": "404"})
    return 200, issue_answer(v, i["parent"], "rest-issue-parent")


def list_sub_issues(sv, v, m, query, body, n):
    if str(n) not in v["issues"]:
        raise not_found()
    return 200, [issue_answer(v, k["number"], "rest-sub-issues") for k in sorted(v["issues"].values(), key=lambda x: x["number"])
                 if k["parent"] == n]


def add_sub_issue(sv, v, m, query, body, n):
    """https://docs.github.com/en/rest/issues/sub-issues#add-sub-issue : body sub_issue_id (the issue's id, not number), replace_parent."""
    parent = m["issues"].get(str(n))
    child = next((i for i in m["issues"].values() if i["iid"] == body.get("sub_issue_id")), None)
    if not parent or not child:
        raise not_found()
    if child["parent"] and child["parent"] != n and not body.get("replace_parent"):
        raise invalid("Validation Failed", [dict(resource="Issue", code="custom", message="Sub-issue already has a parent")])
    child["parent"] = n
    return 201, issue_answer(m, n)


def remove_sub_issue(sv, v, m, query, body, n):
    child = next((i for i in m["issues"].values() if i["iid"] == body.get("sub_issue_id")), None)
    if not child or child["parent"] != n:
        raise not_found()
    child["parent"] = None
    return 200, issue_answer(m, n)


def list_blocked_by(sv, v, m, query, body, n):
    i = v["issues"].get(str(n))
    if not i:
        raise not_found()
    return 200, [issue_answer(v, b, "rest-sub-issues") for b in i["blocked_by"] if str(b) in v["issues"]]


def add_blocked_by(sv, v, m, query, body, n):
    """https://docs.github.com/en/rest/issues/issue-dependencies#add-a-dependency-an-issue-is-blocked-by : body issue_id."""
    i = m["issues"].get(str(n))
    other = next((x for x in m["issues"].values() if x["iid"] == body.get("issue_id")), None)
    if not i:
        raise not_found()
    if not other:
        raise invalid("Validation Failed", [dict(resource="Issue", code="invalid", field="issue_id")])
    if other["number"] in i["blocked_by"]:
        raise invalid("Validation Failed", [dict(resource="Issue", code="custom", message="Issue is already blocked by this issue")])
    i["blocked_by"].append(other["number"])
    return 201, issue_answer(m, n)


def remove_blocked_by(sv, v, m, query, body, n, issue_id):
    i = m["issues"].get(str(n))
    other = next((x for x in m["issues"].values() if x["iid"] == int(issue_id)), None)
    if not i or not other or other["number"] not in i["blocked_by"]:
        raise not_found()
    i["blocked_by"].remove(other["number"])
    return 200, issue_answer(m, n)


def rerun_failed(sv, v, m, query, body, run):
    if not any(r.get("run") == int(run) for rows in m["checks"].values() for r in rows):
        raise not_found()
    m["reruns"].append(int(run))
    return 201, {}


ROUTES = [
    (("GET", r"pulls/(\d+)"), get_pull), (("GET", r"pulls"), list_pulls), (("POST", r"pulls"), create_pull),
    (("GET", r"rules/branches/(.+)"), branch_rules), (("PATCH", r"pulls/(\d+)"), patch_pull), (("POST", r"pulls/(\d+)/requested_reviewers"), request_reviewers),
    (("GET", r"branches/(.+)/rename"), lambda *a: (_ for _ in ()).throw(not_found())),
    (("POST", r"branches/(.+)/rename"), rename_branch), (("GET", r"branches/(.+)"), get_branch),
    (("GET", r"git/ref/heads/(.+)"), get_head_ref), (("POST", r"git/refs"), create_ref),
    (("PATCH", r"git/refs/heads/(.+)"), update_head_ref), (("DELETE", r"git/refs/heads/(.+)"), delete_head_ref),
    (("GET", r"git/ref/tags/(.+)"), get_tag_ref), (("GET", r"git/tags/([0-9a-f]{40})"), get_tag_object),
    (("GET", r"releases/latest"), latest_release), (("GET", r"commits/([^/]+)"), get_commit),
    (("GET", r"compare/(.+)"), compare), (("GET", r"commits/([^/]+)/check-runs"), check_runs),
    (("GET", r"issues/(\d+)"), get_issue), (("PATCH", r"issues/(\d+)"), patch_issue),
    (("GET", r"issues/(\d+)/comments"), issue_comments), (("POST", r"issues/(\d+)/comments"), add_comment),
    (("POST", r"pulls/(\d+)/comments/(\d+)/replies"), reply_comment), (("GET", r"issues/(\d+)/parent"), get_parent), (("GET", r"issues/(\d+)/sub_issues"), list_sub_issues),
    (("POST", r"issues/(\d+)/sub_issues"), add_sub_issue), (("DELETE", r"issues/(\d+)/sub_issue"), remove_sub_issue),
    (("GET", r"issues/(\d+)/dependencies/blocked_by"), list_blocked_by),
    (("POST", r"issues/(\d+)/dependencies/blocked_by"), add_blocked_by),
    (("DELETE", r"issues/(\d+)/dependencies/blocked_by/(\d+)"), remove_blocked_by),
    (("POST", r"actions/runs/(\d+)/rerun-failed-jobs"), rerun_failed),
]


# ---------------------------------------------------------------------------------------------------------------------
# GraphQL
# ---------------------------------------------------------------------------------------------------------------------
from github_graphql import graphql  # noqa: E402  (the executor lives beside this file)


def main(argv):
    path = os.environ["GH_STUB_STATE"]
    with open(path, "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        state = json.load(handle)
        out, err, code, row = dispatch(state, argv)
        if row:
            row["n"] = len(state["log"]) + 1
            state["log"].append(row)
        handle.seek(0)
        handle.truncate()
        json.dump(state, handle)
    trace = os.environ.get("GH_STUB_TRACE")
    if trace and code:
        # a debugging aid for the pipeline rehearsal: every call the stub refused, with its answer
        with open(trace, "a") as handle:
            handle.write(json.dumps(dict(argv=[a[:200] for a in argv], code=code, err=err[:300], out=out[:300])) + "\n")
    sys.stdout.write(out)
    sys.stderr.write(err)
    sys.exit(code)


def read_git(m):
    """Copy the heads and the commit graph of the attached bare repository into the model (branches are replaced by what git holds)."""
    git = ["git", "--git-dir", m["git"]]
    out = lambda *a: subprocess.run(git + list(a), capture_output=True, text=True, check=True).stdout
    m["branches"] = {}
    for line in out("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads").splitlines():
        name, _, sha = line.partition(" ")
        m["branches"][name] = dict(sha=sha)
    for line in out("log", "--all", "--format=%H %P").splitlines():
        sha, *parents = line.split()
        if sha not in m["commits"]:
            names = out("show", "--name-only", "--format=", sha).split()
            m["commits"][sha] = dict(parents=parents, message=out("log", "-1", "--format=%B", sha).rstrip("\n"),
                                     files=[dict(filename=n) for n in names])
    # GitHub keeps refs/pull/N/head at the head of each pull request, which the process fetches to verify a head
    for number, p in m["pulls"].items():
        head = m["branches"].get(p["head"], {}).get("sha")
        if head and p["state"] == "open":
            subprocess.run(git + ["update-ref", "refs/pull/%s/head" % number, head], capture_output=True)


def dispatch(state, argv):
    if state["m"].get("git") and state["switches"].get("live_git"):
        read_git(state["m"])     # a stub in front of a real origin: every request sees what has been pushed so far
    if not argv:
        return "", "gh stub: no command\n", 1, None
    if argv[0] == "api":
        return api(state, argv[1:])
    if argv[0] == "auth" and argv[1:2] == ["status"]:
        return "", "Logged in to github.com account bot\n", 0, None
    from github_cli import command
    return command(state, argv)
