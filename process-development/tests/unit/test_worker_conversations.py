import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import hosted_worker
from kit.runtime.broker_cli import earlier_turns


SESSION = "da2510fb-576a-4036-b571-d046d2470df9"
IDENT = "c" * 64


class Area:
    """One action's host folder, the stores beside it and a private controller home."""
    def __init__(self, tmp, name="action"):
        self.root = Path(tmp).resolve()
        self.area = self.root / name
        self.grant = self.area / "grant"
        self.grant.mkdir(parents=True)
        self.stores = self.root / "head.conversations"
        self.home = self.root / (name + "-home")
        (self.home / "session").mkdir(parents=True)
        self.cwd = self.home / "session"
        self.env = {"HOME": str(self.root / "operator")}

    def describe(self, *, stage="development", role="developer", harness="claude", model="m", head="a" * 40, turns=()):
        return hosted_worker.describe_conversation(
            self.area, self.stores, project="Owner/Repo", issue=7, stage=stage, role=role, harness=harness,
            model=model, head=head, turns=list(turns))

    def plan(self, harness="claude", model="m"):
        return hosted_worker.conversation_plan(self.grant, harness, model)

    def claude_session(self, text, session=SESSION):
        folder = hosted_worker.project_folder(self.home / ".claude", self.cwd)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (session + ".jsonl")).write_text(text)
        return folder


class StoreTests(unittest.TestCase):
    def test_a_turn_keeps_its_conversation_and_the_roles_next_turn_gets_it_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Area(tmp, "one")
            first.describe()
            plan = first.plan()
            self.assertEqual(hosted_worker.resumable(plan, first.env), (None, "first turn"))
            folder = first.claude_session('{"turn":1}\n')
            (folder / SESSION / "tool-results").mkdir(parents=True)
            (folder / SESSION / "tool-results/r.txt").write_text("kept")
            kept = hosted_worker.save_conversation(plan, first.home, first.cwd, first.env)
            self.assertEqual((kept["session"], kept["turns"], kept["head"]), (SESSION, 1, "a" * 40))

            second = Area(tmp, "two")
            second.describe(head="b" * 40)
            plan = second.plan()
            meta, reason = hosted_worker.resumable(plan, second.env)
            self.assertEqual((meta["session"], reason), (SESSION, None))
            hosted_worker.restore_conversation(plan, meta, second.home / ".claude", second.cwd)
            folder = hosted_worker.project_folder(second.home / ".claude", second.cwd)
            self.assertEqual((folder / (SESSION + ".jsonl")).read_text(), '{"turn":1}\n')
            self.assertEqual((folder / SESSION / "tool-results/r.txt").read_text(), "kept")
            # The resumed controller appends to its session; the store then holds both turns.
            with open(folder / (SESSION + ".jsonl"), "a") as handle:
                handle.write('{"turn":2}\n')
            kept = hosted_worker.save_conversation(plan, second.home, second.cwd, second.env)
            self.assertEqual((kept["turns"], kept["head"]), (2, "b" * 40))
            self.assertEqual((Path(plan["store"]) / "transcript.jsonl").read_text(), '{"turn":1}\n{"turn":2}\n')
            # Nothing of the conversation is placed in the folders the worker container mounts.
            self.assertEqual(sorted(path.name for path in second.grant.iterdir()), [])

    def test_each_stage_and_role_has_its_own_store_so_a_reviewer_never_receives_the_developers(self):
        with tempfile.TemporaryDirectory() as tmp:
            developer = Area(tmp, "dev")
            developer.describe()
            developer.claude_session("developer secret\n")
            hosted_worker.save_conversation(developer.plan(), developer.home, developer.cwd, developer.env)
            plans = {}
            for stage, role in (("conformance", "reviewer"), ("qa", "reviewer"), ("development", "reviewer"),
                                ("development", "developer")):
                area = Area(tmp, stage + role)
                area.describe(stage=stage, role=role)
                plans[stage, role] = area.plan()
                found = hosted_worker.resumable(plans[stage, role], area.env)
                if (stage, role) == ("development", "developer"):
                    self.assertEqual(found[0]["session"], SESSION)
                else:
                    self.assertEqual(found, (None, "first turn"))
            self.assertEqual(len({plan["key"] for plan in plans.values()}), 4)
            self.assertEqual(len({plan["store"] for plan in plans.values()}), 4)
            other = hosted_worker.conversation_key("owner/repo", 8, "development", "developer", "claude", "m")
            self.assertNotEqual(other, plans["development", "developer"]["key"])
            self.assertEqual(hosted_worker.conversation_key("OWNER/repo", 7, "development", "developer", "claude", "m"),
                             plans["development", "developer"]["key"])

    def test_every_doubt_about_a_stored_conversation_starts_the_turn_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Area(tmp)
            area.describe()
            plan = area.plan()
            store = Path(plan["store"])
            area.claude_session("x\n")
            good = hosted_worker.save_conversation(plan, area.home, area.cwd, area.env)
            cases = (
                ("an unreadable record", lambda: (store / "meta.json").write_text("{"), "the stored record is unreadable"),
                ("another model", lambda: (store / "meta.json").write_text(json.dumps(dict(good, model="other"))),
                 "the stored conversation belongs to another harness or model"),
                ("another key", lambda: (store / "meta.json").write_text(json.dumps(dict(good, key="0" * 64))),
                 "the stored conversation belongs to another harness or model"),
                ("an unnamed session", lambda: (store / "meta.json").write_text(json.dumps(dict(good, session="../x"))),
                 "the stored session is not named"),
                ("a missing field", lambda: (store / "meta.json").write_text(json.dumps({"schema": 1})),
                 "the stored transcript is unreadable"),
                ("an empty transcript", lambda: (store / "transcript.jsonl").write_text(""), "the stored transcript is empty"),
                ("a missing transcript", lambda: (store / "transcript.jsonl").unlink(), "the stored transcript is unreadable"),
            )
            for label, damage, reason in cases:
                with self.subTest(label):
                    (store / "meta.json").write_text(json.dumps(good))
                    (store / "transcript.jsonl").write_text("x\n")
                    damage()
                    self.assertEqual(hosted_worker.resumable(plan, area.env), (None, reason))
            (store / "meta.json").write_text(json.dumps(good))
            (store / "transcript.jsonl").write_text("x\n")
            with patch.object(hosted_worker, "CONVERSATION_LIMIT", 1):
                self.assertEqual(hosted_worker.resumable(plan, area.env), (None, "the stored conversation is over the size bound"))


