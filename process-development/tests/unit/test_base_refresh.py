"""A Task's base is brought up to the default branch by the process before a developer is given its checkout."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime import base_refresh
from kit.runtime.artifacts import import_head
from kit.runtime.dispatch import Refused
from kit.runtime.workspace import checkout

from test_base_merge import commit, git

SCOPE = "# Plan\n\n## Scope\n\n- `app.txt`\n"
PROTOTYPE = "design/prototypes/website/SiteHome.dc.html"


class World:
    """A repository whose Task head changed app.txt while main later added the Task's prototype (and, when asked, also
    changed app.txt, which conflicts)."""
    def __init__(self, tmp, conflict=False):
        self.repo = Path(tmp)/"repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.start = commit(self.repo, {"app.txt": "one\ntwo\nthree\n"}, "start")
        git(self.repo, "checkout", "-q", "-b", "task")
        self.head = commit(self.repo, {"app.txt": "one\ntask\nthree\n"}, "task work")
        git(self.repo, "checkout", "-q", "main")
        (self.repo/PROTOTYPE).parent.mkdir(parents=True)
        files = {PROTOTYPE: "<html>prototype</html>\n"}
        if conflict:
            files["app.txt"] = "one\nmain\nthree\n"
        self.base = commit(self.repo, files, "owner design prototypes")
        self.cfg = dict(witness=str(Path(tmp)/"w.json"), checkoutRoot=str(Path(tmp)/"checkouts"))
        self.source = dict(repository=str(self.repo/".git"), revision=self.head, verifiedHistory=True)
        self.cache = lambda cfg, source: dict(repository=str(self.repo/".git"), revision=source["revision"])

    def measure(self, head=None, base=None):
        return base_refresh.measure(self.cfg, self.source, head or self.head, base or self.base, "main", "Refs #123\n",
                                    cache=self.cache)

    def state(self, **task):
        task = dict(dict(stage="development", approvedPlan="p"*64, criteria=[f"The page matches `{PROTOTYPE}`."],
                         launchAdmission=dict(writeFiles=["app.txt"], source=dict(ref="refs/heads/main", revision=self.head))), **task)
        return dict(tasks={"123": task}, actions={}, stages={})

    def refresh(self, state, now=1000, **kwargs):
        return base_refresh.refresh_task(self.cfg, state, 123, self.base, now, make=lambda *args: self.measure_args(*args),
                                         plain=lambda cfg, live, issue: self.source, lane_of=lambda cfg, task: "Standard",
                                         **kwargs)

    def measure_args(self, cfg, source, head, base, branch, trailer):
        return base_refresh.measure(cfg, source, head, base, branch, trailer, cache=self.cache)


class MeasureTests(unittest.TestCase):
    def test_main_that_the_head_lacks_is_merged_by_the_process_without_touching_the_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            made = world.measure()
            self.assertEqual((made["files"], made["head"], made["base"]), ([], world.head, world.base))
            repo = base_refresh.store(world.cfg)/("refresh-"+made["key"]+".git")
            self.assertEqual(git(repo, "log", "-1", "--format=%P", made["merge"]).split(), [world.head, world.base])
            self.assertEqual(git(repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>", made["merge"]),
                             "Process <process@localhost>|Process <process@localhost>")
            self.assertIn("Refs #123", git(repo, "log", "-1", "--format=%B", made["merge"]))
            self.assertEqual(git(repo, "show", f"{made['merge']}:{PROTOTYPE}"), "<html>prototype</html>")
            self.assertEqual(world.measure(), made)
            self.assertEqual(git(world.repo, "rev-parse", "task"), world.head)

    def test_a_head_that_already_holds_main_or_is_ahead_of_it_needs_no_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            self.assertIsNone(world.measure(head=world.base, base=world.start))
            self.assertIsNone(world.measure(head=world.base, base=world.base))

    def test_a_conflicting_main_is_not_forced_and_names_the_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp, conflict=True)
            made = world.measure()
            self.assertEqual((made["files"], made["merge"]), (["app.txt"], None))
            repo = base_refresh.store(world.cfg)/("refresh-"+made["key"]+".git")
            self.assertEqual(git(repo, "rev-parse", base_refresh.MAIN_REF), world.base)


class DispatchTests(unittest.TestCase):
    def test_a_clean_refresh_is_recorded_and_the_developer_starts_on_the_merge_with_main_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            state = world.state()
            changes = world.refresh(state)
            self.assertTrue(changes.pop("_refreshed"))
            task = state["tasks"]["123"]
            task.update(changes)
            self.assertEqual((task["baseRefreshed"]["main"], task["baseRefreshed"]["at"]), (world.base, 1000))
            self.assertIsNone(task["baseConflict"])
            self.assertIsNone(task["baseMissing"])
            source = base_refresh.apply(world.cfg, task, world.source)
            self.assertEqual(source["revision"], task["baseRefreshed"]["merge"])
            target = checkout(world.cfg["checkoutRoot"], source["repository"], "p", "a"*64, source["revision"],
                              writable=True, verified_history=source["verifiedHistory"], main=source.get("main"))
            self.assertEqual((target/PROTOTYPE).read_text(), "<html>prototype</html>\n")
            self.assertIn(f"The process merged main {world.base[:7]} into this branch before your turn",
                          base_refresh.brief(task, world.head))
            # the same measurement is not made again until main or the head moves
            self.assertIsNone(world.refresh(state))
            # a turn that starts on another head is given no refresh
            self.assertIs(base_refresh.apply(world.cfg, task, dict(world.source, revision=world.base)).get("main"), None)

    def test_a_conflicting_refresh_carries_main_to_the_worker_for_an_offline_merge_and_the_scope_gate_ignores_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp, conflict=True)
            state = world.state()
            changes = world.refresh(state)
            changes.pop("_refreshed")
            task = state["tasks"]["123"]
            task.update(changes)
            self.assertEqual((task["baseConflict"]["files"], task["baseConflict"]["involved"]), (["app.txt"], True))
            self.assertIsNone(task["baseRefreshed"])
            self.assertIn(f"git merge {base_refresh.MAIN_REF}", base_refresh.brief(task, world.head))
            source = base_refresh.apply(world.cfg, task, world.source)
            self.assertEqual((source["revision"], source["main"]), (world.head, world.base))
            target = checkout(world.cfg["checkoutRoot"], source["repository"], "p", "b"*64, source["revision"],
                              writable=True, verified_history=True, main=source["main"])
            self.assertEqual(git(target, "rev-parse", base_refresh.MAIN_REF), world.base)
            merge = subprocess.run(["git", "-C", str(target), "merge", "--no-commit", base_refresh.MAIN_REF],
                                   capture_output=True, text=True,
                                   env=dict(GIT_AUTHOR_NAME="d", GIT_AUTHOR_EMAIL="d@d", GIT_COMMITTER_NAME="d",
                                            GIT_COMMITTER_EMAIL="d@d", PATH="/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"))
            self.assertNotEqual(merge.returncode, 0)
            (target/"app.txt").write_text("one\nresolved\nthree\n")
            git(target, "add", "-A")
            git(target, "-c", "user.name=d", "-c", "user.email=d@d", "commit", "-qm", "Merge main")
            delivered = git(target, "rev-parse", "HEAD")
            area = Path(tmp)/"area"
            (area/"outbox").mkdir(parents=True)
            pack = subprocess.run(["git", "-C", str(target), "pack-objects", "--stdout", "--revs"],
                                  input=f"{delivered}\n^{world.head}\n".encode(), capture_output=True, check=True).stdout
            (area/"outbox"/(delivered+".pack")).write_bytes(pack)
            # main's own file arrived by the merge: it is not the developer's change; the resolved file is allowed
            import_head(area, source, delivered, scope=["app.txt"])
            self.assertEqual(git(area/("verified-"+delivered+".git"), "show", f"{delivered}:{PROTOTYPE}"),
                             "<html>prototype</html>")
            # the same delivery measured without knowing of main's commit counts main's files against the developer
            second = Path(tmp)/"second"
            (second/"outbox").mkdir(parents=True)
            (second/"outbox"/(delivered+".pack")).write_bytes(pack)
            with self.assertRaisesRegex(Refused, "exceed the approved plan scope"):
                import_head(second, {k: v for k, v in source.items() if k != "main"}, delivered, scope=["app.txt"])

    def test_the_process_fault_credit_goes_only_to_a_conflict_the_plan_scope_is_not_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp, conflict=True)
            state = world.state(ownerTurns=dict(development=1))
            state["tasks"]["123"]["launchAdmission"]["writeFiles"] = ["other.txt"]
            changes = world.refresh(state)
            self.assertEqual((changes["baseConflict"]["involved"], changes["ownerTurns"]), (False, dict(development=2)))
            self.assertTrue(base_refresh.scope_involved(["a/b.txt"], ["a"]))
            self.assertFalse(base_refresh.scope_involved(["a/b.txt"], ["ab"]))


class MissingPathTests(unittest.TestCase):
    def test_inputs_the_plan_does_not_write_that_are_absent_at_the_refreshed_head_are_recorded_and_said_never_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            text = "Step P1: read `design/prototypes/website/SiteFeatures.dc.html` and write `app.txt`."
            state = world.state()
            self.assertEqual(base_refresh.inputs(world.cfg, state["tasks"]["123"], text, ["app.txt"]),
                             [PROTOTYPE, "design/prototypes/website/SiteFeatures.dc.html"])
            changes = world.refresh(state, text_of=lambda task: text,
                                    absent_of=lambda tip, paths: base_refresh.missing(tip["repository"], tip["revision"], paths))
            self.assertNotIn("baseHold", changes)
            self.assertEqual(changes["baseMissing"]["paths"], ["design/prototypes/website/SiteFeatures.dc.html"])
            task = dict(state["tasks"]["123"], baseMissing=changes["baseMissing"])
            said = base_refresh.missing_note(task, changes["baseMissing"]["start"])
            self.assertIn(f"not in the repository at {world.base[:7]}: design/prototypes/website/SiteFeatures.dc.html", said)
            self.assertIn("report that as a blocker naming the Task that should create them", said)
            self.assertEqual(base_refresh.missing_note(task, "f"*40), "")

    def test_the_hold_lifts_when_every_named_path_exists_and_a_missing_path_is_not_found_by_a_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            tip = dict(repository=str(world.repo/".git"), revision=world.base)
            self.assertEqual(base_refresh.missing(tip["repository"], tip["revision"], [PROTOTYPE, "design/prototypes/"]), [])
            self.assertEqual(base_refresh.missing(tip["repository"], world.head, [PROTOTYPE]), [PROTOTYPE])
            changes = world.refresh(world.state(), absent_of=lambda tip, paths: base_refresh.missing(
                tip["repository"], tip["revision"], paths))
            self.assertIsNone(changes["baseMissing"])

    def test_a_turn_on_a_delivered_head_starts_on_the_merge_and_reviews_stay_bound_to_the_old_head(self):
        from kit.runtime.base_merge import turn_start
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            state = world.state(artifact="dev")
            changes = world.refresh(state)
            changes.pop("_refreshed")
            task = state["tasks"]["123"]
            task.update(changes)
            merge = task["baseRefreshed"]["merge"]
            repo = base_refresh.store(world.cfg)/("refresh-"+task["baseRefreshed"]["key"]+".git")
            self.assertEqual(git(repo, "log", "-1", "--format=%P", merge).split(), [world.head, world.base])
            self.assertEqual(turn_start(task, dict(stage="development"), world.head), merge)
            self.assertEqual(turn_start(task, dict(stage="qa"), world.head), world.head)
            self.assertEqual(turn_start(dict(task, stage="qa"), dict(stage="development"), world.head), world.head)


class RetroactiveTests(unittest.TestCase):
    def held(self, world, said):
        state = world.state(stage="owner-decision", ownerDecision=dict(
            defect=True, governor="stop", resume="development", receipt="r"*64, stage="development", stopped="referred"),
            governorRulings=[dict(stage="stop", choice="hold-for-process-repair", reason=said)])
        state["actions"] = {"dev1": dict(id="dev1", issue=123, stage="development", disposition="referred-to-owner")}
        state["stages"] = {"123/development": ["dev1"]}
        return state

    def test_a_task_held_for_a_stale_base_is_refreshed_resumed_and_its_lost_turns_are_credited(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            state = self.held(world, "The turn was dispatched on a base that predates the prototypes; it cannot rebase.")
            self.assertTrue(base_refresh.due(state["tasks"]["123"]))
            changes = world.refresh(state)
            self.assertTrue(base_refresh.record(state, 123, changes, 2000))
            task = state["tasks"]["123"]
            self.assertEqual((task["stage"], task["processFaultTurns"], task["baseRefreshed"]["main"], task["slotWait"]),
                             ("development", ["dev1"], world.base, 2000))
            self.assertNotIn("ownerDecision", task)

    def test_a_task_held_for_another_reason_or_in_development_without_a_stale_base_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            other = self.held(world, "The criteria are ambiguous.")
            other["tasks"]["123"]["ownerDecision"]["stopped"] = "the worker referred it"
            self.assertFalse(base_refresh.due(other["tasks"]["123"]))
            ahead = copy.deepcopy(self.held(world, "stale base"))
            self.assertIsNone(world.measure(head=world.base))
            self.assertTrue(base_refresh.held_for_base(ahead["tasks"]["123"]))
            self.assertTrue(base_refresh.due(world.state()["tasks"]["123"]))
            self.assertFalse(base_refresh.due(world.state(active="x")["tasks"]["123"]))


class ScopeGateTests(unittest.TestCase):
    def test_files_that_arrive_by_a_merge_of_main_are_not_the_developers_out_of_scope_changes(self):
        gate = runpy.run_path(str(Path(runtime_loaded.__file__).resolve().parents[2]/"kit/scripts/plan_review.py"))
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            git(world.repo, "update-ref", "refs/remotes/origin/main", world.base)
            git(world.repo, "checkout", "-q", "task")
            git(world.repo, "-c", "user.name=p", "-c", "user.email=p@p", "merge", "-q", "--no-edit", "main")
            record = dict(approved=dict(version=1), versions=[dict(text=SCOPE)])
            diff = gate["task_diff"](str(world.repo), ".process/plans/issue-123-x.json")
            self.assertEqual(sorted(diff.paths), ["app.txt"])
            self.assertEqual(gate["scope_outside"](record, diff)[1], [])
            # a file the developer adds beyond the plan is still outside it, merge or not
            (world.repo/"extra.txt").write_text("x\n")
            git(world.repo, "add", "-A")
            git(world.repo, "-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "extra")
            again = gate["task_diff"](str(world.repo), ".process/plans/issue-123-x.json")
            self.assertEqual(gate["scope_outside"](record, again)[1], ["extra.txt"])


class PassTests(unittest.TestCase):
    def test_the_publication_pass_records_the_refresh_once_and_returns_a_held_task_to_development(self):
        import io
        from contextlib import redirect_stderr
        from unittest.mock import patch
        from kit.runtime.task_publication import TaskPublication
        from test_effects import MemoryStore
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            held = RetroactiveTests().held(world, "dispatched on a stale base that predates the prototypes")
            store = MemoryStore()
            store.state.update(owner=dict(machine="m"), project="o/r", epoch=1, **{k: held[k] for k in ("tasks", "actions", "stages")})
            service = TaskPublication(dict(machine="m", witness=tmp+"/head", worktree=tmp), store, lambda: True)
            self.addCleanup(service.close)
            calls = []
            original = base_refresh.refresh_task
            def measured(cfg, state, issue, main, now, **kwargs):
                calls.append(main)
                return original(world.cfg, state, issue, main, now, make=world.measure_args, plain=lambda *args: world.source,
                                lane_of=lambda cfg, task: "Standard")
            with patch("kit.runtime.base_merge.default_head", return_value=world.base), \
                    patch("kit.runtime.base_refresh.refresh_task", measured), redirect_stderr(io.StringIO()) as said:
                got = service._refresh_base(dict(branch="main"), store.state, "123", store.state["tasks"]["123"], Path(tmp)/"w")
                self.assertTrue(got)
            task = store.state["tasks"]["123"]
            self.assertEqual((task["stage"], task["baseRefreshed"]["main"], task["processFaultTurns"]), ("development", world.base, ["dev1"]))
            self.assertIn("Task #123 base brought up to main", said.getvalue())
            self.assertEqual(calls, [world.base])
