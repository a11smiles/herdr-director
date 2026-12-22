"""The `gh` subcommands other than `gh api` that the process uses, answered from the stub's model (tests/github_stub.py)."""
import json

from github_stub import Failure, expand, fixture, invalid, not_found, pr_answer


def command(state, argv):
    row = dict(method=" ".join(argv[:2]).upper(), path=" ".join(argv[2:]), body=None, status=200,
               write=argv[:2] in (["pr", "ready"], ["pr", "close"], ["pr", "comment"], ["issue", "comment"], ["issue", "edit"],
                                      ["pr", "edit"], ["pr", "merge"], ["project", "item-edit"], ["pr", "create"]))
    m = state["m"]
    try:
        from github_stub import Service
        Service(state).apply_faults("%s gh %s" % ("POST" if row["write"] else "GET", " ".join(argv)))
        if argv[:2] == ["pr", "edit"]:
            p = m["pulls"].get(argv[2])
            if p is None:
                return "", "GraphQL: Could not resolve to a PullRequest with the number of %s. (repository.pullRequest)\n" % argv[2], 1, row
            if "--title" in argv:
                p["title"] = argv[argv.index("--title") + 1]
            if "--body-file" in argv:
                p["body"] = open(argv[argv.index("--body-file") + 1], encoding="utf-8", newline="").read()
            if "--body" in argv:
                p["body"] = argv[argv.index("--body") + 1]
            row["body"] = dict(title=p["title"], body=p["body"])
            return "https://github.example/%s/pull/%s\n" % (m["slug"], argv[2]), "", 0, row
        if argv[:2] == ["issue", "edit"]:
            i = m["issues"].get(argv[2])
            if i is None:
                return "", "GraphQL: Could not resolve to an issue or pull request with the number of %s. (repository.issue)\n" % argv[2], 1, row
            if "--body-file" in argv:
                i["body"] = open(argv[argv.index("--body-file") + 1], encoding="utf-8", newline="").read()
            if "--title" in argv:
                i["title"] = argv[argv.index("--title") + 1]
            row["body"] = dict(title=i["title"], body=i.get("body"))
            return "https://github.example/%s/issues/%s\n" % (m["slug"], argv[2]), "", 0, row
        if argv[:2] in (["issue", "comment"], ["pr", "comment"]):
            n = argv[2]
            if n not in m["issues"] and n not in m["pulls"]:
                return "", "GraphQL: Could not resolve to an issue or pull request with the number of %s. (repository.issue)\n" % n, 1, row
            text = (open(argv[argv.index("--body-file") + 1], encoding="utf-8", newline="").read() if "--body-file" in argv
                    else argv[argv.index("--body") + 1] if "--body" in argv else "")
            m["seq"] += 1
            m["comments"].setdefault(n, []).append(dict(id=m["seq"], body=text, user="bot"))
            row["body"] = dict(body=text)
            return "https://github.example/%s/%s/%s#issuecomment-%d\n" % (m["slug"], "pull" if argv[0] == "pr" else "issues", n, m["seq"]), "", 0, row
        if argv[:2] == ["project", "item-edit"]:
            return item_edit(m, argv, row)
        if argv[:2] == ["pr", "create"]:
            return pr_create(m, argv, row)
        if argv[:2] == ["pr", "status"]:
            return pr_status(m, argv, row)
        if argv[:2] == ["stack", "view"]:
            return "", '\u2717 current branch "%s" is not part of a stack\n' % current_branch(), 1, row
        if argv[:2] == ["issue", "view"]:
            return issue_view(m, argv, row)
        if argv[:2] == ["pr", "list"]:
            return pr_list(m, argv, row)
        if argv[:2] == ["pr", "checks"]:
            return pr_checks(m, argv, row)
        if argv[:2] == ["pr", "merge"]:
            return merge(state, m, argv, row)
        if argv[:2] == ["repo", "clone"]:
            import subprocess
            if argv[2] != m["slug"] or not m.get("git"):
                return "", "GraphQL: Could not resolve to a Repository with the name '%s'. (repository)\n" % argv[2], 1, row
            extra = argv[argv.index("--") + 1:] if "--" in argv else []
            done = subprocess.run(["git", "clone", "-q", m["git"], argv[3], *extra], capture_output=True, text=True)
            return "", done.stderr, done.returncode, row
        if argv[:2] == ["project", "view"]:
            p = m["project"]
            out = expand(fixture("cli-project-view"), dict(id=p["id"], number=p["number"], owner=dict(login=p["owner"])))
            return json.dumps(out) + "\n", "", 0, row
        if argv[:2] in (["pr", "view"], ["pr", "ready"], ["pr", "close"]):
            number = next((a.rsplit("/", 1)[1] if "/pull/" in a else a for a in argv[2:] if a.isdigit() or "/pull/" in a), None)
            p = m["pulls"].get(str(number))
            if p is None:
                return "", "GraphQL: Could not resolve to a PullRequest with the number of %s. (repository.pullRequest)\n" % number, 1, row
            if argv[1] == "ready":
                p["draft"] = False
                return "", "", 0, row
            if argv[1] == "close":
                p["state"] = "closed"
                return "", "", 0, row
            wanted = argv[argv.index("--json") + 1].split(",") if "--json" in argv else []
            full = pr_answer(m, p)
            views = dict(number=p["number"], title=p["title"], body=p["body"], state=p["state"].upper(), isDraft=p["draft"],
                         headRefName=p["head"], baseRefName=p["base"], headRefOid=full["head"]["sha"], url=full["html_url"],
                         mergeable="MERGEABLE", closingIssuesReferences=closing_references(m, p))
            return json.dumps({k: views[k] for k in wanted}) + "\n", "", 0, row
    except Failure as failure:
        return "", "gh: %s\n" % failure.body.get("message"), 1, row
    return "", "gh stub: unsupported command %s\n" % " ".join(argv[:3]), 1, row


