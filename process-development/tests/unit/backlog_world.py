"""A multi-Task backlog for the long run: the broker's real pass (liveness_world.World) with a fake GitHub in front of it.

REAL (the kit's own code runs): the broker pass (delivery watch, lead service, selection, owner stops, idle workers, Governor
rulings), team admission and seat cap, the lead's owed dispatches, worker turn admission and settlement, the receipt refusal
counters, the publication sweep (TaskPublication.advance), the delivery-gate routing after a completion check
(gate_findings.route and what follows), the host-refusal sweep and its Alert, the restart from the journal.

STUBBED (each is a hole in the guarantee; the report lists them):
  S1 tracker.selection_queue / selected_iteration: the board's rows come from the model (blockers, merged, Question filter)
  S2 scope_intake.register_selected observe/ready: a Task's text and its readiness are the model's; Lane/budget gaps are not measured
  S3 broker.verify_assessment / verify_head / project_admission: plans, heads and file claims are the model's
  S4 TaskPublication seams publish / start / materialize / complete: the pull request, its checks, threads and Copilot review
     are the model's (GH below); `complete` translates the model's pull request into the answers the real function gives
  S5 the fake `gh` and `git ls-remote` that the real routing reads (check runs, jobs, annotations, review threads, rules)
  S6 the train: a build every hour and a promotion every 12 h are played by the model, not by the kit
  S7 product Questions and "outside this Task" referrals are board rows of the model
  S8 the workers: a scripted stand-in team (Behaviour) answers leads and turns
"""
import contextlib
import copy
import hashlib
import json
import random
import subprocess

import liveness_world as lw

REAL_RUN = subprocess.run

SLOT = 720  # passes (minutes) between promotion slots: 12 simulated hours
BASE = "b" * 40


def sha(*parts):
    return hashlib.sha1("/".join(map(str, parts)).encode()).hexdigest()


