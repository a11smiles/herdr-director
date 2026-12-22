"""A test double for a role's turn: it does what a worker does at the process boundary and nothing else. It reads its
grant, writes the role's result in the real format and settles through the grant's own `process-worker` (the receipt is signed
by the rehearsal's test key, which is the journal's only allowed signer). Each role is scripted by what its grant shows."""
import json
import subprocess
import time
from pathlib import Path


class StubWorker:
    def __init__(self, rehearsal):
        self.rh = rehearsal

    def env(self, action):
        return self.rh.worker_env(action, action["terminal"])

    def call(self, action, *command):
        done = self.rh.run([self.rh.kit / "bin/process-worker" if False else self.rh.area(action["id"]) / "grant/process-worker", *command],
                           self.env(action))
        if done.returncode:
            raise AssertionError("process-worker %s refused: %s %s" % (" ".join(map(str, command)), done.stdout, done.stderr))
        return done

    def ack(self, action):
        self.call(action, "ack")
        self.rh.wait(lambda s: s["actions"][action["id"]]["status"] == "acknowledged", "acknowledgment of " + action["stage"])

    def settle(self, action, verdict="approved", report=None):
        path = []
        if report is not None:
            file = self.rh.root / ("report-%s.json" % action["id"][:12])
            file.write_text(json.dumps(report))
            path = [file]
        self.call(action, "settle", verdict, *path)
        self.rh.wait(lambda s: s["actions"][action["id"]]["status"] == "settled", "settlement of " + action["stage"])

    def packet(self, action):
        return json.loads((self.rh.area(action["id"]) / "grant/packet.json").read_text())

    # -- roles ------------------------------------------------------------------------------------------------------
    def requirement_review(self, action):
        """The analyst's coverage assessment of a Requirement whose every written criterion is owned by one of its Tasks."""
        context = self.packet(action)["context"]
        root, tasks = context["requirement"], context["tasks"]
        items = [root, *tasks]
        owners = [dict(task=t["number"], criterion=1) for t in tasks]
        report = dict(digest=context["digest"],
                      outcomes=[dict(issue=i["number"], results=[i["title"] + " works"]) for i in items],
                      criteria=[dict(criterion=n, expected="The " + text[:60].rstrip(". ") + " result is observable",
                                     implementation=[owners[(n - 1) % len(owners)]], verification=[owners[(n - 1) % len(owners)]],
                                     existing=dict(implementation=[], verification=[]))
                                for n, text in enumerate(root["criteria"], 1)],
                      questions=[], gaps=[], conflicts=[])
        self.ack(action)
        self.settle(action, "approved", report)
        return report

    # -- the architect and the specialists it requests ---------------------------------------------------------------
    def bin(self, name):
        return self.rh.kit / "bin" / name

    def ask(self, lead, role):
        """The architect asks the Director for a specialist through its private mailbox (the real `dispatch-role`)."""
        done = self.rh.run([self.bin("process-director"), "dispatch-role", str(lead["issue"]), role], self.rh.mailbox(lead))
        if done.returncode:
            raise AssertionError("dispatch-role %s refused: %s %s" % (role, done.stdout, done.stderr))
        return json.loads(done.stdout)

    def specialist_env(self, row):
        return self.rh.worker_env(row, row["terminal"])

    def begin(self, row, env=None):
        env = env or self.specialist_env(row)
        done = self.rh.run([self.bin("process-worker"), "ack"], env)
        assert done.returncode == 0, done.stderr
        self.rh.wait(lambda s: s["actions"][row["id"]]["status"] == "acknowledged", row["stage"] + " acknowledgment")
        return env

    def finish(self, row, env, verdict="approved", *files, cwd=None):
        self.settled_at = time.time()
        done = self.rh.run([self.bin("process-worker"), "settle", verdict, *files], env, **({"cwd": cwd} if cwd else {}))
        if done.returncode:
            raise AssertionError("settle %s refused: %s %s" % (row["stage"], done.stdout, done.stderr))
        return self.rh.wait(lambda s: s["actions"][row["id"]]["status"] == "settled" and s, row["stage"] + " settlement")

    def architect(self, lead, plan_text=None):
        """The architect's draft: it acknowledges its turn, asks for its own refinement stage and settles the plan."""
        self.begin(lead, self.rh.worker_env(lead, lead["terminal"]))
        row = self.ask(lead, "application-architect")
        assert (row["stage"], row["terminal"]) == ("refinement", lead["terminal"]), row
        grant = self.rh.area(lead["id"]) / "grant/team-stages" / row["id"]
        env = dict(PROCESS_WORKER_GRANT=str(grant / "grant"), PROCESS_WORKER_OUTBOX=str(self.rh.area(lead["id"]) / "stage-out" / row["id"]),
                   HC_TERMINAL_ID=lead["terminal"])
        self.begin(row, env)
        issue = lead["issue"]
        criterion = self.rh.journal()["tasks"][str(issue)]["criteria"][0]
        text = plan_text or PLAN % dict(criterion=criterion, issue=issue)
        draft = self.rh.root / ("draft-%d.json" % issue)
        draft.write_text(json.dumps(dict(issue=issue, previous=None, resources=dict(sql=False, heavy=False), text=text)))
        self.finish(row, env, "approved", draft)
        return row

    def plan_review(self, lead, verdict="approved"):
        row = self.ask(lead, "codex-plan-reviewer")
        assert row["stage"] == "plan", row
        env = self.begin(row)
        self.finish(row, env, verdict)
        return row

    def developer(self, lead, *, files=None, message=None, record=None):
        """A developer's turn: a real commit with the agent note on the checkout the broker made, the six-item record, settle."""
        issue = lead["issue"]
        row = self.ask(lead, "developer")
        assert row["stage"] == "development", row
        env = self.begin(row)
        checkout = self.rh.area(row["id"]) / "checkout"
        def git(*args):
            done = subprocess.run(["git", "-c", "user.name=dev", "-c", "user.email=dev@example.test", *args], cwd=checkout,
                                  capture_output=True, text=True)
            assert done.returncode == 0, (args, done.stdout, done.stderr, subprocess.run(["git", "status", "--short", "--branch"], cwd=checkout, capture_output=True, text=True).stdout,
                                          subprocess.run(["git", "log", "--oneline", "-3"], cwd=checkout, capture_output=True, text=True).stdout)
            return done.stdout.strip()
        for name, content in (files or {"src/feature_%d.py" % issue: "VALUE = %d\n" % issue}).items():
            (checkout / name).parent.mkdir(parents=True, exist_ok=True)
            (checkout / name).write_text(content)
            git("add", name)
        git("commit", "-q", "-m", message or "Add feature %d\n\nRefs #%d\nLane: Standard\n" % (issue, issue))
        head = git("rev-parse", "HEAD")
        git("notes", "--ref=agent", "add", "-m", json.dumps(dict(schemaVersion=1, agent={}, session={}, lines={})), head)
        (Path(env["PROCESS_WORKER_OUTBOX"]) / "before-push.md").write_text(record or BEFORE_PUSH)
        state = self.finish(row, env, "approved", cwd=checkout)
        assert state["actions"][row["id"]]["head"] == head
        return row, head

    def conformance(self, lead, head):
        row = self.ask(lead, "codex-plan-reviewer")
        assert row["stage"] == "conformance", row
        env = self.begin(row)
        floor = json.loads((Path(env["PROCESS_WORKER_GRANT"]) / "risk-evidence.json").read_text())["floor"]
        verdict = self.rh.area(row["id"]) / "risk.json"
        verdict.write_text(json.dumps(dict(risk=dict(level=floor, rationale="One new module with no sensitive path."))))
        self.finish(row, env, "approved", verdict)
        return row


