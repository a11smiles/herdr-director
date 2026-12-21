"""A multi-Task backlog for the long run: the broker's real pass (liveness_world.World) with a fake GitHub in front of it.

REAL (the kit's own code runs): the broker pass (delivery watch, lead service, selection, owner stops, idle workers, Governor
rulings), team admission and seat cap, the lead's owed dispatches, worker turn admission and settlement, the receipt refusal
counters, the publication sweep (TaskPublication.advance), the delivery-gate routing after a completion check
(gate_findings.route and what follows), the host-refusal sweep and its Alert, the restart from the journal.

STUBBED (each is a hole in the guarantee; the report lists them):
  S1 tracker.selection_queue / selected_iteration: the board's rows come from the model (blockers, merged, Question filter)
  S2 scope_intake.register_selected observe/ready: a Task's text and its readiness are the model's; Lane/budget gaps are not measured
  S3 broker.verify_assessment / verify_head / project_admission: plans, heads and file claims are the model's
  S4 TaskPublication seams publish / start / materialize (and `complete` unless FI_REAL_COMPLETE=1 is set): the pull request, its checks, threads and Copilot review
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
        self.remote = None
        self._main = sha("main", 0)
        self.silent = self.zero = False
        self.closed = set()
        self.runs = 0
        self.asked = {}

    @property
    def main(self):
        return self.remote.main() if self.remote else self._main

    @main.setter
    def main(self, value):
        self._main = value

    def pr_of(self, issue):
        return next((p for p in self.prs.values() if p["issue"] == issue and not p["merged"]), None)

    def push(self, issue, head, now):
        pr = self.pr_of(issue)
        if pr is None:
            pr = self.prs.setdefault(1000 + issue, dict(issue=issue, number=1000 + issue, merged=False, threads=[], base=self.main))
        pr.update(head=head, base=self.main, pushed=now, checks_at=now + 180, review_at=now + 420, reviewed=False,
                  result="fail" if self.rng.random() < 0.2 else "pass", zero=self.zero, run=0, attempt=1)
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
        if argv[:2] == ["api", "graphql"] and "statusCheckRollup" in text and "$reviewer" in text:
            number = int(next(a for a in argv if a.startswith("number=")).split("=")[1])
            pr = self.prs.get(number)
            if not pr:
                return dict(data=dict(repository=dict(nameWithOwner="o/r", pullRequest=None)))
            state = self.checks_state(pr, now)
            rollup = dict(state={"pass": "SUCCESS", "pending": "PENDING"}.get(state, "FAILURE"),
                          contexts=dict(totalCount=0, pageInfo=dict(hasNextPage=False, endCursor=None), nodes=[]))
            nodes = [dict(id=t["id"], isResolved=t["resolved"], path=t["path"], line=3, originalLine=3) for t in pr["threads"]]
            return dict(data=dict(repository=dict(nameWithOwner="o/r", pullRequest=dict(
                id="PR%d" % number, number=number, state="MERGED" if pr["merged"] else "OPEN", isDraft=False, baseRefName="main",
                baseRef=dict(target=dict(oid=self.main)), headRefOid=pr["head"], mergeable="MERGEABLE" if pr["base"] == self.main else "CONFLICTING",
                updatedAt="2026-12-20T00:00:00Z", body="PR body",
                reviews=dict(nodes=[dict(id="rv", submittedAt="2026-12-20T00:00:00Z", commit=dict(oid=pr["head"]))] if pr["reviewed"] else []),
                commits=dict(nodes=[dict(commit=dict(oid=pr["head"], statusCheckRollup=rollup))]),
                reviewThreads=dict(totalCount=len(nodes), pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes)))))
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
        given = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in argv if "=" in a and not a.startswith("-") and not a.startswith("query")}
        if argv[:2] == ["api", "graphql"] and "resolveReviewThread" in text:
            for pr in self.prs.values():
                for t in pr["threads"]:
                    if t["id"] == given.get("id"):
                        t["resolved"] = True
                        self.resolved_by_process = getattr(self, "resolved_by_process", 0) + 1
                        return dict(data=dict(resolveReviewThread=dict(thread=dict(id=t["id"], isResolved=True))))
            return dict(errors=[dict(message="no such thread")])
        if argv[:2] == ["api", "graphql"] and "first:comments" in text and "$id" in text:
            for pr in self.prs.values():
                for index, t in enumerate(pr["threads"]):
                    if t["id"] == given.get("id"):
                        last = dict(body=(t.get("reply") or t["body"]), author=dict(login="process-bot" if t.get("reply") else "copilot-pull-request-reviewer"))
                        return dict(data=dict(node=dict(id=t["id"], isResolved=t["resolved"],
                                    pullRequest=dict(number=pr["number"], headRefOid=pr["head"], state="OPEN"),
                                    first=dict(nodes=[dict(fullDatabaseId=5000 + index)]), last=dict(nodes=[last]))))
            return dict(data=dict(node=None))
        if argv[:1] == ["api"] and "/replies" in text:
            number = int(text.split("/pulls/")[1].split("/")[0])
            ident = int(text.split("/comments/")[1].split("/")[0]) - 5000
            pr = self.prs.get(number)
            if pr and 0 <= ident < len(pr["threads"]):
                pr["threads"][ident]["reply"] = next((a[5:] for a in argv if a.startswith("body=")), "")
            return dict(id=1)
        if argv == ["api", "user"]:
            return dict(login="process-bot")
        if argv[:1] == ["api"] and "/compare/" in text and self.remote:
            older, newer = text.split("/compare/")[1].split()[0].split("...")
            try:
                ok = REAL_RUN(["git", "merge-base", "--is-ancestor", older, newer], cwd=str(self.remote.bare), capture_output=True).returncode == 0
                log = self.remote.git(self.remote.bare, "log", "--format=%B%x00", "%s..%s" % (older, newer)) if ok else ""
            except Exception:
                return None
            return dict(status="identical" if older == newer else "ahead" if ok else "diverged",
                        commits=[dict(commit=dict(message=m.strip())) for m in log.split("\x00") if m.strip()])
        if argv[:1] == ["api"] and argv[1].startswith("repos/") and "/pulls/" in argv[1] and argv[1].rsplit("/", 1)[1].isdigit():
            pr = self.prs.get(int(argv[1].rsplit("/", 1)[1]))
            return dict(head=dict(sha=pr["head"]), state="open") if pr else None
        if argv[:2] == ["api", "graphql"] and "closedByPullRequestsReferences" in text:
            n = int(next(a for a in argv if a.startswith("issue=")).split("=", 1)[1])
            nodes = [dict(number=q["number"], state="OPEN", createdAt="2026-12-20T00:00:00Z", isDraft=False, headRefOid=q["head"],
                          headRefName=q.get("branch", "b%d" % q["number"]), baseRefName="main",
                          headRepository=dict(nameWithOwner="o/r"), baseRepository=dict(nameWithOwner="o/r"), mergeCommit=None)
                     for q in self.prs.values() if q.get("issue") == n and not q.get("merged")]
            if "baseRefOid" in text:
                # pull_review.task_evidence: the one open closing PR with its exact head and base, the Task's body and parent
                base = self.main
                links = [dict(number=q["number"], headRefOid=q["head"], baseRefOid=base, baseRef=dict(target=dict(oid=base)),
                              repository=dict(nameWithOwner="o/r")) for q in self.prs.values() if q.get("issue") == n and not q.get("merged")]
                t = self.tasks.get(n, dict(title="t", parent=None))
                return dict(data=dict(repository=dict(nameWithOwner="o/r", issue=dict(
                    id="I%d" % n, number=n, body="### Acceptance criteria\n- [ ] 1. It works.\n- Lane: Standard\n", issueType=dict(name="Task"),
                    parent=dict(number=t["parent"], repository=dict(nameWithOwner="o/r")) if t.get("parent") else None,
                    closedByPullRequestsReferences=dict(totalCount=len(links), nodes=links)))))
            return dict(data=dict(repository=dict(nameWithOwner="o/r", defaultBranchRef=dict(name="main"),
                issue=dict(id="I%d" % n, number=n, state="OPEN", issueType=dict(name="Task"),
                           closedByPullRequestsReferences=dict(totalCount=len(nodes), pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes)))))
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
        import re as _re
        found = _re.fullmatch(r"repos/o/r/issues/(\d+)(/sub_issues|/dependencies/blocked_by|/comments)?(\?.*)?", argv[1] if len(argv) > 1 and argv[0] == "api" else "") \
            or next((m for m in (_re.fullmatch(r"repos/o/r/issues/(\d+)(/sub_issues|/dependencies/blocked_by|/comments)?(\?.*)?", a) for a in argv) if m), None)
        if found:
            number, tail = int(found.group(1)), found.group(2)
            def issue_json(num):
                r = self.tasks.get(num, dict(title="t", parent=None))
                o = dict(number=num, state="closed" if num in self.closed or num in self.merged else "open", title=r.get("title", "t"),
                         body="### Acceptance criteria\n- [ ] 1. It works.\n- Lane: Standard\n", type=dict(name="Task"), labels=[],
                         url="https://api.github.com/repos/o/r/issues/%d" % num, repository_url="https://api.github.com/repos/o/r")
                if r.get("parent"):
                    o["parent_issue_url"] = "https://api.github.com/repos/o/r/issues/%d" % r["parent"]
                return o
            if tail == "/dependencies/blocked_by":
                return [[issue_json(b) for b in self.tasks.get(number, {}).get("blockedBy", [])]]
            if tail:
                return []
            row = self.tasks.get(number, dict(title="t", parent=None))
            out = dict(number=number, state="closed" if number in self.closed else "open", title=row.get("title", "t"),
                       body="### Acceptance criteria\n- [ ] 1. It works.\n" + ("" if row.get("nolane") else "- Lane: Standard\n"),
                       type=dict(name="Task"), labels=[], url="https://api.github.com/repos/o/r/issues/%d" % number,
                       repository_url="https://api.github.com/repos/o/r")
            if row.get("parent"):
                out["parent_issue_url"] = "https://api.github.com/repos/o/r/issues/%d" % row["parent"]
            return out
        self.unfaked[shape] = self.unfaked.get(shape, 0) + 1
        return None


class BacklogWorld(lw.World):
    def __init__(self, root, model, seed, *, resume=None):
        source = json.loads((lw.FIXTURES / "adopted-failed-check.json").read_text())
        state = dict(project=source["project"], epoch=source["epoch"], owner=source["owner"], actions={}, tasks={}, issueTeams={},
                     stages={}, scopeIntake=dict(issue=0, since="2026-01-01T00:00:00+00:00", adoptedBacklog=0))
        super().__init__(state, root)
        self.start = self.now = 1797600000
        if model.remote is None:
            model.remote = Remote(root)
        import pathlib as _p
        for name in ("governorScratch", "governorEvidence"):
            _p.Path(self.cfg[name]).mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cfg["remote"] = str(model.remote.bare)
        self.cfg["governorSigningKey"] = "none"
        self.cfg["targets"]["governor"] = dict(harness="codex", model="gpt-6.2-astra")
        import os
        wt = os.path.join(str(root), "wt")
        if not os.path.exists(os.path.join(wt, ".git")):
            REAL_RUN(["git", "clone", "-q", str(model.remote.bare), wt], capture_output=True, env=model.remote.env)
        os.makedirs(os.path.join(wt, ".process"), exist_ok=True)
        with open(os.path.join(wt, ".process", "project.json"), "w") as handle:
            handle.write("{}")
        self.model, self.seed, self.passno = model, seed, 0
        self.ready, self.seats = True, 3
        self.down = dict(gh=False, host=False)
        self.bad_heads, self.nheads, self.publisher, self.refused_reads = {}, {}, None, 0
        self.rng = random.Random(seed * 31 + 7)
        self.kill_at = None
        self.governor_failure, self.rulings = 0.15, []
        self.appends = 0
        if resume:
            state, tip, now, passno = resume
            self.store.state, self.store.tip, self.now, self.passno = copy.deepcopy(state), tip, now, passno
        if not resume and model.prs.get(461) is None and getattr(model, "existing", True):
            head = model.remote.handoff(451, 0)
            model.prs[461] = dict(issue=451, number=461, merged=False, threads=[], base=model.main, head=head, pushed=self.now - 7200,
                                  checks_at=self.now - 3600, review_at=self.now - 3000, reviewed=True, result="pass", zero=False, run=1, attempt=1)
            model.tasks[451] = dict(n=451, parent=71, title="Existing PR", blockedBy=[], existing=True)
            self.store.state["migrationInventory"] = {"451": dict(
                pr=461, head=head, next="resume-existing-pr", evidence="e" * 64, criteriaDigest="c" * 64, observedAt=self.now - 60,
                row=dict(issue=451, status="Not Ready", iteration="MVP1"), slotWait=self.now - 3600, slotResumed=True,
                iterationStart="2026-12-01", minimumSpent=dict(plan=0, conformance=0))}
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
        found["project"]["review"] = dict(codeReviewer="copilot-pull-request-reviewer")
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
                pr = self.model.prs.get(int(argv[3]))
                if pr is None:
                    return done(1, "", "no pull request found")
                body = dict(files=[], state="MERGED" if pr["merged"] else "OPEN", number=pr["number"], headRefOid=pr["head"], baseRefName="main",
                            isDraft=False, mergeable="MERGEABLE" if pr["base"] == self.model.main else "CONFLICTING", title="Task #%d" % pr["issue"],
                            body="Refs #%d" % pr["issue"], headRefName="issue-%d" % pr["issue"], url="https://x/pull/%d" % pr["number"],
                            reviewDecision="", statusCheckRollup=[], labels=[], commits=[], author=dict(login="process-bot"))
                return done(0, json.dumps(body))
            if argv[1:3] == ["issue", "view"]:
                return done(0, json.dumps(dict(title="t", body="### Acceptance criteria\n- [ ] 1. It works.\n- Lane: Standard\n", state="OPEN", comments=[], labels=[], number=int(argv[3]))))
            answer = self.model.gh(argv[1:], self.now)
            if answer is None:
                return done(1, "", "fake gh: unsupported")
            return done(0, json.dumps(answer))
        if argv[0] in ("codex", "copilot") or argv[0].endswith("/claude") or argv[0] == "claude":
            return self.governor(argv, kwargs, done)
        if argv[0] == "git":
            if self.down["gh"]:
                return done(1, "", "unreachable")
            import subprocess as sp
            return REAL_RUN(argv, *args, **kwargs)
        self.model.unfaked["RUN " + " ".join(argv[:12])[:170]] = self.model.unfaked.get("RUN " + " ".join(argv[:12])[:170], 0) + 1
        return super().run(argv, *args, **kwargs)

    def governor(self, argv, kwargs, done):
        """The Governor's provider (governor.provider_answer runs `codex exec`): a scripted ruling per case kind, in the provider's
        own output format so the kit's reader, checks and routing all run. A seeded fraction of calls get no answer."""
        if self.rng.random() < self.governor_failure:
            return done(1, "", "provider did not answer")
        prompt = kwargs.get("input") or ""
        try:
            packet, _ = json.JSONDecoder().raw_decode(prompt.split("Do not use tools.\n", 1)[1])
        except (IndexError, ValueError):
            return done(1, "", "unreadable case")
        options = packet["options"]
        pick = next((o for key in ("resume", "correct", "approve-plan-as", "grant", "dismiss", "repair") for o in options if key in o), options[0])
        self.rulings.append((self.passno, packet.get("issue"), pick))
        answer = dict(choice=pick, criterion=(packet["criteria"] or [None])[0], nextActor=packet["nextActors"][0],
                      closure="The scripted ruling stands until the next measurement.", indeterminate=False,
                      decidingEvidence=packet["evidence"].splitlines()[0][:300])
        if packet.get("risk") == "unknown":
            # an impact classification (an owner stop, a delivery gate with no recorded risk): the provider names the impact and quotes the evidence
            answer.update(impact="low", impactEvidence=packet["evidence"].splitlines()[0][:80])
        if argv[0] != "codex":
            model = argv[argv.index("--model") + 1]
            events = [dict(type="system"), dict(type="assistant", message=dict(model=model, content=[dict(type="text", text=json.dumps(answer))])),
                      dict(type="result", is_error=False, num_turns=1, usage=dict(output_tokens=40))]
            return done(0, "\n".join(json.dumps(e) for e in events) + "\n")
        events = [dict(type="thread.started"), dict(type="turn.started"),
                  dict(type="item.completed", item=dict(type="agent_message", text=json.dumps(answer))),
                  dict(type="turn.completed", usage=dict(output_tokens=40))]
        return done(0, "\n".join(json.dumps(e) for e in events) + "\n")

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
            rows = [row_of(t) for t in model.tasks.values() if not t.get("question") and not t.get("existing") and t["n"] not in model.merged and t["n"] not in model.closed]
            return dict(iteration="MVP1", issues=rows, existing=[], finished=[], others=[])
        register = scope_intake.register_selected
        def observe(binding, row):
            t = model.tasks[row["issue"]]
            return (dict(number=t["n"], title=t["title"], body="### Acceptance criteria\n- [ ] 1. It works.\n" + ("" if t.get("nolane") else "- Lane: Standard\n"),
                         state="OPEN", createdAt="2026-12-01T00:00:00Z", updatedAt="2026-12-01T00:00:00Z",
                         closedByPullRequestsReferences=dict(totalCount=0)), ["It works."])
        def registered(cfg, store, binding, queue_, claimed, epoch, enabled, **options):
            return register(cfg, store, binding, queue_, claimed, epoch, enabled, observe=observe, ready=lambda root, issue: self.open_block(model.tasks[issue]) is None, **options)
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
                # what the kit's receipt verification leaves behind: the developer's head in a bare repository of its own in the action's area
                head = a[0] if a and isinstance(a[0], str) else action.get("head")
                if model.remote and head:
                    from kit.runtime.worker_receipts import action_area
                    import pathlib
                    target = pathlib.Path(action_area(self.cfg, action["id"])) / ("verified-" + head + ".git")
                    if not target.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        model.remote.git(target.parent, "clone", "-q", "--bare", str(model.remote.bare), str(target))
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
            from pathlib import Path
            from kit.runtime.plans import save_bytes
            handoff = save_bytes(Path(world.cfg["witness"]).with_suffix(".pr-evidence"), json.dumps(dict(branch="issue-%d" % issue)).encode())
            return dict(merged=False, pr=pr["number"], head=head, branch="issue-%d" % issue, handoff=handoff)
        def start(binding, state, issue, *rest):
            down()
            return dict(plan=state["tasks"][str(issue)]["approvedPlan"], status="In progress")
        def materialize(cfg, state, issue):
            down()
            return dict(repository=str(model.remote.bare) if model.remote else "x", revision=latest_head(issue))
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
        import os
        if os.environ.get("FI_REAL_COMPLETE"):
            # the kit's own completion check decides Ready; only gh and git answer
            self.publisher.advance(publish=publish, materialize=materialize, start=start)
        else:
            self.publisher.advance(publish=publish, materialize=materialize, complete=complete, start=start)

    def sweeps(self):
        def adjudication():
            from kit.runtime.adjudication import ReviewService
            service = getattr(self, "reviews", None) or ReviewService(self.cfg, self.store, self.channel.authority, lambda: True)
            self.reviews = service
            service.run()
        return (*super().sweeps(), ("publication", self.publication), ("adjudication", adjudication))


