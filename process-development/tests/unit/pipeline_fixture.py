"""The start-to-train rehearsal (rehearsal_fixture.py) with the GitHub stub (tests/github_stub.py) as its `gh`: the real broker,
real workers' commands, the fake Herdr, and a GitHub whose answers have the recorded shapes and whose writes are logged."""
import json
import os
from pathlib import Path

from rehearsal_fixture import Rehearsal, SLUG, backlog
from tests import github_stub


class PipelineRehearsal(Rehearsal):
    def install(self, **options):
        super().install(**options)
        board = json.loads(self.gh_file.read_text())
        self.gh = github_stub.GitHub(self.root / "stub", slug=SLUG)
        self.gh.mutate(lambda m: m["project"].update(owner="example",
            iterations=[dict(id=board["iteration"]["id"], title=board["iteration"]["title"], startDate=board["iteration"]["startDate"],
                             duration=board["iteration"]["duration"])], options={"Todo": "o1", "Planned": "o2", "Ready": "o3",
                                                                                  "In Progress": "o4", "Done": "o5", "Merged": "o6",
                                                                                  "Not Ready": "o7"}))
        self.gh.issue(1, title="Widgets", body="Feature", kind="Feature")        # the Requirements' parent, as on a real board
        for row in board["issues"]:
            if row["type"] == "Requirement":
                row["parent"] = 1
                # a real Requirement states its acceptance criteria, one for each of its Tasks
                kids = [r for r in board["issues"] if r.get("parent") == row["number"] or r["number"] // 10 == row["number"] // 10 and r["type"] == "Task"]
                row["body"] = "Requirement %s\n\n### Acceptance criteria\n%s\n" % (row["title"], "\n".join(
                    "- [ ] %d. %s" % (n, k["title"] + " works") for n, k in enumerate(kids, 1)))
            self.gh.issue(row["number"], title=row["title"], body=row["body"], kind=row["type"], parent=row["parent"],
                          labels=row["labels"], status=row["status"])
            self.gh.mutate(lambda m, row=row: m["project"]["items"][str(row["number"])].update(iteration=row["iteration"]))
        (self.tools / "gh").unlink()
        (self.tools / "gh").symlink_to(self.gh.bin / "gh")
        self.env["GH_STUB_STATE"] = str(self.gh.state_path)
        self.env["GH_STUB_TRACE"] = str(self.root / "gh-refused.jsonl")
        return self
