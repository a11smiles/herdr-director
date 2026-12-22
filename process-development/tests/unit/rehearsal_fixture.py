"""A neutral project, a fake tracker and a recording fake Herdr for rehearsing the shared process end to end.

Nothing here names a real project. The tracker is a local JSON fixture served by a fake `gh`; Herdr is a recording
fake `hc`. The broker, the Director helpers and the Director client are the real programs from the shipped kit."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from kit.runtime.authority import Authority
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead

SLUG = "example/widgets"
IMAGE = "sha256:" + "ab" * 32
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "rehearsal"


def git(*args, cwd=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.test", *args],
                          cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def body(text, lane="Standard"):
    return "%s\n\n### Acceptance criteria\n- [ ] 1. %s\n\nLane: %s\n" % (text, text, lane)


def backlog(today):
    """Three Requirements and six Tasks. The Tasks of one parent are deliberately filed newest-number-first."""
    def task(number, parent, created, title):
        return dict(number=number, type="Task", parent=parent, status="Planned", iteration="it-1", createdAt=created,
                    title=title, body=body("The " + title.lower() + " works"), labels=[])
    def requirement(number, title):
        return dict(number=number, type="Requirement", parent=None, status="Todo", iteration="it-1",
                    createdAt="2026-12-01T08:00:00Z", title=title, body="Requirement " + title, labels=[])
    return dict(repo=SLUG, project=dict(id="PVT_fixture", number=1), iteration=dict(
        id="it-1", title="Sprint 1", startDate=(today - __import__("datetime").timedelta(days=1)).isoformat(), duration=14),
        issues=[requirement(10, "Export"), requirement(20, "Import"), requirement(30, "Search"),
                task(11, 10, "2026-12-02T11:00:00Z", "Export header"), task(12, 10, "2026-12-02T10:00:00Z", "Export rows"),
                task(21, 20, "2026-12-02T09:00:00Z", "Import parser"), task(22, 20, "2026-12-02T09:30:00Z", "Import report"),
                task(31, 30, "2026-12-02T12:00:00Z", "Search index"), task(32, 30, "2026-12-02T13:00:00Z", "Search ranking")])


def short_root():
    """A temporary folder short enough for the broker socket under its home: the run's short folder, else /tmp."""
    import tempfile
    return tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT") or "/tmp")