class GH:
    """The hosted state: pull requests, their checks and review threads, the default branch, the board's merged set."""

    def __init__(self, rng, tasks):
        self.rng, self.tasks, self.prs, self.merged, self.unfaked = rng, tasks, {}, set(), {}
        self.main = sha("main", 0)
        self.silent = self.zero = False
        self.closed = set()
        self.runs = 0
        self.asked = {}

    def pr_of(self, issue):
        return next((p for p in self.prs.values() if p["issue"] == issue and not p["merged"]), None)

    def push(self, issue, head, now):
        pr = self.pr_of(issue)
        if pr is None:
            pr = self.prs.setdefault(1000 + issue, dict(issue=issue, number=1000 + issue, merged=False, threads=[], base=self.main))
        pr.update(head=head, base=self.main, pushed=now, checks_at=now + 180, review_at=now + 420, reviewed=False,
                  result="fail" if self.rng.random() < 0.2 else "pass", zero=self.zero, run=0, attempt=1)
        for thread in pr["threads"]:
            thread["resolved"] = True  # the correction answered every comment: fixed, or declined with its reason
        self.runs += 1
        pr["run"] = self.runs
        return pr

    def tick(self, now):
        for pr in self.prs.values():
            if not pr["merged"] and not pr["reviewed"] and now >= pr["review_at"] and not self.silent:
                pr["reviewed"] = True
                for n in range(self.rng.randint(0, 3)):
                    pr["threads"].append(dict(id="T%d_%d_%d" % (pr["number"], now, n), resolved=False, path="src/f%d.py" % pr["issue"],
                                              body="Consider a guard here (%s)." % pr["head"][:7]))

    def open_threads(self, pr):
        return [t for t in pr["threads"] if not t["resolved"]]

    def checks_state(self, pr, now):
        if now < pr["checks_at"]:
            return "pending"
        return "zero" if pr["zero"] else pr["result"]

    def compliant(self, pr, now):
        return pr["reviewed"] and not self.open_threads(pr) and self.checks_state(pr, now) == "pass" and pr["base"] == self.main

    # ---- the fake `gh`
    def gh(self, argv, now):
        text = " ".join(argv)
        shape = text if len(text) < 90 else text[:90]
        if argv[:2] == ["api", "graphql"] and "reviewThreads" in text:
            number = int(next(a for a in argv if a.startswith("number=")).split("=")[1]) if any(a.startswith("number=") for a in argv) else 0
            pr = self.prs.get(number)
            if not pr:
                return dict(data=dict(repository=dict(pullRequest=None)))
            nodes = [dict(id=t["id"], isResolved=t["resolved"], path=t["path"], line=3, originalLine=3,
                          comments=dict(nodes=[dict(author=dict(login="copilot-pull-request-reviewer"), body=t["body"])]))
                     for t in pr["threads"]]
            return dict(data=dict(repository=dict(pullRequest=dict(headRefOid=pr["head"], state="MERGED" if pr["merged"] else "OPEN",
                        reviewThreads=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes)))))
        if argv[:2] == ["api", "graphql"] and "issue(number" in text and "state" in text:
            return dict(data=dict(repository={key: dict(state="CLOSED" if int(key[1:]) in self.closed else "OPEN")
                                              for key in [part.split(":")[0] for part in text.split() if part.startswith("i") and ":" in part and part[1:].split(":")[0].isdigit()]}))
        if len(argv) >= 2 and argv[1].startswith("repos/") and "rules/branches" in argv[1]:
            return []
        if "check-runs" in text:
            head = text.split("commits/")[1].split("/")[0]
            pr = next((p for p in self.prs.values() if p["head"] == head), None)
            rows = []
            if pr:
                state = self.checks_state(pr, now)
                if state != "pending":
                    rows.append(dict(id=pr["run"] * 10, name="ci", status="completed", conclusion="success" if state == "pass" else "failure",
                                     html_url="https://x/%d" % pr["run"], app=dict(slug="github-actions"), completed_at="2026-12-20T00:00:00Z"))
                else:
                    rows.append(dict(id=pr["run"] * 10, name="ci", status="in_progress", conclusion=None, app=dict(slug="github-actions")))
            return [dict(check_runs=rows)]
        if "/actions/jobs/" in text:
            run = int(argv[1].rsplit("/", 1)[1]) // 10
            pr = next((p for p in self.prs.values() if p["run"] == run), None)
            zero = bool(pr and pr["zero"])
            return dict(id=run * 10, run_id=run, run_attempt=1, status="completed", conclusion="failure",
                        steps=[] if zero else [dict(name="test", conclusion="failure")])
        if "annotations" in text:
            return [dict(annotation_level="failure", message="The job was not started because recent account payments have failed")]
        if "/actions/runs/" in text and "jobs" in text:
            run = int(argv[1].split("/runs/")[1].split("/")[0])
            pr = next((p for p in self.prs.values() if p["run"] == run), None)
            return dict(jobs=[dict(id=run * 10, conclusion="failure", status="completed", steps=[] if pr and pr["zero"] else [dict(name="t")])])
        self.unfaked[shape] = self.unfaked.get(shape, 0) + 1
        return None