class Remote:
    """A real local bare git remote: the default branch, one branch per Task, real commits for every developer handoff and every
    move of main. The kit's own git commands (ls-remote, fetch, merge-base, the base refresh) run against it."""

    def __init__(self, root):
        import os
        import pathlib
        self.root = pathlib.Path(root) / "remote"
        self.bare, self.work = self.root / "origin.git", self.root / "work"
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        self.root.mkdir(parents=True, exist_ok=True)
        self.git(self.root, "init", "--bare", "-q", "-b", "main", str(self.bare))
        self.git(self.root, "clone", "-q", str(self.bare), str(self.work))
        self.git(self.work, "checkout", "-q", "-B", "main")
        self.commit_file("main", "README", "start\n")
        self.git(self.work, "push", "-q", "origin", "main")

    def git(self, cwd, *argv):
        done = REAL_RUN(["git", *argv], cwd=str(cwd), env=self.env, capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise RuntimeError("git %s: %s" % (" ".join(argv[:2]), done.stderr[:200]))
        return done.stdout.strip()

    def commit_file(self, branch, name, text):
        (self.work / name).write_text(text)
        self.git(self.work, "add", name)
        self.git(self.work, "commit", "-q", "-m", getattr(self, "next_message", None) or "change %s" % name)
        return self.git(self.work, "rev-parse", "HEAD")

    def main(self):
        return self.git(self.bare, "rev-parse", "refs/heads/main")

    def move_main(self, n):
        self.git(self.work, "checkout", "-q", "main")
        sha_ = self.commit_file("main", "main-%d.txt" % n, "main moved %d\n" % n)
        self.git(self.work, "push", "-q", "origin", "main")
        return sha_

    def handoff(self, issue, version, message=None):
        """A developer's commit on the Task's branch, based on the branch's previous head or main: a real new head."""
        branch = "issue-%d" % issue
        have = REAL_RUN(["git", "rev-parse", "--verify", "-q", "refs/remotes/origin/" + branch], cwd=str(self.work), env=self.env,
                        capture_output=True, text=True)
        self.git(self.work, "fetch", "-q", "origin")
        self.git(self.work, "checkout", "-q", "-B", branch, "origin/" + branch if have.returncode == 0 else "origin/main")
        self.next_message = message
        head = self.commit_file(branch, "src-f%d.py" % issue, "v%d\n" % version)
        self.next_message = None
        self.git(self.work, "push", "-q", "-f", "origin", branch)
        return head