def closing_references(m, p):
    return [dict(id="I_%d" % i["number"], number=i["number"], url="https://github.com/%s/issues/%d" % (m["slug"], i["number"]),
                 repository=dict(id="R_1", name=m["slug"].split("/")[1], owner=dict(id="U_1", login=m["slug"].split("/")[0])))
            for i in m["issues"].values() if i["number"] in p.get("closes", [])]


def pr_create(m, argv, row):
    """`gh pr create --base B --title T --body-file F [--draft]` for the checkout's current branch, which must be pushed; the URL is
    printed (https://cli.github.com/manual/gh_pr_create). The issues the body closes are those a closing keyword names."""
    import re
    def flag(name):
        return argv[argv.index(name) + 1] if name in argv else None
    head = flag("--head") or current_branch()
    if head not in m["branches"]:
        return "", "aborted: you must first push the current branch to a remote, or use the --head flag\n", 1, row
    base = flag("--base") or m["default"]
    if any(p["head"] == head and p["base"] == base and p["state"] == "open" for p in m["pulls"].values()):
        return "", 'a pull request for branch "%s" into branch "%s" already exists:\nhttps://github.com/%s/pull/%s\n' % (
            head, base, m["slug"], next(p["number"] for p in m["pulls"].values() if p["head"] == head and p["state"] == "open")), 1, row
    body = open(flag("--body-file"), encoding="utf-8", newline="").read() if flag("--body-file") else (flag("--body") or "")
    closes = sorted({int(n) for n in re.findall(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*#(\d+)", body)})
    m["seq"] += 1
    number = m["seq"]
    m["pulls"][str(number)] = dict(number=number, title=flag("--title") or head, body=body, draft="--draft" in argv, state="open", head=head,
                                   base=base, labels=[], merged=False, user="bot", closes=closes)
    row["body"] = dict(head=head, base=base, title=m["pulls"][str(number)]["title"])
    return "https://github.com/%s/pull/%d\n" % (m["slug"], number), "", 0, row


def current_branch():
    import subprocess
    done = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], capture_output=True, text=True)
    return done.stdout.strip()


def pr_status(m, argv, row):
    """`gh pr status --json fields` (fixtures/github/cli-pr-status.json): the pull requests the login created and, only when the
    checkout's current branch has an open one, `currentBranch`; gh leaves that key out for a branch without a pull request."""
    wanted = argv[argv.index("--json") + 1].split(",") if "--json" in argv else ["number", "url", "state"]
    def view(p):
        full = pr_answer(m, p)
        views = dict(number=p["number"], url=full["html_url"], state="MERGED" if p.get("merged") else p["state"].upper(), title=p["title"])
        return {k: views[k] for k in wanted if k in views}
    mine = [p for p in m["pulls"].values() if p["state"] == "open" and p.get("user", "bot") == "bot"]
    out = dict(createdBy=[view(p) for p in sorted(mine, key=lambda p: -p["number"])], needsReview=[])
    branch = current_branch()
    here = next((p for p in m["pulls"].values() if p["head"] == branch and p["state"] == "open"), None)
    if here is not None:
        out["currentBranch"] = view(here)
    return json.dumps(out) + "\n", "", 0, row


def item_edit(m, argv, row):
    """`gh project item-edit --id I --project-id P --field-id F --single-select-option-id O --format json`: the item's Status
    becomes the option's name. The answer is the item as `{"id", "type"}` (https://cli.github.com/manual/gh_project_item-edit)."""
    def flag(name):
        return argv[argv.index(name) + 1] if name in argv else None
    number = next((n for n, it in m["project"]["items"].items() if it["id"] == flag("--id")), None)
    if number is None or flag("--project-id") != m["project"]["id"]:
        return "", "GraphQL: Could not resolve to a node with the global id of '%s'. (updateProjectV2ItemFieldValue)\n" % flag("--id"), 1, row
    it = m["project"]["items"][number]
    row["body"] = dict(item=it["id"], option=flag("--single-select-option-id"))
    name = next((n for n, oid in m["project"]["options"].items() if oid == flag("--single-select-option-id")), None)
    if name is None:
        return "", "GraphQL: The single select option id is invalid. (updateProjectV2ItemFieldValue)\n", 1, row
    if it["status"] is None:
        it["status_by"] = "bot"
    it["status"] = name
    return json.dumps(dict(id=it["id"], type="Issue")) + "\n", "", 0, row


def issue_view(m, argv, row):
    """`gh issue view N [--repo R] --json fields` (fixtures/github/cli-issue-view.json): the requested fields of the issue."""
    number = next((a for a in argv[2:] if a.isdigit()), None)
    i = m["issues"].get(str(number))
    if i is None:
        return "", "GraphQL: Could not resolve to an issue or pull request with the number of %s. (repository.issue)\n" % number, 1, row
    shown = "OPEN" if i["state"] == "open" else "CLOSED"
    views = dict(number=i["number"], title=i["title"], body=i["body"] or "", state=shown, closed=i["state"] != "open",
                 url="https://github.com/%s/issues/%d" % (m["slug"], i["number"]), id=i["node"], assignees=[],
                 labels=[dict(id="L_%s" % n, name=n, description="", color="ededed") for n in i["labels"]],
                 author=dict(id="U_2", is_bot=False, login="bot", name=""), createdAt=i["created"], updatedAt=i["created"],
                 stateReason="" if i["state"] == "open" else "COMPLETED")
    wanted = argv[argv.index("--json") + 1].split(",") if "--json" in argv else ["title", "body"]
    unknown = [k for k in wanted if k not in views]
    if unknown:
        return "", "Unknown JSON field: \"%s\"\n" % unknown[0], 1, row
    return json.dumps({k: views[k] for k in sorted(wanted)}) + "\n", "", 0, row


def merge(state, m, argv, row):
    """`gh pr merge N --merge|--squash|--rebase --match-head-commit SHA`: refused for a draft, a closed pull request or a head
    that is not the expected one; a merge commit on the base otherwise (made in the real repository when one is attached)."""
    p = m["pulls"].get(argv[2])
    if p is None:
        return "", "GraphQL: Could not resolve to a PullRequest with the number of %s. (repository.pullRequest)\n" % argv[2], 1, row
    head = m["branches"][p["head"]]["sha"]
    row["body"] = dict(method=[a for a in argv if a in ("--merge", "--squash", "--rebase")][0] if any(a in argv for a in ("--merge", "--squash", "--rebase")) else None,
                       match=argv[argv.index("--match-head-commit") + 1] if "--match-head-commit" in argv else None)
    if p.get("merged") or p["state"] != "open":
        return "", "X Pull request o/r#%s is not mergeable: the pull request is closed.\n" % argv[2], 1, row
    if p["draft"]:
        return "", "X Pull request o/r#%s is still a draft\n" % argv[2], 1, row
    if row["body"]["match"] and row["body"]["match"] != head:
        return "", "X Pull request o/r#%s is not mergeable: head branch was modified. Review and try the merge again.\n" % argv[2], 1, row
    base = m["branches"][p["base"]]["sha"]
    if m.get("git"):
        import subprocess
        git = ["git", "--git-dir", m["git"]]
        env = dict(__import__("os").environ, GIT_AUTHOR_NAME="gh", GIT_AUTHOR_EMAIL="gh@x", GIT_COMMITTER_NAME="gh", GIT_COMMITTER_EMAIL="gh@x")
        tree = subprocess.run(git + ["merge-tree", "--write-tree", base, head], capture_output=True, text=True, env=env)
        if tree.returncode:
            return "", "X Pull request o/r#%s is not mergeable: the merge commit cannot be cleanly created.\n" % argv[2], 1, row
        new = subprocess.run(git + ["commit-tree", tree.stdout.split()[0], "-p", base, "-p", head, "-m", "Merge pull request #%s" % argv[2]],
                             capture_output=True, text=True, check=True, env=env).stdout.strip()
        subprocess.run(git + ["update-ref", "refs/heads/" + p["base"], new], check=True)
    else:
        from github_stub import sha_for
        new = sha_for("merge:%s:%s" % (base, head))
    m["commits"][new] = dict(parents=[base, head], message="Merge pull request #%s" % argv[2], files=[])
    m["branches"][p["base"]] = dict(sha=new)
    p["merged"], p["state"], p["merge_commit"] = True, "closed", new
    # GitHub marks an open pull request merged once its head commit is reachable from its base branch.
    from github_stub import ancestry
    reach = ancestry(m, new)
    for other in m["pulls"].values():
        if other["state"] == "open" and other["base"] == p["base"] and m["branches"].get(other["head"], {}).get("sha") in reach:
            other["merged"], other["state"] = True, "closed"
    return "", "", 0, row


CHECK_STATE = {"success": ("SUCCESS", "pass"), "failure": ("FAILURE", "fail"), "cancelled": ("CANCELLED", "fail"),
               "skipped": ("SKIPPED", "skipping"), "neutral": ("NEUTRAL", "pass"), "timed_out": ("TIMED_OUT", "fail")}


def pr_checks(m, argv, row):
    """`gh pr checks N --repo R [--json fields]` of the head's check runs. Exit status as the real command: 0 all passed
    (or skipped), 1 one failed, 8 one pending, and 1 with 'no checks reported' when the head has none."""
    number = next((a for a in argv[2:] if a.isdigit()), None)
    p = m["pulls"].get(str(number))
    if p is None:
        return "", "GraphQL: Could not resolve to a PullRequest with the number of %s. (repository.pullRequest)\n" % number, 1, row
    head = m["branches"].get(p["head"], {}).get("sha") or p.get("head_sha")
    runs = m["checks"].get(head, [])
    if not runs:
        return "", "no checks reported on the '%s' branch\n" % p["head"], 1, row
    out = []
    for r in runs:
        if r.get("status", "completed") != "completed":
            state, bucket = "IN_PROGRESS", "pending"
        else:
            state, bucket = CHECK_STATE.get(r.get("conclusion", "success"), ("FAILURE", "fail"))
        out.append(dict(name=r["name"], state=state, bucket=bucket, workflow=r.get("workflow", "CI"), event="pull_request",
                        description="", link="https://github.com/%s/actions/runs/%s/job/%s" % (m["slug"], r.get("run", 1), r["id"]),
                        startedAt="2026-01-01T00:00:00Z", completedAt="2026-01-01T00:00:00Z"))
    code = 1 if any(o["bucket"] == "fail" for o in out) else 8 if any(o["bucket"] == "pending" for o in out) else 0
    if "--json" in argv:
        wanted = argv[argv.index("--json") + 1].split(",")
        return json.dumps([{k: o[k] for k in wanted} for o in out]) + "\n", "", code, row
    return "".join("%s\t%s\t0\t%s\n" % (o["name"], o["bucket"], o["link"]) for o in out), "", code, row


def pr_list(m, argv, row):
    """`gh pr list --repo R [--state open|closed|merged|all] [--limit N] [--base B] [--head H] --json fields`, newest first."""
    state = argv[argv.index("--state") + 1] if "--state" in argv else "open"
    limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else 30
    base = argv[argv.index("--base") + 1] if "--base" in argv else None
    head = argv[argv.index("--head") + 1] if "--head" in argv else None
    wanted = argv[argv.index("--json") + 1].split(",") if "--json" in argv else ["number", "title", "state"]
    out = []
    for key in sorted(m["pulls"], key=int, reverse=True):
        p = m["pulls"][key]
        shown = "MERGED" if p.get("merged") else p["state"].upper()
        if state != "all" and shown.lower() != state:
            continue
        if (base and p["base"] != base) or (head and p["head"] != head):
            continue
        full = pr_answer(m, p)
        closing = [dict(id="I_%d" % i["number"], number=i["number"], url="https://github.com/%s/issues/%d" % (m["slug"], i["number"]),
                        repository=dict(id="R_1", name=m["slug"].split("/")[1], owner=dict(id="U_1", login=m["slug"].split("/")[0])))
                   for i in m["issues"].values() if i["number"] in p.get("closes", [])]
        views = dict(number=p["number"], title=p["title"], body=p["body"] or "", state=shown, isDraft=p["draft"], headRefName=p["head"],
                     baseRefName=p["base"], headRefOid=full["head"]["sha"], url=full["html_url"], closingIssuesReferences=closing,
                     author=dict(id="U_2", is_bot=False, login=p.get("user", "bot"), name=""), mergeable="MERGEABLE",
                     labels=[dict(id="L_%s" % n, name=n, description="", color="ededed") for n in p["labels"]],
                     updatedAt="2026-01-01T00:00:00Z", createdAt="2026-01-01T00:00:00Z")
        out.append({k: views[k] for k in wanted})
    return json.dumps(out[:limit]) + "\n", "", 0, row