PLAN = """## Criterion 1
%(criterion)s
Run the check and compare the result.
## Scope
- `src/feature_%(issue)d.py`
## Plan contents
File types: Python (PEP 8, the repository's review rules); self-check: `python3 -m py_compile src/feature_%(issue)d.py`.
Breaks: none.
Fact-checks: none.
"""

BEFORE_PUSH = "\n".join(["1. Linters: `python3 -m py_compile` exit 0; the affected suite exit 0.",
                         "2. Claims: the PR body states only what the diff does; checked against the diff.",
                         "3. Inputs: no inputs in this diff.",
                         "4. Parsers: no parsers in this diff.",
                         "5. Secrets: no secrets in this diff.",
                         "6. Guards: no guards in this diff."]) + "\n"


def _qa(self, lead, head, *, report=None):
    """QA's approval: one {criterion, evidence} per written criterion, in order, and the report (the project's QA table) in Markdown."""
    row = self.ask(lead, "codex-qa-analyst")
    assert row["stage"] == "qa", row
    assert row["inputHead"] == head
    env = self.begin(row)
    state = self.rh.journal()
    criteria = state["tasks"][str(lead["issue"])]["criteria"]
    sheet = self.rh.area(row["id"]) / "qa-assessment.json"
    sheet.write_text(json.dumps(dict(issue=lead["issue"], head=head, plan=state["actions"][row["id"]]["plan"],
                                     criteria=[dict(criterion=c, evidence="Ran the check on the head: it passed.") for c in criteria],
                                     report=report or "| Row | Result |\n| --- | --- |\n| unit | passed |\n",
                                     confidence=dict(level="C3"))))
    self.finish(row, env, "approved", sheet)
    return row


