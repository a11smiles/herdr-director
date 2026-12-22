"""The start-to-train rehearsal (rehearsal_fixture.py) with the GitHub stub (tests/github_stub.py) as its `gh`: the real broker,
real workers' commands, the fake Herdr, and a GitHub whose answers have the recorded shapes and whose writes are logged."""
import json
import os
import threading
import time
from pathlib import Path

from rehearsal_fixture import Rehearsal, SLUG, backlog
from tests import github_stub


# The Status options of a real project board, in its order (recorded through the read-only gateway; the board's names carry nothing else)
STATUSES = ["Todo", "Planned", "In Progress", "Complete", "Ready", "Not Ready", "Needs Review", "Merged", "Done", "Asked", "Answered", "Resolved"]


class PipelineRehearsal(Rehearsal):
    def install(self, **options):
        super().install(**options)
        board = json.loads(self.gh_file.read_text())
        self.gh = github_stub.GitHub(self.root / "stub", slug=SLUG)
        self.gh.mutate(lambda m: m["project"].update(owner="example",
            iterations=[dict(id=board["iteration"]["id"], title=board["iteration"]["title"], startDate=board["iteration"]["startDate"],
                             duration=board["iteration"]["duration"])], options={n: "o%d" % i for i, n in enumerate(STATUSES, 1)}))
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
        self.gh.attach_git(self.origin)                                            # the project's own origin: real commits, real pushes
        self.gh.switch(live_git=True)
        (self.tools / "gh").unlink()
        (self.tools / "gh").symlink_to(self.gh.bin / "gh")
        self.env["GH_STUB_STATE"] = str(self.gh.state_path)
        self.env["GH_STUB_TRACE"] = str(self.root / "gh-refused.jsonl")
        # the pass probe: one line per broker tick and per service poll, in the broker's own process only
        self.probe = self.root / "passes.log"
        self.env["PASS_PROBE_LOG"] = str(self.probe)
        self.env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).parent / "pass_probe"), self.env.get("PYTHONPATH")]))
        return self

    def stop(self):
        """Stop the broker; the scratch folders a stopped step of it had open are removed (the broker sweeps them later when it runs on)."""
        pid = self.server.pid if self.server else None
        super().stop()
        import shutil, tempfile
        if pid:
            for entry in Path(tempfile.gettempdir()).glob("process-*-p%d-*" % pid):
                shutil.rmtree(entry, ignore_errors=True)

    # -- what the broker did, and when ----------------------------------------------------------------------------
    def watch(self, every=.25):
        """Record when each action first appeared in the journal and when it first showed each status."""
        self.seen, self.stop_watch = {}, threading.Event()
        def run():
            while not self.stop_watch.is_set():
                try:
                    state = self.journal()
                except Exception:
                    time.sleep(every)
                    continue
                now = time.time()
                for key, row in state["actions"].items():
                    self.seen.setdefault(key, {}).setdefault("reserved", now)
                    self.seen[key].setdefault(row["status"], now)
                self.stop_watch.wait(every)
        self.watcher = threading.Thread(target=run, daemon=True)
        self.watcher.start()

    REVIEWER = "copilot-pull-request-reviewer[bot]"

    def automated_reviewer(self, comment="Please name this constant more clearly.", path="src/feature_11.py", every=.5):
        """The hosted code reviewer, played by the test: whenever it has been requested on a pull request and has not reviewed its current
        head it submits a review of that head; the first review carries one inline comment on `path`."""
        self.reviews, self.stop_reviewer, first = [], threading.Event(), [True]
        def run():
            while not self.stop_reviewer.is_set():
                try:
                    m = self.gh.model()
                    for number, p in m["pulls"].items():
                        head = m["branches"].get(p["head"], {}).get("sha")
                        asked = self.REVIEWER in p.get("requested_reviewers", [])
                        reviewed = {r["commit"] or head for r in m["reviews"].get(number, []) if r["author"] == self.REVIEWER}
                        for t in m["threads"].get(number, []):
                            if head and not t["isOutdated"] and reviewed and head not in reviewed and t["comments"][0]["author"] == self.REVIEWER:
                                self.gh.mutate(lambda m, n=number: [t.update(isOutdated=True, line=None) for t in m["threads"][n]])
                        if p["state"] == "open" and head and asked and head not in reviewed:
                            self.gh.review(int(number), author=self.REVIEWER, state="COMMENTED", commit=head)
                            if first[0]:
                                first[0] = False
                                self.gh.thread(int(number), path=path, line=1, author=self.REVIEWER, body=comment)
                            self.reviews.append((time.time(), int(number), head))
                            self.gh.mutate(lambda m, n=number: m["pulls"][n].update(requested_reviewers=[]))
                except Exception:
                    pass
                self.stop_reviewer.wait(every)
        self.reviewer_thread = threading.Thread(target=run, daemon=True)
        self.reviewer_thread.start()

    def unwatch(self):
        self.stop_watch.set()
        self.watcher.join(5)
        if getattr(self, "stop_reviewer", None):
            self.stop_reviewer.set()
            self.reviewer_thread.join(5)

    def passes(self, start, end):
        """Broker ticks and service polls (by name) written between two wall times."""
        counts = {}
        for line in self.probe.read_text().splitlines() if self.probe.exists() else []:
            at, _, name = line.partition(" ")
            if start <= float(at) <= end:
                counts[name] = counts.get(name, 0) + 1
        return counts

    def lane_runs(self, start, end):
        """The runs of the publication lanes inside a window, as 'lane +begin..+end' seconds from the window's start."""
        begun, out = {}, []
        for line in self.probe.read_text().splitlines() if self.probe.exists() else []:
            at, _, name = line.partition(" ")
            at = float(at)
            if name.startswith("run:") and start <= at <= end:
                begun[name[4:]] = at
            elif name.startswith("end:") and name[4:] in begun:
                out.append("%s +%.0f..+%.0f" % (name[4:], begun.pop(name[4:]) - start, at - start))
        return out
