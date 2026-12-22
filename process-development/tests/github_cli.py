"""The `gh` subcommands other than `gh api` that the process uses, answered from the stub's model (tests/github_stub.py)."""
import json

from github_stub import Failure, expand, fixture, invalid, not_found, pr_answer


def command(state, argv):
    row = dict(method=" ".join(argv[:2]).upper(), path=" ".join(argv[2:]), body=None, status=200,
               write=argv[:2] in (["pr", "ready"], ["pr", "close"], ["pr", "comment"], ["issue", "comment"], ["issue", "edit"],
                                      ["pr", "edit"], ["pr", "merge"]))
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
            number = next((a for a in argv[2:] if a.isdigit()), None)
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
                         headRefName=p["head"], baseRefName=p["base"], headRefOid=full["head"]["sha"], url=full["html_url"])
            return json.dumps({k: views[k] for k in wanted}) + "\n", "", 0, row
    except Failure as failure:
        return "", "gh: %s\n" % failure.body.get("message"), 1, row
    return "", "gh stub: unsupported command %s\n" % " ".join(argv[:3]), 1, row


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
