"""A gate correction may reach its finding's files; anything else is ruled on by conformance, and a refusal never loops."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import artifacts, broker_cli, gate_findings, issue_team, worker_receipts
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from test_base_merge import Project
from test_effects import MemoryStore

ACTION = "4d" * 32


class ScopeTests(unittest.TestCase):
    def verify(self, tmp, action, changed):
        seen = {}
        def import_head(area, source, head, *, scope, attribution=None, protected=(), beyond=None, rounds=()):
            seen.update(scope=list(scope), beyond=beyond)
            outside = [name for name in changed if name not in scope]
            if outside and beyond is None:
                raise Refused("developer changes exceed the approved plan scope: " + ", ".join(outside))
            if outside:
                beyond.extend(outside)
        cfg = dict(witness=tmp + "/head")
        state = dict(tasks={"160": dict(criteria=["AC1"])})
        with patch.object(worker_receipts, "read_plan", return_value=b"plan"), patch.object(worker_receipts, "extract_scope", return_value=["android/build.gradle"]), \
                patch.object(worker_receipts, "source_for", return_value=dict(repository="r", revision="b" * 40)), \
                patch.object(worker_receipts, "import_head", import_head), patch("kit.runtime.instruction_sources.protected_files", return_value=()):
            worker_receipts.verify_worker_head(cfg, Path(tmp) / "area", state, action, "f" * 40)
        return seen

    def test_a_gate_correction_reaches_its_findings_files_and_the_rest_is_flagged_for_a_ruling(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp + "/head").with_suffix(".pr-evidence")
            digest = save_bytes(storage, canonical(dict(gate="threads", threads=[dict(path="ios/Podfile", line=3), dict(path=None)],
                                                        checks=[dict(failing=["FAIL src/a.test.ts (2 s)", "boom"])])))
            self.assertEqual(gate_findings.finding_files(storage, digest), ["ios/Podfile", "src/a.test.ts"])
            self.assertEqual(gate_findings.finding_files(storage, "0" * 64), [])
            action = dict(id=ACTION, issue=160, stage="development", plan="p", gateEvidence=digest)
            seen = self.verify(tmp, action, ["android/build.gradle", "ios/Podfile", "android/app/proguard-rules.pro"])
            self.assertEqual(seen["scope"], ["android/build.gradle", "ios/Podfile", "src/a.test.ts"])
            self.assertEqual(action["outOfPlan"], ["android/app/proguard-rules.pro"])
            self.verify(tmp, action, ["ios/Podfile"])
            self.assertNotIn("outOfPlan", action)
            # a turn the process did not dispatch for a gate keeps the plan's own scope, and is refused beyond it
            plain = dict(id=ACTION, issue=160, stage="development", plan="p")
            with self.assertRaisesRegex(Refused, "exceed the approved plan scope: ios/Podfile"):
                self.verify(tmp, plain, ["ios/Podfile"])

    def test_the_import_names_the_files_beyond_scope_or_hands_them_to_its_caller(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            area = Path(tmp) / "area"
            area.mkdir()
            import subprocess
            subprocess.run(["git", "clone", "-q", "--bare", str(project.repo), str(area / ("verified-" + project.head + ".git"))], check=True)
            source = dict(repository=str(project.repo / ".git"), revision=project.start)
            with self.assertRaisesRegex(Refused, "exceed the approved plan scope: app.txt"):
                artifacts.import_head(area, source, project.head, scope=["other.txt"])
            beyond = []
            artifacts.import_head(area, source, project.head, scope=["other.txt"], beyond=beyond)
            self.assertEqual(beyond, ["app.txt"])

    def test_the_conformance_reviewer_is_asked_to_rule_on_each_file_outside_the_plan(self):
        note = broker_cli.out_of_plan_note(["android/app/proguard-rules.pro", "ios/x.pbxproj"])
        self.assertIn("android/app/proguard-rules.pro, ios/x.pbxproj", note)
        self.assertIn("decide from the finding", note)
        self.assertIn("Do not reject the head only because these files are outside the plan's scope", note)


class RefusalTests(unittest.TestCase):
    def test_a_refused_receipt_is_said_once_told_to_its_worker_once_and_becomes_the_leads_step(self):
        store = MemoryStore()
        store.state["actions"][ACTION] = dict(id=ACTION, issue=160, stage="development", status="acknowledged", epoch=1, terminal="t4q0")
        seen, send = {}, Mock()
        text = "Refused developer changes exceed the approved plan scope: android/app/proguard-rules.pro"
        note = lambda reason=text: worker_receipts.note_receipt_refusal(dict(worktree="/wt"), store, seen, ACTION, reason, send=send,
                                                                       observe=lambda *a: dict(state="live", address="t4q0"))
        with patch("kit.runtime.herdr.worker_launch_parent", return_value="lead"):
            said = [note() for _ in range(5)]
        self.assertEqual(said, [[f"Worker receipt pending {ACTION} {text}"], [],
                                [f"Worker receipt {ACTION} refused 3 times ({text}): it is now its lead's step"], [], []])
        send.assert_called_once()
        self.assertIn("The process refused your handoff: developer changes exceed the approved plan scope", send.call_args.args[1])
        action = store.state["actions"][ACTION]
        # stamped when it is recorded: its lead's idle time counts from there (seat_yield.last_change)
        self.assertEqual(type(action["receiptRefusal"].pop("at")), int)
        self.assertEqual(action["receiptRefusal"], dict(reason=text[len("Refused "):], count=3))
        # the lead is told while the worker's action is still open; a scope refusal is the architect's decision
        store.state.update(tasks={"160": dict(stage="development", active=ACTION)}, issueTeams={"160": "lead"})
        lead = dict(id="lead", issue=160, terminal="t4p4")
        owed = issue_team.owed_step(SimpleNamespace(cfg={}), store.state, lead)
        self.assertTrue(owed.startswith("amend-plan-scope: the process refused the handoff of the development worker 4d4d4d4d4d4d"), owed)
        self.assertIn("not the owner's", owed)
        action["receiptRefusal"]["reason"] = "invalid developer head"
        self.assertTrue(issue_team.owed_step(SimpleNamespace(cfg={}), store.state, lead).startswith("resolve-refused-handoff: "))
        # another reason is said again, and a failure that is not a refusal is never handed over
        self.assertEqual(note("OSError"), [f"Worker receipt pending {ACTION} OSError"])
        self.assertEqual([note("OSError") for _ in range(4)], [[], [], [], []])
        # a collector with no journal says the refusal once and records nothing
        alone = {}
        self.assertEqual([worker_receipts.note_receipt_refusal({}, None, alone, ACTION, text) for _ in range(4)],
                         [[f"Worker receipt pending {ACTION} {text}"], [], [], []])


    def test_a_refusal_that_stands_is_told_to_its_worker_again_while_its_terminal_lives(self):
        store = MemoryStore()
        store.state["actions"][ACTION] = dict(id=ACTION, issue=160, stage="development", status="acknowledged", epoch=1, terminal="t4q0")
        seen, send, clock = {}, Mock(), [1000.0]
        text = "Refused the head aaaaaaaaaaaa is unchanged and no answers.json is in your outbox"
        note = lambda: worker_receipts.note_receipt_refusal(dict(worktree="/wt"), store, seen, ACTION, text, send=send,
                                                            observe=lambda *a: dict(state="live", address="t4q0"))
        with patch("kit.runtime.herdr.worker_launch_parent", return_value="lead"), patch.object(worker_receipts.time, "time", lambda: clock[0]):
            for _ in range(5):
                note()
            self.assertEqual(send.call_count, 1)
            clock[0] += worker_receipts.RETELL + 1
            note()
            self.assertEqual(send.call_count, 2)
            self.assertIn("no answers.json is in your outbox", send.call_args.args[1])
            note()
            self.assertEqual(send.call_count, 2)


if __name__ == "__main__":
    unittest.main()