class DescriptorTests(unittest.TestCase):
    def test_only_a_matching_well_formed_record_names_a_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Area(tmp)
            self.assertIsNone(area.plan())
            key = area.describe(turns=[dict(ordinal=n, head="h", disposition="approved") for n in range(14)])
            plan = area.plan()
            self.assertEqual((plan["key"], len(plan["turns"]), plan["stage"]), (key, 10, "development"))
            self.assertTrue(plan["store"].startswith(str(area.stores)))
            self.assertEqual((area.area / "conversation.json").stat().st_mode & 0o777, 0o600)
            self.assertIsNone(area.plan(harness="codex"))
            self.assertIsNone(area.plan(model="other"))
            for damaged in ("{", json.dumps(dict(plan, store="relative")), json.dumps(dict(plan, key="k")),
                            json.dumps({k: v for k, v in plan.items() if k != "head"})):
                (area.area / "conversation.json").write_text(damaged)
                self.assertIsNone(area.plan())

    def test_a_project_switch_or_an_unsupported_harness_leaves_the_turn_undescribed(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Area(tmp)
            self.assertIsNone(area.describe(harness="copilot"))
            area.stores.mkdir()
            (area.stores / "disabled").touch()
            self.assertIsNone(area.describe())
            self.assertFalse((area.area / "conversation.json").exists())
            # Turning it off also withdraws a record an earlier launch of the same action left.
            (area.stores / "disabled").unlink()
            area.describe()
            (area.stores / "disabled").touch()
            self.assertIsNone(area.describe())
            self.assertIsNone(area.plan())

    def test_the_recap_lists_the_settled_turns_of_the_same_stage_in_order(self):
        actions = {"a": dict(id="a", ordinal=2, inputHead="h2", disposition="approved", status="settled"),
                   "b": dict(id="b", ordinal=1, inputHead="h1", disposition="revision-required", status="settled"),
                   "c": dict(id="c", ordinal=3, inputHead="h3", status="acknowledged"),
                   "d": dict(id="d", ordinal=1, inputHead="q", disposition="approved", status="settled")}
        state = dict(actions=actions, stages={"7/development": ["a", "b", "c", "gone"], "7/qa": ["d"]})
        self.assertEqual(earlier_turns(state, dict(id="c", issue=7, stage="development")),
                         [dict(ordinal=1, head="h1", disposition="revision-required"),
                          dict(ordinal=2, head="h2", disposition="approved")])
        self.assertEqual(earlier_turns(dict(actions={}), dict(id="x", issue=9, stage="qa")), [])


class TurnTests(unittest.TestCase):
    def test_a_resumed_turn_is_told_first_that_its_worker_and_commit_are_new(self):
        plan = dict(head="b" * 40, turns=[dict(ordinal=1, head="a" * 40, disposition="revision-required")])
        moved = hosted_worker.turn_prompt(plan, dict(head="a" * 40))
        self.assertTrue(moved.startswith("This conversation continues in a new turn"))
        self.assertIn("checkout is at commit " + "b" * 40, moved)
        self.assertIn("previous turn was given commit " + "a" * 40, moved)
        self.assertIn("Read a file again", moved)
        self.assertTrue(moved.endswith(hosted_worker.ASSIGNMENT))
        self.assertIn("the same commit", hosted_worker.turn_prompt(plan, dict(head="b" * 40)))
        fresh = hosted_worker.turn_prompt(plan, None)
        self.assertTrue(fresh.startswith(hosted_worker.ASSIGNMENT))
        self.assertIn("turn 1 on commit aaaaaaaaaaaa ended revision-required", fresh)
        self.assertEqual(hosted_worker.turn_prompt(dict(plan, turns=[]), None), hosted_worker.ASSIGNMENT)

    def test_claude_names_a_new_session_or_resumes_the_stored_one_and_codex_is_left_to_its_own_words(self):
        cmd = ["claude", "--model", "m", "--", "prompt"]
        self.assertEqual(hosted_worker.conversation_arguments(cmd, "claude", SESSION, False),
                         ["claude", "--model", "m", "--session-id", SESSION, "--", "prompt"])
        self.assertEqual(hosted_worker.conversation_arguments(cmd, "claude", SESSION, True),
                         ["claude", "--model", "m", "--resume", SESSION, "--", "prompt"])
        self.assertEqual(hosted_worker.conversation_arguments(cmd, "codex", SESSION, True), cmd)

    def test_a_resumed_controller_must_acknowledge_or_it_is_ended_for_a_fresh_one(self):
        sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            with subprocess.Popen([sys.executable, "-c", "raise SystemExit(1)"]) as child:
                self.assertFalse(hosted_worker.await_resumed_ack(child, area, limit=20))
            with subprocess.Popen(sleeper) as child:
                self.assertFalse(hosted_worker.await_resumed_ack(child, area, limit=0))
                self.assertIsNotNone(child.returncode)
            (area / "received-ack").touch()
            with subprocess.Popen(sleeper) as child:
                self.assertTrue(hosted_worker.await_resumed_ack(child, area, limit=20))
                self.assertIsNone(child.poll())
                child.kill()


class ConverseTests(unittest.TestCase):
    def converse(self, area, harness, statuses, *, model="m"):
        """Run one turn with the controller replaced: each launch records its command and leaves a session."""
        calls = []

        def run(cmd, harness_, director, grant, tmp, cwd, env, *, resume=None):
            calls.append(dict(cmd=cmd, resume=resume, cwd=Path(cwd)))
            status = statuses[len(calls) - 1]
            if harness_ == "claude" and status != hosted_worker.RESUME_FAILED:
                session = cmd[cmd.index("--resume") + 1] if "--resume" in cmd else cmd[cmd.index("--session-id") + 1]
                folder = hosted_worker.project_folder(Path(tmp) / ".claude", cwd)
                folder.mkdir(parents=True, exist_ok=True)
                with open(folder / (session + ".jsonl"), "a") as handle:
                    handle.write("turn\n")
            if harness_ == "codex" and status != hosted_worker.RESUME_FAILED:
                sessions = hosted_worker.codex_sessions(env)
                sessions.mkdir(parents=True, exist_ok=True)
                rollout = sessions / ("rollout-" + SESSION + ".jsonl")
                with open(rollout, "a") as handle:
                    handle.write("turn\n")
                (Path(tmp) / "state").mkdir(exist_ok=True)
                with sqlite3.connect(Path(tmp) / "state/state_5.sqlite") as db:
                    db.execute("create table if not exists threads(id text, rollout_path text, cwd text, updated_at integer)")
                    db.execute("insert into threads values(?,?,?,1)", (SESSION, str(rollout), str(Path(cwd).resolve())))
            return status

        log = []

        class Log:
            write = staticmethod(log.append)
            flush = staticmethod(lambda: None)

        with patch.object(hosted_worker, "run_interactive", run):
            status = hosted_worker.converse(area.plan(harness, model), harness, model, "/usr/bin/docker", IDENT,
                                            "http://127.0.0.1:1/mcp", area.grant, area.home, area.cwd, area.env, log=Log)
        return status, calls, "".join(log), json.loads((area.area / "conversation-result.json").read_text())

    def test_the_second_turn_of_a_role_resumes_the_first_and_a_reviewer_starts_its_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Area(tmp, "one")
            first.describe()
            status, calls, log, result = self.converse(first, "claude", [0])
            self.assertEqual((status, len(calls), calls[0]["resume"], result["resumed"], log), (0, 1, None, False, ""))
            self.assertIn("--session-id", calls[0]["cmd"])
            self.assertEqual(calls[0]["cmd"][-1].split("\n")[0], hosted_worker.ASSIGNMENT)

            second = Area(tmp, "two")
            second.describe(head="b" * 40)
            status, calls, log, again = self.converse(second, "claude", [0])
            self.assertEqual((status, len(calls), calls[0]["resume"], again["resumed"], again["turns"]),
                             (0, 1, result["session"], True, 2))
            self.assertIn("resuming " + result["session"], log)
            self.assertTrue(calls[0]["cmd"][-1].startswith("This conversation continues in a new turn"))

            reviewer = Area(tmp, "review")
            reviewer.describe(stage="conformance", role="reviewer")
            status, calls, log, review = self.converse(reviewer, "claude", [0])
            self.assertEqual((calls[0]["resume"], review["resumed"], log), (None, False, ""))
            self.assertNotEqual(review["session"], result["session"])

    def test_a_resume_that_does_not_take_the_assignment_is_followed_by_a_fresh_controller(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Area(tmp, "one")
            first.describe(turns=[])
            self.converse(first, "claude", [0])
            second = Area(tmp, "two")
            second.describe(turns=[dict(ordinal=1, head="a" * 40, disposition="approved")])
            status, calls, log, result = self.converse(second, "claude", [hosted_worker.RESUME_FAILED, 4])
            self.assertEqual((status, len(calls), result["resumed"]), (4, 2, False))
            self.assertIsNotNone(calls[0]["resume"])
            self.assertIsNone(calls[1]["resume"])
            self.assertIn("--session-id", calls[1]["cmd"])
            self.assertIn("turn 1 on commit aaaaaaaaaaaa ended approved", calls[1]["cmd"][-1])
            self.assertIn("starting fresh for developer on issue 7: the resumed controller did not take the assignment", log)
            # A store that cannot be read at all is the same ordinary fresh start.
            third = Area(tmp, "three")
            third.describe()
            Path(third.plan()["store"], "meta.json").write_text("{")
            status, calls, log, result = self.converse(third, "claude", [0])
            self.assertEqual((status, len(calls), calls[0]["resume"], result["reason"]),
                             (0, 1, None, "the stored record is unreadable"))

    def test_codex_runs_in_one_private_folder_per_conversation_and_resumes_its_own_session_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Area(tmp, "one")
            first.describe(stage="qa", role="qa", harness="codex")
            status, calls, _, result = self.converse(first, "codex", [0])
            store = Path(first.plan("codex")["store"])
            self.assertEqual((status, calls[0]["resume"], calls[0]["cwd"], result["session"]),
                             (0, None, store / "session", SESSION))
            second = Area(tmp, "two")
            second.describe(stage="qa", role="qa", harness="codex")
            status, calls, _, result = self.converse(second, "codex", [0])
            self.assertEqual((calls[0]["resume"], calls[0]["cwd"], result["resumed"]), (SESSION, store / "session", True))
            # A transcript outside the operator's Codex session store is never resumed.
            meta = json.loads((store / "meta.json").read_text())
            outside = Path(tmp) / "elsewhere.jsonl"
            outside.write_text("x\n")
            (store / "meta.json").write_text(json.dumps(dict(meta, rollout=str(outside))))
            third = Area(tmp, "three")
            third.describe(stage="qa", role="qa", harness="codex")
            status, calls, log, result = self.converse(third, "codex", [0])
            self.assertEqual((calls[0]["resume"], result["reason"]),
                             (None, "the stored transcript is outside the session store"))
            self.assertIn("starting fresh for qa on issue 7", log)


if __name__ == "__main__":
    unittest.main()
