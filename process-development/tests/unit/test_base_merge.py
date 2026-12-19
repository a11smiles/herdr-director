"""A Task whose head conflicts with the moved default branch returns to development with the merge prepared."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace

from kit.runtime import base_merge
from kit.runtime.base_merge import pending, pending_source, prepare, route, unresolved
from kit.runtime.dispatch import Refused
from kit.runtime.task_publication import TaskPublication, push_task_branch


def git(repo, *args, data=None):
    env = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_AUTHOR_DATE="1700000000 +0000", GIT_COMMITTER_DATE="1700000000 +0000", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_NOSYSTEM="1", PATH="/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, input=data, env=env).stdout.strip()


def commit(repo, files, message):
    for name, text in files.items():
        (repo/name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class Project:
    """A repository whose task branch and default branch both changed app.txt, and (optionally) only other files."""
    def __init__(self, tmp, conflict=True):
        self.repo = Path(tmp)/"repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        start = commit(self.repo, {"app.txt": "one\ntwo\nthree\n", "other.txt": "x\n"}, "start")
        git(self.repo, "checkout", "-q", "-b", "task")
        self.head = commit(self.repo, {"app.txt": "one\ntask\nthree\n"}, "task work")
        git(self.repo, "checkout", "-q", "main")
        self.base = commit(self.repo, {"app.txt": "one\nmain\nthree\n"} if conflict else {"other.txt": "y\n"}, "train")
        self.start = start
        self.cfg = dict(witness=str(Path(tmp)/"w.json"))
        self.source = dict(repository=str(self.repo/".git"), revision=self.head, verifiedHistory=True)
        self.cache = lambda cfg, source: dict(repository=str(self.repo/".git"), revision=source["revision"])

    def make(self, cfg, source, head, base, branch, trailer):
        return prepare(cfg, source, head, base, branch, trailer, cache=self.cache)

    def state(self, **task):
        return dict(actions=dict(dev=dict(id="dev", issue=7, stage="development", disposition="approved", head=self.head)),
                    tasks={"7": dict(stage="publish-task-pr", active=None, artifact="dev", correction=None, resolved=[], **task)})

    def route(self, state):
        return route(self.cfg, dict(branch="main", root=str(self.repo)), state, 7, Path(self.cfg["witness"]).with_suffix(".pr-evidence"),
                     head_of=lambda binding: self.base, make=self.make, lane_of=lambda cfg, task: "Standard",
                     source_of=lambda cfg, state, issue: self.source)


class PrepareTests(unittest.TestCase):
    def test_a_conflict_becomes_one_reproducible_merge_commit_with_the_conflicts_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            made = project.make(project.cfg, project.source, project.head, project.base, "main", "Refs #7\nLane: Standard\n")
            self.assertEqual(made["files"], ["app.txt"])
            self.assertEqual(project.make(project.cfg, project.source, project.head, project.base, "main", "Refs #7\nLane: Standard\n"), made)
            repo = base_merge.store(project.cfg)/(made["merge"]+".git")
            self.assertEqual(git(repo, "log", "-1", "--format=%P", made["merge"]).split(), [project.head, project.base])
            message = git(repo, "log", "-1", "--format=%B", made["merge"])
            self.assertIn("Refs #7\nLane: Standard", message)
            self.assertIn("- app.txt", message)
            self.assertEqual(unresolved(repo, made["merge"], made["files"]), ["app.txt"])
            self.assertEqual(unresolved(repo, project.head, made["files"]), [])

    def test_a_branch_that_is_only_behind_or_already_holds_the_base_needs_no_developer(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp, conflict=False)
            self.assertIsNone(project.make(project.cfg, project.source, project.head, project.base, "main", ""))
            self.assertIsNone(project.make(project.cfg, project.source, project.head, project.start, "main", ""))
            self.assertIsNone(project.route(project.state()))


class RouteTests(unittest.TestCase):
    def test_a_conflicting_head_returns_to_development_as_a_gate_correction_with_a_turn_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            state = project.state(ownerTurns=dict(qa=1), publicationError=dict(stage="publish-task-pr"))
            changes = project.route(state)
            merge = changes["baseMerge"]
            self.assertEqual((changes["stage"], changes["correction"], changes["gateCorrection"], changes["publicationError"]),
                             ("development", merge["digest"], dict(head=project.head, digest=merge["digest"]), None))
            self.assertEqual((merge["head"], merge["base"], merge["files"]), (project.head, project.base, ["app.txt"]))
            self.assertEqual(changes["ownerTurns"], dict(development=1, conformance=1, qa=2, completion=1))
            task = state["tasks"]["7"]
            task.update(changes)
            self.assertEqual(pending(task), merge)
            source = pending_source(project.cfg, task, project.head)
            self.assertEqual((source["revision"], source["verifiedHistory"]), (merge["merge"], True))
            # the merge is the developer's start only while it is owed, on the head it was made for
            self.assertIsNone(pending_source(project.cfg, task, "f"*40))
            self.assertIsNone(pending_source(project.cfg, dict(task, stage="conformance"), project.head))
            task.pop("gateCorrection")
            self.assertIsNone(pending(task))
            self.assertIsNone(pending_source(project.cfg, task, project.head))

    def test_a_task_with_a_turn_in_flight_a_correction_owed_or_no_delivered_head_is_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            for label, task in (("active", dict(active="x")), ("gate", dict(gateCorrection=dict(head="h", digest="d"))),
                                ("correction", dict(correction="c")), ("no head", dict(artifact=None))):
                with self.subTest(label):
                    state = project.state()
                    state["tasks"]["7"].update(task)
                    self.assertIsNone(project.route(state))

    def test_a_missing_prepared_merge_refuses_the_developer_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            task = dict(stage="development", gateCorrection=dict(head=project.head, digest="d"),
                        baseMerge=dict(head=project.head, base=project.base, merge="a"*40, files=["app.txt"], digest="d"))
            with self.assertRaisesRegex(Refused, "prepared merge"):
                pending_source(project.cfg, task, project.head)


class PublicationTests(unittest.TestCase):
    def publication(self, tmp):
        return TaskPublication(dict(witness=str(Path(tmp)/"w.json")), None, lambda: True)

    def test_a_held_publication_says_why_once_and_names_the_openers_last_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.publication(tmp)
            witness = Path(tmp)/"w.json"
            from kit.runtime.plans import save_bytes
            log = save_bytes(witness.with_suffix(".pr-evidence"), b"\nRefused: the branch conflicts with main's head abc; merge main into it\n")
            error = Refused(f"project PR opener needs readback (exit 2, log {log})")
            out = io.StringIO()
            with redirect_stderr(out):
                service._say_held("7", "publish-task-pr", error, witness)
                service._say_held("7", "publish-task-pr", error, witness)
                service._say_held("7", "publish-task-pr", Refused("another reason"), witness)
            lines = out.getvalue().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn("Task #7 publication held at publish-task-pr: Refused", lines[0])
            self.assertIn("the branch conflicts with main's head abc", lines[0])
            self.assertIn("another reason", lines[1])
            service.close()

    def test_a_finished_task_a_train_left_out_for_a_conflict_returns_to_development_under_a_new_lead(self):
        from unittest.mock import Mock, patch
        from kit.runtime import task_publication as tp
        from kit.runtime.base_merge import team_key
        from test_effects import MemoryStore
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore()
            store.state.update(owner=dict(machine="m"), project="o/r",
                               jobs=dict(a=dict(job="train-build", state="complete")),
                               tasks={"7": dict(stage="complete", active=None, artifact="dev", correction=None,
                                                publication=dict(pr=12, head="h"*40)),
                                      "8": dict(stage="complete", active=None, artifact="dev", publication=dict(pr=13, head="h"*40))},
                               actions=dict(dev=dict(id="dev", issue=7, stage="development", disposition="approved", head="h"*40)))
            service = TaskPublication(dict(machine="m", witness=tmp+"/head", worktree=tmp), store, lambda: True)
            self.addCleanup(service.close)
            moved = dict(stage="development", correction="d", gateCorrection=dict(head="h"*40, digest="d"),
                         baseMerge=dict(head="h"*40, base="b"*40, merge="m"*40, files=["app.txt"], digest="d"))
            drops = Mock(side_effect=lambda cfg, state, pulls: {(12, "h"*40): {}} if list(pulls)[0]["pr"] == 12 else {})
            with patch.object(tp, "project_binding", return_value=dict(slug="o/r", branch="main")), patch.object(tp, "advance_migrations"), \
                    patch("kit.runtime.owner_park.park_exhausted"), patch("kit.runtime.owner_stop.advance"), \
                    patch("kit.runtime.review_repair.published_conflicts", drops), \
                    patch("kit.runtime.base_merge.route", return_value=moved) as route, redirect_stderr(io.StringIO()):
                service.advance()
                self.assertEqual(route.call_count, 1)  # the Task the train kept is never measured
                self.assertEqual(drops.call_count, 2)
                service.advance()
                self.assertEqual(drops.call_count, 2)  # one reading for each train build
            task = store.state["tasks"]["7"]
            self.assertEqual((task["stage"], task["baseMerge"]["merge"], store.state["tasks"]["8"]["stage"]),
                             ("development", "m"*40, "complete"))
            # the lead that saw the Task to Ready is settled, so the reopened Task gets a new one
            ready = dict(readyReceipt="rv")
            self.assertNotEqual(team_key(task, ready, "k"), "k")
            self.assertEqual(team_key(task, ready, "k"), team_key(task, ready, "k"))
            self.assertEqual(team_key(task, {}, "k"), "k")
            self.assertEqual(team_key(dict(task, stage="complete"), ready, "k"), "k")
            self.assertEqual(team_key(dict(stage="development"), ready, "k"), "k")

    def test_a_task_a_train_dropped_for_a_conflict_with_another_member_returns_to_development_with_that_side(self):
        from unittest.mock import Mock, patch
        from kit.runtime import task_publication as tp
        from kit.runtime.base_merge import member_conflict, team_key
        from kit.runtime.gate_findings import finding_files
        from kit.runtime.plans import read_plan
        from test_effects import MemoryStore
        head = "h" * 40
        drop = dict(pr=12, head=head, reason="conflict", files=["app.txt", "gone.txt"], against_pr=9)
        rejection = dict(record="r", train="train/x", drop=drop)
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore()
            store.state.update(owner=dict(machine="m"), project="o/r", jobs=dict(a=dict(job="train-build", state="complete")),
                               tasks={"7": dict(stage="complete", active=None, artifact="dev", correction=None, readyReceipt="rv",
                                                publication=dict(pr=12, head=head))},
                               actions=dict(dev=dict(id="dev", issue=7, stage="development", disposition="approved", head=head)))
            service = TaskPublication(dict(machine="m", witness=tmp+"/head", worktree=tmp), store, lambda: True)
            self.addCleanup(service.close)
            sides = lambda source, name: "their line\n" if name == "app.txt" else None
            made = lambda cfg, state, issue, storage, found: member_conflict(cfg, state, issue, storage, found,
                                                                             reference=lambda: dict(repository="x", revision="t"), show=sides)
            out = io.StringIO()
            with patch.object(tp, "project_binding", return_value=dict(slug="o/r", branch="main")), patch.object(tp, "advance_migrations"), \
                    patch("kit.runtime.owner_park.park_exhausted"), patch("kit.runtime.owner_stop.advance"), \
                    patch("kit.runtime.review_repair.published_conflicts", return_value={(12, head): rejection}), \
                    patch("kit.runtime.base_merge.route", return_value=None), \
                    patch("kit.runtime.base_merge.member_conflict", made), redirect_stderr(out):
                service.advance()
            task = store.state["tasks"]["7"]
            self.assertEqual((task["stage"], task["correction"], task["gateCorrection"]["head"]), ("development", task["trainConflict"]["digest"], head))
            self.assertEqual(task["ownerTurns"]["development"], 1)
            packet = json.loads(read_plan(Path(tmp) / "head.pr-evidence", task["correction"]))
            self.assertEqual((packet["gate"], packet["against"], packet["theirs"]), ("train-conflict", 9, {"app.txt": "their line\n", "gone.txt": None}))
            self.assertIn("conflicts with pull request #9", packet["instruction"])
            self.assertEqual(finding_files(Path(tmp) / "head.pr-evidence", task["correction"]), ["app.txt", "gone.txt"])
            self.assertIn("Task #7 returns to development: the train left PR #12 out for a conflict with PR #9 in app.txt", out.getvalue())
            # the lead that saw it to Ready is settled: the reopened Task gets a new one
            self.assertNotEqual(team_key(task, dict(readyReceipt="rv"), "k"), "k")
            # a correction already under way, or a head the drop does not name, changes nothing
            state = store.state
            self.assertIsNone(member_conflict({}, state, 7, Path(tmp), rejection, reference=lambda: {}, show=sides))
            state["tasks"]["7"].update(gateCorrection=None, correction=None)
            self.assertIsNone(member_conflict({}, state, 7, Path(tmp), dict(rejection, drop=dict(drop, head="o" * 40)),
                                              reference=lambda: {}, show=sides))

    def test_a_failed_route_is_reported_and_leaves_the_recorded_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.publication(tmp)
            turn = SimpleNamespace(binding=dict(branch="main", root=tmp), state=dict(tasks={"7": dict(stage="publish-task-pr", artifact="dev")},
                                   actions=dict(dev=dict(head="h"*40))), issue=7, key="7", witness=Path(tmp)/"w.json")
            out = io.StringIO()
            with redirect_stderr(out):
                self.assertIsNone(service._base_moved(turn))
            self.assertIn("Task #7 base merge pending", out.getvalue())
            # The same failure is said once, tried less often as it repeats, and raised as a defect when it lasts.
            from unittest.mock import patch
            from kit.runtime import task_publication as tp
            clock = [tp.time.monotonic() + 100]
            failing = patch("kit.runtime.base_merge.route", side_effect=Refused(
                "unable to verify promotion Git source: git fetch failed (exit 128): fatal: bad object"))
            with redirect_stderr(out), patch.object(tp.time, "monotonic", lambda: clock[0]), failing as route:
                for _ in range(40):
                    clock[0] += 60
                    self.assertIsNone(service._base_moved(turn))
                self.assertLess(route.call_count, 20)
            self.assertEqual(out.getvalue().count("Task #7 base merge pending"), 2)
            self.assertIn("git fetch failed (exit 128): fatal: bad object", out.getvalue())
            self.assertIn("Process defect: Task #7 base merge has failed 10 passes in a row", out.getvalue())
            with redirect_stderr(out), patch.object(tp.time, "monotonic", lambda: clock[0] + 600), \
                    patch("kit.runtime.base_merge.route", return_value=None):
                self.assertIsNone(service._base_moved(turn))
            self.assertIn("Process defect ended: Task #7 base merge works again", out.getvalue())
            service.close()

    def test_a_refused_publication_or_an_unmergeable_pr_sends_the_task_back_and_a_clean_head_is_measured_once(self):
        from unittest.mock import Mock, patch
        from kit.runtime import task_publication as tp
        from test_effects import MemoryStore
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore()
            store.state.update(owner=dict(machine="m"), project="o/r",
                               tasks={"7": dict(stage="publish-task-pr", active=None, artifact="dev", correction=None, resolved=[])},
                               actions=dict(dev=dict(id="dev", issue=7, stage="development", disposition="approved", head="h"*40)))
            service = TaskPublication(dict(machine="m", witness=tmp+"/head", worktree=tmp), store, lambda: True)
            self.addCleanup(service.close)
            moved = dict(stage="development", correction="d", gateCorrection=dict(head="h"*40, digest="d"), publicationError=None,
                         baseMerge=dict(head="h"*40, base="b"*40, merge="m"*40, files=["app.txt"], digest="d"))
            with patch.object(tp, "project_binding", return_value=dict(slug="o/r", branch="main")), patch.object(tp, "advance_migrations"), \
                    patch("kit.runtime.owner_park.park_exhausted"), patch("kit.runtime.owner_stop.advance"), \
                    patch("kit.runtime.base_merge.route", return_value=moved) as route, redirect_stderr(io.StringIO()) as out:
                service.advance(publish=Mock(side_effect=Refused("project PR opener needs readback (exit 2, log x)")), materialize=Mock())
                task = store.state["tasks"]["7"]
                self.assertEqual((task["stage"], task["baseMerge"]["merge"], task["publicationError"]), ("development", "m"*40, None))
                self.assertIn("Task #7 returns to development: main moved to "+"b"*12, out.getvalue())
                # a published PR that GitHub reports as unmergeable takes the same road
                task.update(stage="verify-task-completion")
                task.pop("baseMerge")
                state = store.read()[1]
                turn = tp._Turn(binding=dict(slug="o/r", branch="main"), state=state, key="7", task=state["tasks"]["7"], issue=7,
                                witness=Path(tmp)/"head", starting=False, measured_tip=None, fence=lambda: None,
                                funcs=dict(complete=Mock(return_value=dict(next="resolve-task-gates", head="h"*40, failed=["mergeable"]))))
                self.assertEqual(service._completion_changes(turn)["stage"], "development")
                turn.funcs["complete"].return_value = dict(next="resolve-task-gates", head="h"*40, failed=["checks"])
                calls = route.call_count
                self.assertNotIn("stage", service._completion_changes(turn))
                self.assertEqual(route.call_count, calls)
            # a head found to merge cleanly with this default-branch head is not measured again
            with patch("kit.runtime.base_merge.default_head", return_value="b"*40), \
                    patch("kit.runtime.base_merge.prepare", return_value=None) as prepare, \
                    patch("kit.runtime.worker_receipts.source_for", return_value={}), \
                    patch("kit.runtime.scope_intake.delivery_lane", return_value=None):
                task.update(stage="publish-task-pr", correction=None)
                task.pop("gateCorrection")
                state = store.read()[1]
                turn = SimpleNamespace(binding=dict(branch="main"), state=state, issue=7, key="7", witness=Path(tmp)/"head")
                self.assertIsNone(service._base_moved(turn))
                self.assertIsNone(service._base_moved(turn))
                self.assertEqual(prepare.call_count, 1)

    def test_the_resolved_head_is_pushed_over_the_head_the_process_pushed_before_the_base_moved(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            git(project.repo, "checkout", "-q", "task")
            resolved = commit(project.repo, {"app.txt": "one\nboth\nthree\n"}, "resolve")
            remote = Path(tmp)/"remote.git"
            git(tmp, "init", "-q", "--bare", str(remote))
            git(project.repo, "push", "-q", str(remote), project.head+":refs/heads/task")
            git(project.repo, "remote", "add", "origin", str(remote))
            ref = "refs/heads/task"
            with self.assertRaisesRegex(Refused, "another writer"):
                push_task_branch(project.repo, {}, None, False, resolved, ref, lambda: None)
            with self.assertRaisesRegex(Refused, "another writer"):
                push_task_branch(project.repo, dict(baseMerge=dict(head="e"*40)), None, False, resolved, ref, lambda: None)
            push_task_branch(project.repo, dict(baseMerge=dict(head=project.head)), None, False, resolved, ref, lambda: None)
            self.assertEqual(git(remote, "rev-parse", ref), resolved)


HEAD, MERGE = "h"*40, "m"*40


def owed(turns=5, used=1):
    """Issue 7 back in development with the merge of the moved default branch owed on its delivered head."""
    history = [f"d{n}" for n in range(used)]
    actions = {key: dict(id=key, epoch=1, issue=7, stage="development", cause="c"+key, ordinal=n+1, status="settled",
                         disposition="approved", head=HEAD, plan="pl") for n, key in enumerate(history)}
    task = dict(stage="development", active=None, artifact=history[-1], criteria=["AC1"], correction="d", resolved=[], approvedPlan="pl",
                historyBaseline=dict(remaining=dict(development=turns)), gateCorrection=dict(head=HEAD, digest="d"),
                ownerTurns=dict(development=1), started=dict(plan="pl"), launchAdmission=dict(requiresStart=True),
                baseMerge=dict(head=HEAD, base="b"*40, merge=MERGE, files=["app.txt"], digest="d"))
    return dict(project="p", epoch=1, owner=dict(machine="m", terminal="t"), requests={}, actions=actions,
                stages={"7/development": history}, tasks={"7": task})


class LeadTests(unittest.TestCase):
    def test_the_merge_turn_starts_on_the_prepared_merge_and_its_added_turn_keeps_the_stage_open(self):
        from kit.runtime.base_merge import turn_start
        state = owed()
        action = dict(stage="development", cause="correction/d", gateEvidence="d")
        task = state["tasks"]["7"]
        self.assertEqual(turn_start(task, action, HEAD), MERGE)
        # a review of the same head, another head, and a gate correction of any other kind start on the delivered head
        self.assertEqual(turn_start(task, dict(stage="conformance", gateEvidence="d"), HEAD), HEAD)
        self.assertEqual(turn_start(task, action, "g"*40), "g"*40)
        self.assertEqual(turn_start(task, dict(action, gateEvidence="other"), HEAD), HEAD)
        # every development turn already used: the turn the merge added still leaves the stage open
        from kit.runtime.dispatch import exhausted_stages
        state = owed(turns=2, used=2)
        self.assertEqual(exhausted_stages(state, state["tasks"]["7"], 7, ["development"]), [])
        state["tasks"]["7"]["ownerTurns"] = {}
        self.assertEqual(exhausted_stages(state, state["tasks"]["7"], 7, ["development"]), ["development"])

    def test_the_lead_is_told_to_dispatch_development_for_the_moved_base(self):
        from kit.runtime.base_merge import lead_step
        task = owed()["tasks"]["7"]
        step = lead_step(task, 7, "developer")
        self.assertEqual((step["next"], step["role"], step["approvedPlan"], step["baseMerge"]),
                         ("dispatch-role", "developer", "pl", dict(base="b"*40, files=["app.txt"])))
        self.assertTrue(step["reason"].startswith("base moved: merge the default branch at "+"b"*40))
        self.assertIsNone(lead_step(dict(task, active="turn"), 7, "developer"))
        self.assertIsNone(lead_step(dict(task, stage="conformance"), 7, "developer"))
        task.pop("gateCorrection")
        self.assertIsNone(lead_step(task, 7, "developer"))

    def test_the_owed_merge_and_its_resolution_each_wake_the_lead(self):
        from unittest.mock import Mock, patch
        from kit.runtime.issue_team import wake_architect
        state = owed()
        lead = dict(id="lead", issue=7, terminal="t2", status="acknowledged")
        state["actions"]["lead"] = lead
        state["actions"]["d0"]["architectRequest"] = dict(lead="lead")
        state["issueTeams"] = {"7": "lead"}
        channel = SimpleNamespace(cfg=dict(worktree="/project"), enabled=lambda: True, store=Mock())
        channel.store.read.return_value = ("tip", state)
        with tempfile.TemporaryDirectory() as tmp, patch("kit.runtime.herdr.find_launch", return_value="t2"), \
                patch("kit.runtime.herdr.worker_launch_parent", return_value="director"), \
                patch("kit.runtime.issue_team.subprocess.run") as send:
            wake_architect(channel, Path(tmp), state, lead)
            wake_architect(channel, Path(tmp), state, lead)
            self.assertEqual(send.call_count, 1)
            merged = state["tasks"]["7"].pop("baseMerge")
            wake_architect(channel, Path(tmp), state, lead)
            self.assertEqual(send.call_count, 2)
            state["tasks"]["7"]["baseMerge"] = merged
            state["tasks"]["7"].pop("gateCorrection")
            wake_architect(channel, Path(tmp), state, lead)
            self.assertEqual(send.call_count, 3)


class SettlementTests(unittest.TestCase):
    def settle(self, project, state, head, action):
        from unittest.mock import patch
        from kit.runtime import worker_receipts
        area = Path(project.cfg["witness"]).parent/"area"
        seen = {}
        def import_head(area, source, head, *, scope, attribution=None, protected=(), beyond=None, rounds=()):
            seen.update(source=source, scope=list(scope))
        with patch.object(worker_receipts, "read_plan", return_value=b"plan"), patch.object(worker_receipts, "extract_scope", return_value=["src"]), \
                patch.object(worker_receipts, "import_head", import_head), patch("kit.runtime.instruction_sources.protected_files", return_value=()), \
                patch.object(worker_receipts, "action_area", return_value=Path(project.repo)), \
                patch("kit.runtime.base_merge.unresolved", side_effect=lambda repo, head, files: self.left):
            worker_receipts.verify_worker_head(project.cfg, area, state, action, head)
        return seen

    def test_the_merge_turn_is_verified_from_the_prepared_merge_with_the_conflicted_files_in_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            state = project.state(criteria=["AC1"])
            state["tasks"]["7"].update(project.route(state))
            merge = state["tasks"]["7"]["baseMerge"]
            action = dict(id="turn", issue=7, stage="development", plan="pl", gateEvidence=merge["digest"])
            self.left = []
            seen = self.settle(project, state, "f"*40, action)
            self.assertEqual((seen["source"]["revision"], seen["scope"]), (merge["merge"], ["src", "app.txt"]))
            self.left = ["app.txt"]
            with self.assertRaisesRegex(Refused, "conflict markers remain in app.txt"):
                self.settle(project, state, "f"*40, action)
            # any other development turn keeps the plan's own scope and the delivered head as its start
            state["tasks"]["7"].pop("gateCorrection")
            seen = self.settle(project, state, "f"*40, dict(action, gateEvidence="other"))
            self.assertEqual((seen["source"]["revision"], seen["scope"]), (project.head, ["src"]))


if __name__ == "__main__":
    unittest.main()
