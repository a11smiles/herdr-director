"""The `gh` subcommands other than `gh api` that the process uses, answered from the stub's model (tests/github_stub.py)."""
import json

from github_stub import Failure, expand, fixture, invalid, not_found, pr_answer


def command(state, argv):
    row = dict(method=" ".join(argv[:2]).upper(), path=" ".join(argv[2:]), body=None, status=200,
               write=argv[:2] in (["pr", "ready"], ["pr", "close"], ["pr", "comment"], ["issue", "comment"], ["issue", "edit"]))
    m = state["m"]
    try:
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