class Rehearsal:
    """One temporary installation: HOME, installed kit, project checkout, signed journal and broker configuration."""

    def __init__(self, root, source):
        self.root = Path(root).resolve()
        self.source = Path(source)
        self.home = self.root / "home"
        self.kit = self.home / ".process"
        self.project = self.root / "project"
        self.origin = self.root / "origin.git"
        self.tools = self.root / "tools"
        self.gh_file = self.root / "gh.json"
        self.hc_file = self.root / "hc.json"
        self.env = {}
        self.server = None

    def install(self, *, session_cap=None, cutoff=None, managed=False, hold=False, dirty=None):
        import datetime
        home, kit = self.home, self.kit
        kit.mkdir(parents=True)
        for entry in self.source.iterdir():
            (kit / entry.name).symlink_to(entry)
        self.tools.mkdir()
        for name in ("gh", "hc", "herdr-app"):
            (self.tools / name).symlink_to(FIXTURES / name)
        board = backlog(datetime.date.today())
        if dirty:
            dirty(board)  # the test's own damage to the board: missing lines, other statuses, blocked Tasks
        self.gh_file.write_text(json.dumps(board))
        self.hc_file.write_text(json.dumps(dict(next=2, terminals=dict(t1=dict(
            address="t1", state="live", cwd=str(self.project), parent=None, name="session", labels={"herdr.space": "s1", "herdr.tab": "s1"},
            argv=["claude"], keep=True, pid=4242, foreground=dict(pid=4242, argv=["claude"]),
            created_ms=1000, status=dict(app="claude-code"))))))
        git("init", "-q", "-b", "main", self.project)
        project = dict(repository=dict(slug=SLUG, defaultBranch="main"),
                       tracker=dict(kind="github-project", number=1, owner="example", statusField="Status",
                                    iterationField="Iteration", openStatuses=["In Progress", "Not Ready"], doneStatus="Done"),
                       train=dict(mergedStatus="Merged"), labels=dict(stream=[]))
        if managed:
            # The shape of a real adopting project: a managed board (named Project, default statuses) with the project's
            # iteration chosen by title. Every other value comes from the shared defaults.
            project = dict(repository=dict(slug=SLUG), tracker=dict(number=1, statuses={}),
                           director=dict(settings=dict(iteration="Sprint 1", acknowledgmentDeadlineSeconds=1800,
                                                       memoryFloorGiB=0)))  # the host's free memory must not decide the test
        settings = project.setdefault("director", dict(settings={}))["settings"] if (session_cap is not None or hold) else None
        if session_cap is not None:
            settings["sessionCap"] = session_cap
        if hold:
            settings["holdExistingBacklog"] = True
        (self.project / ".process").mkdir()
        (self.project / ".process/project.json").write_text(json.dumps(project))
        (self.project / "README.md").write_text("widgets\n")
        git("add", ".process/project.json", "README.md", cwd=self.project)
        git("commit", "-q", "-m", "base", cwd=self.project)
        git("init", "--bare", "-q", "-b", "main", self.origin)
        git("remote", "add", "origin", str(self.origin), cwd=self.project)
        git("push", "-q", "origin", "main", cwd=self.project)
        self.revision = git("rev-parse", "HEAD", cwd=self.project)
        key = self.root / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        self.trust = self.root / "trust"
        principals = "process-owner,process-journal,director-retirement"
        self.trust.write_text(principals + " " + key.with_suffix(".pub").read_text())
        self.key = key
        cache, witness = self.root / "cache", self.root / "head"
        self.store = SignedJournal(Journal(cache, str(self.origin)), SLUG, Authority(self.trust), key, ObservedHead(witness))
        state = new_state(SLUG)
        if cutoff is not None:
            state["scopeIntake"] = cutoff
        self.store.append(None, state)
        from kit.runtime.registration import worker_targets
        from kit.runtime.config import project_binding
        binding = project_binding(self.project)
        harnesses = {name: {} for name in ("claude", "codex", "copilot")}
        targets = worker_targets(dict(harnesses=harnesses), binding["project"])
        (kit / "brokers").mkdir()
        self.config = kit / "brokers" / (hashlib.sha256(SLUG.encode()).hexdigest() + ".json")
        (kit / "channels").mkdir(mode=0o700)
        self.sock = kit / "channels" / self.config.stem[:24]
        self.director_spec = dict(harness="claude", name="director", brief="Run the project.")
        self.config.write_text(json.dumps(dict(
            project=SLUG, machine="host", worktree=str(self.project), remote=str(self.origin), cache=str(cache), witness=str(witness),
            allowedSigners=str(self.trust), signingKey=str(key), directorSigningKey=str(key), retirementSigningKey=str(key),
            agentSocket=str(self.sock), targets=targets, director=self.director_spec, dispatchEnabled=None, trainEnabled=None, sessionTimersEnabled=None,
            automaticSources=True, workerImage=IMAGE, checkoutRoot=str(self.root / "workers"), installedHerdr=str(self.source.parent),
            taskSources={})))
        self.config.chmod(0o600)
        (self.root / "workers").mkdir(mode=0o700)
        self.env = dict(os.environ, HOME=str(home), PATH=str(self.tools) + os.pathsep + os.environ["PATH"],
                        REHEARSAL_GH=str(self.gh_file), REHEARSAL_HC=str(self.hc_file), HC_TERMINAL_ID="t1",
                        HERDR_APP_HOME=str(self.source.parent), GIT_CONFIG_NOSYSTEM="1")
        return self

    def serve(self):
        self.errors = (self.root / "broker.err").open("w")
        self.server = subprocess.Popen([self.kit / "bin/process-broker", "serve", "--config", self.config], env=self.env,
                                       stderr=self.errors, stdout=subprocess.DEVNULL, text=True)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not self.sock.exists():
            if self.server.poll() is not None:
                raise RuntimeError((self.root / "broker.err").read_text())
            time.sleep(.05)
        return self.server

    def stop(self):
        if self.server and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait()
        if self.server:
            self.errors.close()
        self.end_strays()

    def strays(self):
        """Every process that still belongs to this installation: its command line or its environment names the
        installation's folder. The start helper detaches itself and the broker's helpers outlive it for a moment."""
        listing = subprocess.run(["ps", "-axEo", "pid=,command="], capture_output=True, text=True, errors="replace").stdout
        found = []
        for line in listing.splitlines():
            pid, _, command = line.strip().partition(" ")
            if pid.isdigit() and int(pid) != os.getpid() and str(self.root) in command and " -axEo pid=,command=" not in command:
                found.append(int(pid))
        return found

    def stop_core(self):
        """Stop a real Herdr core that something started under this home. Its daemon is not a child of the test and
        carries no trace of the folder in its command line, so only its own stop command reaches it."""
        import shutil
        state = self.home / ".local/state/herdr-core"
        if not state.is_dir():
            return False
        path = os.pathsep.join(part for part in os.environ["PATH"].split(os.pathsep) if part != str(self.tools))
        real = shutil.which("hc", path=path)
        if real:
            env = {key: value for key, value in dict(os.environ, HOME=str(self.home), PATH=path).items()
                   if not key.startswith(("HC_", "XDG_"))}
            subprocess.run([real, "server", "stop"], env=env, capture_output=True, timeout=30)
        return True

    def end_strays(self, patience=20):
        """Stop them before the folder is removed: a helper that runs on would write into a folder that is gone,
        or keep a daemon alive under this home."""
        import signal
        self.stop_core()
        deadline = time.monotonic() + patience
        for sig in (signal.SIGTERM, signal.SIGKILL):
            while True:
                pids = self.strays()
                for pid in pids:
                    try:
                        os.kill(pid, sig)
                    except (ProcessLookupError, PermissionError):
                        pass
                if not pids or time.monotonic() >= deadline:
                    break
                time.sleep(.2)
            if not pids:
                return
            deadline = time.monotonic() + 5

    def area(self, action):
        return self.root / "workers" / (hashlib.sha256(SLUG.encode()).hexdigest() + "-" + action)

    def run(self, command, extra, **options):
        return subprocess.run([str(c) for c in command], env=dict(self.env, **extra), capture_output=True, text=True,
                              timeout=180, **options)

    def worker_env(self, action, terminal, *, grant=None, outbox=None):
        base = self.area(action["id"])
        return dict(PROCESS_WORKER_GRANT=str(grant or base / "grant"), PROCESS_WORKER_OUTBOX=str(outbox or base / "outbox"),
                    HC_TERMINAL_ID=terminal)

    def mailbox(self, lead):
        """The environment of the architect's own terminal: its private command mailbox."""
        base = self.area(lead["id"])
        return dict(PROCESS_DIRECTOR_REQUESTS=str(base / "outbox"), PROCESS_DIRECTOR_REPLIES=str(base / "grant/team-replies"),
                    PROCESS_ISSUE_TEAM_MAILBOX="1")

    def wait(self, condition, what, seconds=120):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = condition(self.journal())
            if value:
                return value
            time.sleep(.5)
        raise AssertionError("timed out waiting for " + what + "\n" + (self.root / "broker.err").read_text()[-2000:])

    def terminals_for(self, action):
        return self.journal()["actions"][action]["terminal"]

    def set_ready(self, pulls):
        """Mark each Task Ready with one open pull request and a Ready verdict on that exact head; the dict order is filing order."""
        data = json.loads(self.gh_file.read_text())
        for index, (issue, number) in enumerate(pulls.items()):
            row = next(r for r in data["issues"] if r["number"] == issue)
            head = "%040x" % number
            row.update(status="Ready", prs=[dict(number=number, headRefOid=head, createdAt="2026-12-0%dT00:00:00Z" % (3 + index))],
                       comments=["<!-- review-verdict head=%s verdict=Ready at=2026-12-05T00:00:00Z -->" % head])
        self.gh_file.write_text(json.dumps(data))
        self.record_delivered(pulls)

    def record_delivered(self, pulls):
        """The journal has each Task complete at its Ready head, as the process leaves it once the delivery review gave Ready;
        a Task the journal does not know stays unknown to it."""
        parent, state = self.store.read()
        state = json.loads(json.dumps(state))
        for issue, number in pulls.items():
            task = state.get("tasks", {}).get(str(issue))
            if task is not None:
                head = "%040x" % number
                task.update(stage="complete", completionCheck=dict(head=head, next="complete", pr=number, status="Ready"),
                            publication=dict(head=head, pr=number, merged=False))
        self.store.append(parent, state)

    def terminals(self):
        return json.loads(self.hc_file.read_text())["terminals"]

    def calls(self, op=None):
        path = self.root / "hc-calls.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if op is None or r["op"] == op]

    def journal(self):
        return self.store.read()[1]