class BacklogWorld(lw.World):
    def __init__(self, root, model, seed, *, resume=None):
        source = json.loads((lw.FIXTURES / "adopted-failed-check.json").read_text())
        state = dict(project=source["project"], epoch=source["epoch"], owner=source["owner"], actions={}, tasks={}, issueTeams={},
                     stages={}, scopeIntake=dict(issue=0, since="2026-01-01T00:00:00+00:00", adoptedBacklog=0))
        super().__init__(state, root)
        self.start = self.now = 1797600000
        self.cfg['remote'] = 'origin'
        self.model, self.seed, self.passno = model, seed, 0
        self.ready, self.seats = True, 3
        self.down = dict(gh=False, host=False)
        self.bad_heads, self.nheads, self.publisher, self.refused_reads = {}, {}, None, 0
        self.rng = random.Random(seed * 31 + 7)
        self.kill_at = None
        self.appends = 0
        if resume:
            state, tip, now, passno = resume
            self.store.state, self.store.tip, self.now, self.passno = copy.deepcopy(state), tip, now, passno
        store = self.store
        append = store.append
        def counted(tip, state):
            got = append(tip, state)
            self.appends += 1
            if self.kill_at is not None and self.appends == self.kill_at:
                from fault_harness import Killed
                self.killed = (copy.deepcopy(store.state), store.tip, self.now, self.passno)
                raise Killed()
            return got
        store.append = counted

    def binding(self, cwd=None):
        found = super().binding(cwd)
        found["project"]["tracker"] = dict(statusField="Status", owner="o", number=1)
        return found

    def capacity(self):
        cap, live = super().capacity()
        return self.seats, live

    # ---- everything outside the journal
    def run(self, argv, *args, **kwargs):
        argv = [str(part) for part in argv]
        text = bool(kwargs.get("text"))
        def done(code, out="", err=""):
            if kwargs.get("check") and code:
                raise subprocess.CalledProcessError(code, argv, out, err)
            return subprocess.CompletedProcess(argv, code, out if text else out.encode(), err if text else err.encode())
        if argv[0] == "hc":
            if self.down["host"]:
                return done(1, "", "terminal host unreachable")
            return super().run(argv, *args, **kwargs)
        if argv[0] == "gh":
            if self.down["gh"]:
                self.refused_reads += 1
                return done(1, "", "gh: HTTP 502 Bad Gateway" if self.refused_reads % 2 else "gh: API rate limit exceeded (HTTP 403)")
            if argv[1:3] == ["run", "view"]:
                return done(0, "" if self.model.zero else "FAIL: test_x\n")
            if argv[1:3] in (["issue", "comment"], ["issue", "edit"]):
                return done(0, "")
            if argv[1:3] == ["pr", "view"]:
                return done(0, json.dumps(dict(files=[], state="OPEN", number=int(argv[3]))))
            if argv[1:3] == ["issue", "view"]:
                return done(0, json.dumps(dict(title="t", body="b", comments=[])))
            answer = self.model.gh(argv[1:], self.now)
            if answer is None:
                return done(1, "", "fake gh: unsupported")
            return done(0, json.dumps(answer))
        if argv[0] == "git" and "ls-remote" in argv:
            if self.down["gh"]:
                return done(1, "", "unreachable")
            return done(0, "%s\trefs/heads/main\n" % self.model.main)
        if argv[0] == "git":
            if self.down["gh"]:
                return done(1, "", "unreachable")
            import subprocess as sp
            return REAL_RUN(argv, *args, **kwargs)
        self.model.unfaked["RUN " + " ".join(argv[:12])[:170]] = self.model.unfaked.get("RUN " + " ".join(argv[:12])[:170], 0) + 1
        return super().run(argv, *args, **kwargs)

    def stage(self):
        return None

    def stopped(self):
        return False

    @contextlib.contextmanager
    def installed(self):
        from kit.runtime import director_channel, scope_intake, tracker
        from kit.runtime.dispatch import Refused
        from kit.runtime.plans import save_bytes
        from kit.runtime.task_publication import TaskPublication
        model = self.model
        def row_of(task):
            return dict(issue=task["n"], status="Todo", parent=task["parent"], item="ITEM_%d" % task["n"])
        def queue(*a, **k):
            rows = [row_of(t) for t in model.tasks.values() if not t.get("question") and t["n"] not in model.merged and t["n"] not in model.closed and self.open_block(t) is None]
            return dict(iteration="MVP1", issues=rows, existing=[], finished=[], others=[])
        register = scope_intake.register_selected
        def observe(binding, row):
            t = model.tasks[row["issue"]]
            return (dict(number=t["n"], title=t["title"], body="## Acceptance criteria\n1. It works.\n" + ("" if t.get("nolane") else "- Lane: Standard\n"),
                         state="OPEN", createdAt="2026-12-01T00:00:00Z", updatedAt="2026-12-01T00:00:00Z",
                         closedByPullRequestsReferences=dict(totalCount=0)), ["It works."])
        def registered(cfg, store, binding, queue_, claimed, epoch, enabled, **options):
            return register(cfg, store, binding, queue_, claimed, epoch, enabled, observe=observe, ready=lambda root, issue: True, **options)
        kept = {name: getattr(director_channel, name) for name in ("selection_queue", "selected_iteration", "register_selected")}
        with super().installed():
            director_channel.selection_queue = queue
            director_channel.selected_iteration = lambda binding: "MVP1"
            director_channel.register_selected = registered
            plan = lambda n: save_bytes(__import__("pathlib").Path(self.cfg["witness"]).with_suffix(".plans"),
                                        ("## Criterion 1\nIt works.\nRun the check.\n## Scope\n- `src/f%d.py`\n" % n).encode())
            def assessed(action, digest, outcome):
                if action["stage"] == "refinement":
                    n = action["issue"]
                    return dict(plan=plan(n), resources=dict(sql=False, heavy=False, files=["src/f%d.py" % n]), reviewContract=None)
                return {}
            def verify_head(state, action, *a):
                reason = self.bad_heads.get(action["id"])
                if reason:
                    raise Refused(reason)
            broker = self.channel.broker
            broker.verify_assessment, broker.verify_head = assessed, verify_head
            def measured(state, issue):
                from kit.runtime.admission import check_files
                files, hot = check_files(self.binding(), state, issue, state["tasks"][str(issue)]["resources"]["files"])
                return dict(hotFiles=hot, writeFiles=files, policy="launch-rules", requiresStart=True)
            broker.project_admission = measured
            self.publisher = TaskPublication(self.cfg, self.store, lambda: True, admission=measured, check_start=lambda issue: None)
            try:
                yield self
            finally:
                for name, value in kept.items():
                    setattr(director_channel, name, value)
                self.publisher.close()

    def open_block(self, task):
        """The first thing that keeps a Task off the board's startable list: an unmerged blocker or an unanswered Question."""
        for b in task.get("blockedBy", []):
            if b not in self.model.merged and b not in self.model.closed:
                return b
        return None

    # ---- the publication sweep: the host's answers are the model's
    def publication(self):
        from kit.runtime.dispatch import Refused
        model, world = self.model, self
        def latest_head(issue):
            rows = [r for r in world.store.state["actions"].values() if r["issue"] == issue and r["stage"] == "development" and r.get("head")]
            return rows[-1]["head"] if rows else sha(issue, "none")
        def down():
            if world.down["gh"]:
                raise Refused("GitHub Project inventory unavailable")
        def publish(binding, state, issue, *rest):
            down()
            head = latest_head(issue)
            pr = model.pr_of(issue)
            if pr is None or pr["head"] != head:
                pr = model.push(issue, head, world.now)
            return dict(merged=False, pr=pr["number"], head=head, branch="issue-%d" % issue)
        def start(binding, state, issue, *rest):
            down()
            return dict(plan=state["tasks"][str(issue)]["approvedPlan"], status="In progress")
        def materialize(cfg, state, issue):
            down()
            return dict(repository="x", revision=latest_head(issue))
        def complete(binding, state, issue, storage, qa_storage, fence):
            down()
            task = state["tasks"][str(issue)]
            published = task.get("publication") or {}
            pr = model.pr_of(issue) or model.prs.get(published.get("pr"))
            if pr is None or pr["head"] != published.get("head"):
                pr = model.push(issue, published.get("head") or latest_head(issue), world.now)
            head = pr["head"]
            checks = model.checks_state(pr, world.now)
            if checks == "pending":
                return dict(next="await-task-checks", checks=["ci"], head=head)
            if checks == "zero":
                return dict(next="await-task-checks", checks=["ci"], head=head, hostRefused="recent account payments have failed")
            if checks == "fail":
                return dict(next="resolve-task-gates", failed=["checks"], head=head, pr=pr["number"], checks=["ci"])
            if not pr["reviewed"]:
                return dict(next="await-task-checks", checks=["copilot review"], head=head)
            if model.open_threads(pr):
                return dict(next="resolve-task-gates", failed=["threads"], head=head, pr=pr["number"])
            return dict(next="complete", pr=pr["number"], head=head, status="Ready")
        self.publisher.advance(publish=publish, materialize=materialize, complete=complete, start=start)

    def sweeps(self):
        return (*super().sweeps(), ("publication", self.publication))
