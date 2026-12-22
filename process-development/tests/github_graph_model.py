"""The objects GitHub's GraphQL API serves, built from the stub's repository model (tests/github_stub.py).

Each object is a dict of fields; a callable field takes the field's arguments; a `Conn` is a connection. A field that is
absent here is an `undefinedField` error to the query that asks for it, so add what a new query needs (and a recording
of the real shape to fixtures/github/ with a contract check). Shapes: recordings gq-*.json; mutations follow
https://docs.github.com/en/graphql/reference/mutations ."""
import json

from github_graphql import Conn
from github_stub import Failure, invalid, sha_for


class Missing(Exception):
    kind = "NOT_FOUND"


def login(name):
    return {"__typename": "User", "login": name}


class Model:
    def __init__(self, state, write):
        self.state = state
        self.m = state["m"] if write or not (state["stale"] > 0 and state["snapshot"] is not None) else state["snapshot"]
        if not write and state["stale"] > 0 and state["snapshot"] is not None:
            state["stale"] -= 1
        self.write = write

    # -- roots ----------------------------------------------------------------------------------------------------
    def root(self, op):
        if op == "mutation":
            return self.mutations()
        return {"repository": self.repository, "node": self.node, "viewer": lambda a: login("bot"),
                "repositoryOwner": self.owner, "search": self.search, "organization": self.owner, "user": self.owner, "rateLimit": self.rate_limit()}

    def search(self, args):
        """search(query:, type: ISSUE, first:): the pull requests and issues of the repository the qualifiers name
        (`repo:R`, `is:pr`/`is:issue`, `head:PREFIX`); nodes are the same objects the repository's own fields give."""
        m = self.m
        words = (args.get("query") or "").split()
        qualifiers = [w.partition(":")[::2] for w in words if ":" in w]
        want = dict(qualifiers)
        if want.get("repo") not in (None, m["slug"]):
            return Conn()
        rows = []
        if want.get("is") != "issue":
            rows += [self.pull(p["number"]) for p in sorted(m["pulls"].values(), key=lambda p: -p["number"])
                     if p["head"].startswith(want.get("head", ""))]
        if want.get("is") != "pr" and "head" not in want:
            rows += [self.issue(i["number"]) for i in sorted(m["issues"].values(), key=lambda i: -i["number"])]
        return Conn(rows)

    def rate_limit(self):
        """rateLimit as recorded (fixtures/github/gq-rate-limit.json): a full hourly budget, one point per request."""
        return {"__typename": "RateLimit", "limit": 10000, "cost": 1, "remaining": 9607, "used": 393, "nodeCount": 0,
                "resetAt": "2026-12-22T08:06:27Z"}

    def owner(self, args):
        m = self.m
        if args.get("login") not in (m["project"]["owner"], m["slug"].split("/")[0]):
            return None
        out = login(args["login"])
        out["__implements__"] = ["ProjectV2Owner", "RepositoryOwner"]
        out["projectV2"] = lambda a: self.project() if a.get("number") == m["project"]["number"] else None
        return out

    def repository(self, args):
        m = self.m
        if "%s/%s" % (args.get("owner"), args.get("name")) != m["slug"]:
            return Missing("Could not resolve to a Repository with the name '%s/%s'." % (args.get("owner"), args.get("name")))
        return {"__typename": "Repository", "id": "R_1", "name": m["slug"].split("/")[1], "nameWithOwner": m["slug"],
                "owner": login(m["slug"].split("/")[0]), "defaultBranchRef": {"__typename": "Ref", "name": m["default"], "target": self.commit(m["branches"][m["default"]]["sha"])},
                "issueOrPullRequest": lambda a: self.pull(a["number"]) if str(a["number"]) in m["pulls"] else self.issue(a["number"])
                if str(a["number"]) in m["issues"] else Missing("Could not resolve to an issue or pull request with the number of %s." % a["number"]),
                "pullRequest": lambda a: self.pull(a["number"]) if str(a["number"]) in m["pulls"] else Missing(
                    "Could not resolve to a PullRequest with the number of %s." % a["number"]),
                "issue": lambda a: self.issue(a["number"]) if str(a["number"]) in m["issues"] else Missing(
                    "Could not resolve to an Issue with the number of %s." % a["number"]),
                "issues": self.issues, "pullRequests": self.pulls}

    def issues(self, args):
        states = args.get("states")
        states = [states] if isinstance(states, str) else states
        rows = [i for i in sorted(self.m["issues"].values(), key=lambda i: i["number"])
                if not states or i["state"].upper() in states]
        return Conn(self.issue(i["number"]) for i in rows)

    def commit(self, sha):
        from github_stub import ancestry
        if not sha:
            return None
        tree = sha_for("tree:" + json.dumps(sorted((f["filename"], f.get("patch", "")) for s in sorted(ancestry(self.m, sha))
                                                  for f in self.m["commits"][s]["files"])))
        return {"__typename": "Commit", "oid": sha, "tree": {"oid": tree}}

    def pulls(self, args):
        states = args.get("states")
        states = [states] if isinstance(states, str) else states
        rows = [p for p in sorted(self.m["pulls"].values(), key=lambda p: -p["number"])
                if (not states or self.pr_state(p) in states)
                and (not args.get("headRefName") or p["head"] == args["headRefName"])
                and (not args.get("baseRefName") or p["base"] == args["baseRefName"])]
        return Conn(self.pull(p["number"]) for p in rows)

    def node(self, args):
        wanted = args.get("id")
        m = self.m
        if wanted == m["project"]["id"]:
            return self.project()
        for rows in m["threads"].values():
            for t in rows:
                if t["id"] == wanted:
                    return self.thread(t)
        for i in m["issues"].values():
            if i["node"] == wanted:
                return self.issue(i["number"])
        for number, item in m["project"]["items"].items():
            if item["id"] == wanted:
                return self.item(number)
        return Missing("Could not resolve to a node with the global id of '%s'" % wanted)

    # -- objects --------------------------------------------------------------------------------------------------
    @staticmethod
    def pr_state(p):
        return "MERGED" if p.get("merged") else p["state"].upper()

    def pull(self, number):
        m = self.m
        p = m["pulls"][str(number)]
        head = m["branches"].get(p["head"], {}).get("sha") or p.get("head_sha")
        base = m["branches"].get(p["base"], {}).get("sha")
        return {"__typename": "PullRequest", "id": "PR_%d" % number, "number": number, "title": p["title"], "body": p["body"],
                "state": self.pr_state(p), "isDraft": p["draft"], "merged": bool(p.get("merged")), "headRefName": p["head"],
                "baseRefName": p["base"], "headRefOid": head, "baseRefOid": base, "mergeable": "MERGEABLE",
                "url": "https://github.example/%s/pull/%d" % (m["slug"], number), "author": login(p.get("user", "bot")),
                "updatedAt": "2026-01-01T00:00:00Z", "createdAt": "2026-01-01T00:00:00Z",
                "headRepository": {"__typename": "Repository", "nameWithOwner": p.get("head_repo", m["slug"])},
                "headRef": {"__typename": "Ref", "name": p["head"], "target": self.commit(head)} if p["head"] in m["branches"] else None,
                "baseRef": {"__typename": "Ref", "name": p["base"], "target": self.commit(base)} if p["base"] in m["branches"] else None,
                "mergeCommit": {"__typename": "Commit", "oid": p["merge_commit"]} if p.get("merge_commit") else None,
                "labels": Conn({"name": n} for n in p["labels"]),
                "repository": {"__typename": "Repository", "nameWithOwner": m["slug"]},
                "commits": lambda a: Conn([{"__typename": "PullRequestCommit", "commit": self.status_commit(head)}]),
                "reviews": lambda a: Conn(({"__typename": "PullRequestReview", "id": r["id"], "state": r["state"], "body": r["body"],
                                           "submittedAt": r["submittedAt"], "author": login(r["author"]), "databaseId": 900000 + i, "authorAssociation": "MEMBER",
                                           "url": "https://github.example/%s/pull/%d#pullrequestreview-%d" % (m["slug"], number, i),
                                           "commit": {"__typename": "Commit", "oid": r["commit"] or head}}
                                          for i, r in enumerate(m["reviews"].get(str(number), []), 1)
                                          if not a.get("author") or r["author"] == a["author"])),
                "reviewThreads": lambda a: Conn(self.thread(t) for t in m["threads"].get(str(number), [])),
                "files": lambda a: Conn({"__typename": "PullFile", "path": n} for n in self.changed_files(head, base)),
                "closingIssuesReferences": lambda a: Conn(self.issue(i["number"]) for i in self.closing(p)),
                "comments": Conn({"__typename": "IssueComment", "body": c["body"], "author": login(c["user"]),
                                   "createdAt": c.get("created", "2026-01-01T00:00:00Z"),
                                   "url": "https://github.example/%s/pull/%d#issuecomment-%s" % (m["slug"], number, c["id"])}
                                 for c in m["comments"].get(str(number), []))}

    def changed_files(self, head, base):
        """The paths the commits of the head that the base lacks changed, as a pull request's files list them."""
        from github_stub import ancestry
        if not head or head not in self.m["commits"]:
            return []
        names = []
        for sha in sorted(ancestry(self.m, head) - (ancestry(self.m, base) if base else set()), key=lambda s: len(ancestry(self.m, s))):
            names += [f["filename"] for f in self.m["commits"][sha]["files"] if f["filename"] not in names]
        return names

    def status_commit(self, sha):
        """A commit with its status check rollup (statusCheckRollup is null for a commit no check ran on, as on GitHub)."""
        runs = self.m["checks"].get(sha, [])
        base = {"__typename": "Commit", "oid": sha}
        if not runs:
            return dict(base, statusCheckRollup=None)
        def state(r):
            if r.get("status", "completed") != "completed":
                return "PENDING"
            return "SUCCESS" if r.get("conclusion", "success") in ("success", "skipped", "neutral") else "FAILURE"
        states = [state(r) for r in runs]
        rollup = "FAILURE" if "FAILURE" in states else "PENDING" if "PENDING" in states else "SUCCESS"
        nodes = Conn({"__typename": "CheckRun", "id": "CR_%s" % r["id"], "databaseId": r["id"], "name": r["name"],
                      "status": r.get("status", "completed").upper(), "conclusion": r.get("conclusion", "success").upper() if r.get("status", "completed") == "completed" else None,
                      "checkSuite": {"__typename": "CheckSuite", "id": "CS_%s" % r["id"], "workflowRun": {
                          "__typename": "WorkflowRun", "id": "WFR_%s" % r.get("run", 1), "databaseId": r.get("run", 1), "runAttempt": 1,
                          "workflow": {"__typename": "Workflow", "name": r.get("workflow", "CI")}}}} for r in runs)
        return dict(base, statusCheckRollup={"__typename": "StatusCheckRollup", "state": rollup, "contexts": nodes})

    def closing(self, p):
        return [i for i in self.m["issues"].values() if i["number"] in p.get("closes", [])]

    def thread(self, t):
        return {"__typename": "PullRequestReviewThread", "id": t["id"], "isResolved": t["isResolved"],
                "isOutdated": t["isOutdated"], "diffSide": t.get("diffSide", "RIGHT"), "startDiffSide": None, "path": t["path"], "line": t["line"], "startLine": t["startLine"],
                "originalLine": t["originalLine"], "originalStartLine": t["startLine"],
                "pullRequest": lambda a: self.pull(t["pr"]),
                "comments": Conn({"__typename": "PullRequestReviewComment", "id": c["id"], "body": c["body"], "fullDatabaseId": c["dbid"],
                                  "databaseId": c["dbid"], "author": login(c["author"]), "path": t["path"],
                                  "createdAt": c.get("created", "2026-01-01T00:00:00Z"), "url": "https://github.example/%s/pull/%d#discussion_r%d" % (self.m["slug"], t["pr"], c["dbid"])} for c in t["comments"])}

    def issue(self, number):
        m = self.m
        i = m["issues"][str(number)]
        pulls = lambda: [self.pull(p["number"]) for p in m["pulls"].values() if number in p.get("closes", [])]
        out = {"__typename": "Issue", "id": i["node"], "number": number, "title": i["title"], "body": i["body"],
               "state": i["state"].upper(), "createdAt": i["created"], "updatedAt": i["created"], "closedAt": None,
               "url": "https://github.example/%s/issues/%d" % (m["slug"], number),
               "repository": {"__typename": "Repository", "nameWithOwner": m["slug"], "name": m["slug"].split("/")[1]},
               "labels": Conn({"name": n} for n in i["labels"]), "issueType": {"name": i["type"]} if i["type"] else None,
               "closedByPullRequestsReferences": lambda a: Conn(pulls()),
               "assignees": Conn(), "author": login("bot"), "milestone": None,
               "comments": Conn({"__typename": "IssueComment", "id": c["id"], "body": c["body"], "author": login(c["user"]),
                                  "createdAt": c.get("created", "2026-01-01T00:00:00Z"),
                                  "url": "https://github.example/%s/issues/%d#issuecomment-%s" % (m["slug"], number, c["id"])}
                                for c in m["comments"].get(str(number), [])),
               "projectItems": lambda a: Conn(self.item(str(number)) for _ in [0] if str(number) in m["project"]["items"])}
        out["id"] = i["node"]
        out["parent"] = lambda a: self.issue(i["parent"]) if i["parent"] else None
        out["blockedBy"] = lambda a: Conn(self.issue(b) for b in i["blocked_by"] if str(b) in m["issues"])
        out["blocking"] = lambda a: Conn(self.issue(o["number"]) for o in sorted(m["issues"].values(), key=lambda x: x["number"]) if number in o["blocked_by"])
        out["subIssues"] = lambda a: Conn(self.issue(o["number"]) for o in sorted(m["issues"].values(), key=lambda x: x["number"]) if o["parent"] == number)
        return out

    def issue_ref(self, number):
        return self.issue(number)

    def project(self):
        m = self.m
        p = m["project"]

        def items(args):
            keep = [n for n, it in sorted(p["items"].items(), key=lambda kv: int(kv[0]))]
            wanted = args.get("query")
            if wanted:
                found = __import__("re").fullmatch(r'\s*"?[Ss]tatus"?:\s*"?(.*?)"?\s*', wanted)
                if found:
                    keep = [n for n in keep if p["items"][n]["status"] == found.group(1)]
            return Conn(self.item(n) for n in keep)
        return {"__typename": "ProjectV2", "id": p["id"], "number": p["number"], "title": "Board", "items": items,
                "field": lambda a: self.iteration_field() if a["name"] == "Iteration" else {
                    "__typename": "ProjectV2SingleSelectField", "id": "F_" + a["name"], "name": a["name"],
                    "options": [{"id": oid, "name": name} for name, oid in p["options"].items()]}}

    def iteration_field(self):
        its = self.m["project"]["iterations"]
        return {"__typename": "ProjectV2IterationField", "id": "F_Iteration", "name": "Iteration",
                "configuration": {"iterations": [dict(it) for it in its], "completedIterations": []}}

    def item(self, number):
        m = self.m
        it = m["project"]["items"][str(number)]

        def field(args):
            if args["name"] == m["project"]["statusField"]:
                if it["status"] is None:
                    return None
                return {"__typename": "ProjectV2ItemFieldSingleSelectValue", "name": it["status"], "updatedAt": it.get("status_at", "2026-01-01T00:00:00Z"),
                        "creator": login(it["status_by"]), "optionId": m["project"]["options"].get(it["status"])}
            if args["name"] == "Iteration":
                return {"__typename": "ProjectV2ItemFieldIterationValue", "iterationId": it["iteration"],
                        "title": next((i["title"] for i in m["project"]["iterations"] if i["id"] == it["iteration"]), it["iteration"]),
                        "startDate": "2026-01-01", "duration": 14} if it.get("iteration") else None
            return None
        return {"__typename": "ProjectV2Item", "id": it["id"], "isArchived": it["archived"], "fieldValueByName": field,
                "content": lambda a: self.issue(int(number)), "project": lambda a: dict(self.project(), owner=dict(login(m["project"]["owner"]), __typename="Organization",
                                                                     __implements__=["ProjectV2Owner"]))}

    # -- mutations ------------------------------------------------------------------------------------------------
    def mutations(self):
        m = self.m
        pr_for = {}

        def resolve(a, resolved):
            tid = a["input"]["threadId"] if "input" in a and "threadId" in a["input"] else a.get("id")
            for rows in m["threads"].values():
                for t in rows:
                    if t["id"] == tid:
                        t["isResolved"] = resolved
                        return {"thread": self.thread(t)}
            return Missing("Could not resolve to a node with the global id of '%s'" % tid)

        def status_write(a):
            args = a.get("input") or a
            item = next((n for n, it in m["project"]["items"].items() if it["id"] == args.get("itemId", args.get("item"))), None)
            if args.get("projectId", args.get("project")) != m["project"]["id"] or item is None:
                return Missing("Could not resolve to a node with the global id of '%s'" % args.get("itemId", args.get("item")))
            it = m["project"]["items"][item]
            name = next((n for n, oid in m["project"]["options"].items() if oid == args.get("option") or oid == (args.get("value") or {}).get("singleSelectOptionId")), None)
            iteration = args.get("iteration") or (args.get("value") or {}).get("iterationId")
            if name is not None:
                # GitHub keeps the creator of a field value as its first writer; a later write by another login
                # does not change it.
                if it["status"] is None:
                    it["status_by"] = "bot"
                it["status"] = name
            elif iteration is not None:
                it["iteration"] = iteration
            return {"projectV2Item": {"__typename": "ProjectV2Item", "id": it["id"]}}

        def clear(a):
            args = a.get("input") or a
            item = next((n for n, it in m["project"]["items"].items() if it["id"] == args.get("itemId", args.get("item"))), None)
            if item is None:
                return Missing("Could not resolve to a node with the global id of '%s'" % args.get("itemId", args.get("item")))
            m["project"]["items"][item]["iteration"] = None
            return {"projectV2Item": {"__typename": "ProjectV2Item", "id": m["project"]["items"][item]["id"]}}

        def reply(a):
            args = a["input"]
            for rows in m["threads"].values():
                for t in rows:
                    if t["id"] == args["pullRequestReviewThreadId"]:
                        t["comments"].append(dict(author="bot", body=args["body"], id="PRRC_%s_%d" % (t["id"], len(t["comments"]))))
                        return {"comment": {"__typename": "PullRequestReviewComment", "id": t["comments"][-1]["id"], "body": args["body"]}}
            return Missing("Could not resolve to a node with the global id of '%s'" % args["pullRequestReviewThreadId"])

        def create_issue(a):
            args = a["input"]
            m["seq"] += 1
            n = m["seq"]
            m["issues"][str(n)] = dict(number=n, title=args["title"], body=args.get("body", ""), type=None, parent=None, state="open",
                                       blocked_by=[], labels=[], node="I_%d" % n, iid=n + 5000, created="2026-01-01T00:00:00Z")
            return {"issue": self.issue_ref(n)}

        def add_sub(a):
            args = a["input"]
            parent = next((i for i in m["issues"].values() if i["node"] == args["issueId"]), None)
            child = next((i for i in m["issues"].values() if i["node"] == args["subIssueId"]), None)
            if not parent or not child:
                return Missing("Could not resolve to an Issue")
            child["parent"] = parent["number"]
            return {"issue": self.issue_ref(parent["number"])}
        def remove_blocked(a):
            args = a["input"]
            blocked = next((i for i in m["issues"].values() if i["node"] == args["issueId"]), None)
            blocker = next((i for i in m["issues"].values() if i["node"] == args["blockingIssueId"]), None)
            if not blocked or not blocker:
                return Missing("Could not resolve to an Issue")
            if blocker["number"] in blocked["blocked_by"]:
                blocked["blocked_by"].remove(blocker["number"])
            return {"clientMutationId": None}

        def add_blocked(a):
            args = a["input"]
            blocked = next((i for i in m["issues"].values() if i["node"] == args["issueId"]), None)
            blocker = next((i for i in m["issues"].values() if i["node"] == args["blockingIssueId"]), None)
            if not blocked or not blocker:
                return Missing("Could not resolve to an Issue")
            if blocker["number"] not in blocked["blocked_by"]:
                blocked["blocked_by"].append(blocker["number"])
            return {"clientMutationId": None}
        return {"removeBlockedBy": remove_blocked, "addBlockedBy": add_blocked, "resolveReviewThread": lambda a: resolve(a, True), "unresolveReviewThread": lambda a: resolve(a, False),
                "updateProjectV2ItemFieldValue": status_write, "clearProjectV2ItemFieldValue": clear,
                "addPullRequestReviewThreadReply": reply, "createIssue": create_issue, "addSubIssue": add_sub}
