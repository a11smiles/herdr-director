"""Implementation choices: owner answers, typed proposals with a registered check, and the worker-facing replies."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime import implementation_choice as choice
from kit.runtime.authority import canonical
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.implementation_choice import choice_packet, handle_choices, owner_readback
from kit.runtime.plans import save_bytes
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore

ACTION = "a" * 64
CRITERION = "Use the public gate."


class ChoiceFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = MemoryStore()
        self.state = self.store.state
        self.state["owner"] = dict(machine="m", terminal="t1")
        begin_task(self.state, 11, [CRITERION])
        self.state["tasks"]["11"].update(stage="development", active=ACTION)
        self.action = dict(id=ACTION, issue=11, stage="development", status="acknowledged", epoch=1, inputHead="b" * 40)
        self.state["actions"][ACTION] = self.action
        self.cfg = dict(project="r", machine="m", checkoutRoot=str(self.root / "workers"), witness=str(self.root / "head"),
                        governorEvidence=str(self.root / "gov"), targets={"development": dict(role="developer")},
                        taskSources={"11": dict(revision="b" * 40, repository=str(self.root))})

    def ask(self, answer, options=("reuse", "repeat"), **question):
        root = Path(self.cfg["witness"]).with_suffix(".alerts")
        evidence = "evidence text"
        action = "implementation/" + ACTION
        key = hashlib.sha256(canonical(["r", 11, action, hashlib.sha256(evidence.encode()).hexdigest()])).hexdigest()
        details = save_bytes(root, canonical(dict(action=action, evidence=evidence, criteria=[CRITERION], options=list(options))))
        self.state["questions"] = {key: dict(dict(issue=11, state="answered", details=details,
                                                 answer=save_bytes(root, answer.encode())), **question)}
        return dict(question=key, issue=11, action=action, receipt=ACTION)


class OwnerAnswerTests(ChoiceFixture):
    def test_an_owner_answer_becomes_a_choice_or_direction_only_for_the_original_question(self):
        reply = self.ask("reuse")
        resolved = owner_readback(self.cfg, self.state, reply)
        self.assertEqual((resolved["route"], resolved["choice"], resolved["nextActor"], resolved["authority"]),
                         ("implement", "reuse", "developer", "product-owner"))
        direction = owner_readback(self.cfg, self.state, self.ask("Please do something else entirely."))
        self.assertEqual((direction["route"], direction["direction"]), ("owner-direction", "Please do something else entirely."))
        self.assertEqual(owner_readback(self.cfg, self.state, self.ask("measure-nested", options=("measure-nested", "x")))["route"],
                         "owner-direction")
        self.assertIsNone(owner_readback(self.cfg, self.state, dict(self.ask("reuse"), issue=12)))
        reply = self.ask("reuse", state="pending")
        self.assertIsNone(owner_readback(self.cfg, self.state, reply))
        reply = self.ask("reuse")
        self.state["tasks"]["11"]["active"] = "b" * 64
        self.assertIsNone(owner_readback(self.cfg, self.state, reply))
        self.state["tasks"]["11"]["active"] = ACTION
        with self.assertRaisesRegex(Refused, "differs from the original implementation choice"):
            owner_readback(self.cfg, self.state, dict(reply, action="implementation/other"))
        self.state["questions"]["wrong"] = self.state["questions"].pop(reply["question"])
        with self.assertRaisesRegex(Refused, "differs from the original implementation choice"):
            owner_readback(self.cfg, self.state, dict(reply, question="wrong"))


class ChoicePacketTests(ChoiceFixture):
    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        (self.root / "scripts").mkdir()
        (self.root / "scripts/heavy-lock.py").write_text("print('lock')\n")
        (self.root / "scripts/other.py").write_text("x\n")
        (self.root / "scripts/empty").mkdir()
        (self.root / "scripts/empty/heavy-lock.py").write_text("")
        self.git("add", "-A")
        self.git("-c", "user.name=F", "-c", "user.email=f@localhost", "commit", "-qm", "base")
        self.revision = self.git("rev-parse", "HEAD")
        self.cfg["taskSources"]["11"] = dict(revision=self.revision, repository=str(self.root))

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()

    def plan(self, path):
        text = f"## Criterion 1\n{CRITERION}\nChange the gate.\n## Scope\n- `{path}`\n"
        self.action["plan"] = save_bytes(Path(self.cfg["witness"]).with_suffix(".plans"), text.encode())

    def test_typed_choices_are_measured_against_the_written_criterion_and_the_assigned_revision(self):
        base = dict(criterion=CRITERION, options=["reuse", "repeat"])
        for label, proposal in (("fields", dict(base, extra=1)), ("criterion", dict(base, criterion="other")),
                                ("few", dict(base, options=["only"])), ("duplicate", dict(base, options=["a", "a"])),
                                ("padded", dict(base, options=[" a", "b"])), ("type", dict(base, options="ab"))):
            with self.subTest(label), self.assertRaises(Refused):
                choice_packet(self.cfg, self.state, self.action, proposal)
        packet = choice_packet(self.cfg, self.state, self.action, base)
        self.assertEqual((packet["options"], packet["nextActors"], packet["criteria"]), (["reuse", "repeat"], ["developer"], [CRITERION]))
        self.plan("scripts/heavy-lock.py")
        checked = dict(base, checkPath="scripts/heavy-lock.py", onPass="reuse", onFail="repeat")
        packet = choice_packet(self.cfg, self.state, self.action, checked)
        facts = json.loads(packet["evidence"])
        self.assertEqual(packet["options"], ["measure-nested-signal-exit", "reuse", "repeat"])
        self.assertEqual(packet["conditional"]["subject"], hashlib.sha256(b"print('lock')\n").hexdigest())
        self.assertIn("plan", facts)
        self.assertEqual(facts["registeredCheck"]["source"], packet["conditional"]["subject"])
        for label, change in (("outcomes", dict(onPass="reuse", onFail="other")), ("name", dict(checkPath="scripts/other.py")),
                              ("scope", dict(checkPath="scripts/missing/heavy-lock.py")), ("kind", dict(checkPath=5))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "registered check needs"):
                choice_packet(self.cfg, self.state, self.action, dict(checked, **change))
        self.plan("scripts/empty/heavy-lock.py")
        with self.assertRaisesRegex(Refused, "exceeds its measurement limit"):
            choice_packet(self.cfg, self.state, self.action, dict(checked, checkPath="scripts/empty/heavy-lock.py"))
        self.plan("scripts")
        with self.assertRaisesRegex(Refused, "registered check needs"):
            choice_packet(self.cfg, self.state, self.action, dict(checked, checkPath="scripts"))
        self.plan("scripts/heavy-lock.py")
        big = "x" * 17000
        self.action["plan"] = save_bytes(Path(self.cfg["witness"]).with_suffix(".plans"),
                                         f"## Criterion 1\n{CRITERION}\n{big}\n## Scope\n- `scripts/heavy-lock.py`\n".encode())
        self.assertNotIn("plan", json.loads(choice_packet(self.cfg, self.state, self.action, base)["evidence"]))


class ReplyTests(ChoiceFixture):
    def setUp(self):
        super().setUp()
        self.area = Path(self.cfg["checkoutRoot"]) / (hashlib.sha256(b"r").hexdigest() + "-" + ACTION)
        (self.area / "outbox").mkdir(parents=True)
        (self.area / "grant").mkdir()
        self.name = "choice-" + "c" * 64 + ".json"
        (self.area / "outbox" / self.name).write_text("{}")
        self.reply = self.area / "grant" / self.name

    def run_handler(self, evaluate=None):
        handle_choices(self.cfg, self.store, Mock(), evaluate or Mock())

    def signed(self, proposal=None, **request):
        raw = json.dumps(proposal or dict(criterion=CRITERION, options=["reuse", "repeat"]))
        base = dict(schema=1, operation="choice", project="r", epoch=1, issue=11, stage="development", cause=ACTION,
                    target="d" * 64, expires=int(time.time()) + 100)
        return Mock(return_value=(dict(base, **request), "d" * 64, raw))

    def test_a_replayed_owner_question_is_resolved_once_the_owner_answers(self):
        reply = dict(self.ask("reuse"), route="owner")
        self.reply.write_text(json.dumps(reply))
        self.run_handler()
        self.assertEqual(json.loads(self.reply.read_text())["route"], "implement")

    def test_unverifiable_requests_and_changed_ownership_never_publish_a_stale_decision(self):
        self.action["status"] = "reserved"
        self.run_handler()
        self.assertFalse(self.reply.exists())
        self.action["status"] = "acknowledged"
        self.action["epoch"] = 0
        self.run_handler()
        self.assertFalse(self.reply.exists())
        self.action["epoch"] = 1
        with patch.object(choice, "signed_report", self.signed(expires=1)):
            self.run_handler()
        self.assertEqual(json.loads(self.reply.read_text())["route"], "refused")
        self.reply.chmod(0o644)
        self.reply.unlink()
        def moved(*a, **k):
            self.store.state["owner"] = dict(machine="other")
            return dict(route="implement", choice="reuse")
        with patch.object(choice, "signed_report", self.signed()), patch.object(choice, "decide_case", side_effect=moved):
            self.run_handler()
        self.assertFalse(self.reply.exists())

    def test_governor_waits_and_budget_exhaustion_are_reported_to_the_worker_and_no_owner_is_asked(self):
        with patch.object(choice, "signed_report", self.signed()):
            with patch.object(choice, "decide_case", return_value=dict(route="await-evidence")):
                self.run_handler()
            self.assertFalse(self.reply.exists())
            # A Governor with no turn for the first reading or for the ruling leaves the plan standing: no owner is asked.
            spent = dict(route="owner", reason="the Governor's own turns for this Task are used up")
            with patch.object(choice, "decide_case", side_effect=BudgetExhausted("spent")), \
                    patch.object(choice.choice_ruling, "decide", return_value=spent) as ruling:
                self.run_handler()
        result = json.loads(self.reply.read_text())
        self.assertEqual((result["route"], result["receipt"], result["issue"]), ("plan-stands", ACTION, 11))
        self.assertEqual((ruling.call_count, self.store.state.get("questions", {})), (1, {}))
        self.assertEqual(result["action"], "implementation/" + ACTION)