StubWorker.qa = _qa


def _completion(self, lead, head, *, title="[area] Add the feature", body=None):
    """The architect's completion stage: the pull request's title and body over the QA digest, on the registered task branch."""
    row = self.ask(lead, "application-architect")
    assert row["stage"] == "completion", row
    env = self.begin(row)
    state = self.rh.journal()
    task = state["tasks"][str(lead["issue"])]
    pr = self.rh.area(row["id"]) / "pr.json"
    pr.write_text(json.dumps(dict(issue=lead["issue"], head=head, qa=state["actions"][task["qaReceipt"]]["assessment"],
                                  branch=task["started"]["branch"], title=title,
                                  body=body or "Adds the feature.\n\nCloses #%d\n" % lead["issue"])))
    self.finish(row, env, "approved", pr)
    return row


StubWorker.completion = _completion


def _security(self, action, *, finding=None):
    """The security reviewer's assessment of the published head: it names the Task, PR, head and evidence the receipt assigned and
    finds nothing (pass) or the one finding given (fail: revision-required)."""
    packet = self.packet(action)
    self.ack(action)
    report = dict(issue=action["issue"], pr=action["pr"], head=action["head"], evidence=action["evidence"],
                  verdict="fail" if finding else "pass", findings=[finding] if finding else [])
    if packet.get("rechecks"):
        report["rechecks"] = [dict(id=r["id"], fixed=not finding, evidence="Read the corrected lines on the head: fixed.") for r in packet["rechecks"]]
    file = self.rh.root / ("security-%s.json" % action["id"][:12])
    file.write_text(json.dumps(report))
    self.settle_file(action, "revision-required" if finding else "approved", file)
    return report


def _delivery_review(self, action, *, findings=None):
    """The delivery reviewer's assessment: every written criterion passed, the checks it verified and no finding (Ready), or findings (Not Ready)."""
    packet = self.packet(action)
    self.ack(action)
    report = dict(issue=action["issue"], pr=action["pr"], head=action["head"], evidence=action["evidence"],
                  criteria=[dict(number=c["number"], result="failed" if findings else "passed", evidence="Read the diff and the QA report for it.")
                            for c in packet["task"]["criteria"]],
                  checks=["The hosted checks on the head passed.", "The QA report covers every criterion."], findings=list(findings or []))
    if packet["provenance"].get("manual"):
        report["provenance"] = [dict(claim=c, verified=True, evidence="Checked against the diff.") for c in packet["provenance"]["manual"]]
    file = self.rh.root / ("delivery-%s.json" % action["id"][:12])
    file.write_text(json.dumps(report))
    self.settle_file(action, "revision-required" if findings else "approved", file)
    return report


def _settle_file(self, action, verdict, file):
    self.call(action, "settle", verdict, file)
    self.rh.wait(lambda s: s["actions"][action["id"]]["status"] == "settled", "settlement of " + action["stage"])


StubWorker.security = _security
StubWorker.delivery_review = _delivery_review
StubWorker.settle_file = _settle_file


def _step_lead(self, lead, head, correction=None):
    """What the architect of a relaunched team asks for next, by the Task's stage; None while a turn it asked for is still open.
    Returns (what it asked, the head that turn delivered)."""
    state = self.rh.journal()
    issue = lead["issue"]
    stage = state["tasks"][str(issue)]["stage"]
    if any(a["issue"] == issue and a["stage"] != "issue-team" and a["status"] in ("reserved", "launched", "acknowledged")
           for a in state["actions"].values()):
        return None, head
    if stage == "development":
        change = correction or {"src/feature_%d.py" % issue: "RENAMED_VALUE = %d\n" % issue}
        _, new = self.developer(lead, files=change, message="Rename the constant\n\nRefs #%d\nLane: Standard\nThread 1: corrected - the constant is renamed\n" % issue)
        self.rh.wait(lambda s: s["tasks"][str(issue)]["stage"] != stage, "the Task to leave development", 90)
        return stage, new
    if stage == "conformance":
        self.conformance(lead, head)
    elif stage == "qa":
        self.qa(lead, head)
    elif stage == "completion":
        self.completion(lead, head)
    else:
        return None, head
    self.rh.wait(lambda s: s["tasks"][str(issue)]["stage"] != stage, "the Task to leave " + stage, 90)      # one request per stage
    return stage, head


StubWorker.step_lead = _step_lead
