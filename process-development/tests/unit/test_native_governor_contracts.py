import argparse
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import native_governor
from kit.runtime.dispatch import Refused
from kit.runtime.native_governor import (consult, decide_native, dispatched, local_decision, material_change,
                                         read_measurement, validate)
from kit.runtime.plans import save_bytes
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore

CRITERION = "Keep the first signal."


def packet(**changes):
    base = dict(source="plan", authority="delivery", impact="low", question="Which exit?", criteria=[CRITERION],
                evidence=[dict(id="signal", content="First exit was 130.", summary="exit")], rulings=[],
                options=dict(keep=dict(kind="delivery", type="retain", actor="Developer", target="signal"),
                             probe=dict(kind="check", type="measure", actor="QA", target="signal",
                                        check="nested-signal-exit")))
    return dict(base, **changes)


class ValidateTests(unittest.TestCase):
    def test_only_complete_scoped_packets_are_accepted(self):
        validate(packet())
        validate(packet(options=dict(fix=dict(kind="delivery", type="implement", actor="D", target="a" * 7))))
        bad_item = dict(id="Bad Id", content="c", summary="s")
        cases = {
            "not an object": [],
            "source": packet(source="other"),
            "authority": packet(authority="x"),
            "impact": packet(impact="x"),
            "question": packet(question=" "),
            "criteria": packet(criteria="x"),
            "evidence shape": packet(evidence=[dict(id="a", content="c")]),
            "evidence id": packet(evidence=[bad_item]),
            "duplicate": packet(evidence=packet()["evidence"] * 2),
            "rulings": packet(rulings=[bad_item]),
            "empty criteria": packet(criteria=[]),
            "options type": packet(options=[]),
            "option key": packet(options={"Bad Key": dict(kind="delivery", type="retain", actor="D", target="signal")}),
            "option kind": packet(options=dict(a=dict(kind="x", type="retain", actor="D", target="signal"))),
            "option type": packet(options=dict(a=dict(kind="delivery", type="measure", actor="D", target="signal"))),
            "delivery fields": packet(options=dict(a=dict(kind="delivery", type="retain", actor="D", target="signal",
                                                          extra=1))),
            "delivery target": packet(options=dict(a=dict(kind="delivery", type="retain", actor="D", target="nowhere"))),
            "check id": packet(options=dict(a=dict(kind="check", type="measure", actor="Q", target="signal",
                                                   check="other"))),
            "check target": packet(options=dict(a=dict(kind="check", type="measure", actor="Q", target="elsewhere",
                                                       check="nested-signal-exit"))),
        }
        for name, case in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                validate(case)

    def test_material_change_needs_new_evidence_or_new_direction_and_renders_check_data(self):
        def entry(content, summary="s", direction="Direction.", outcome=None):
            row = dict(packet=packet(evidence=[dict(id="signal", content=content, summary=summary)],
                                     rulings=[dict(id="r", content=direction, summary="d")]))
            return dict(row, outcome=outcome) if outcome else row
        history = [entry("First exit was 130.")]
        same = packet(evidence=[dict(id="signal", content="  First   exit was 130  ", summary="other")],
                      rulings=[dict(id="x", content="Direction", summary="z")])
        self.assertFalse(material_change(history, same))
        self.assertTrue(material_change(history, packet(evidence=[dict(id="signal", content="Exit 0.", summary="s")])))
        self.assertTrue(material_change(history, packet(evidence=[dict(id="new", content="Exit 0.", summary="s")])))
        self.assertFalse(material_change(history, packet(evidence=[dict(id="copy", content="First exit was 130", summary="s")])))
        self.assertTrue(material_change(history, packet(rulings=[dict(id="r", content="Other direction", summary="d")])))
        measured = history + [entry("x", outcome=dict(observation_evidence="probe", observation="exit statuses [0, 1]"))]
        replay = packet(evidence=[dict(id="probe", content="exit statuses [0, 1]", summary="s")],
                        rulings=[dict(id="r", content="Direction.", summary="d")])
        self.assertFalse(material_change(measured, replay))
        check = dispatched(packet()["options"]["probe"], packet())
        self.assertEqual(check["evidence_content"], dict(id="signal", content="First exit was 130."))
        self.assertIn("nested-signal-exit", check["close"])
        self.assertEqual(dispatched(packet()["options"]["keep"], packet())["action"],
                         "Retain signal; every required gate still applies.")


class ProviderBoundaryTests(unittest.TestCase):
    def test_consult_hands_the_provider_one_prompt_with_the_guides_the_packet_and_directions(self):
        with patch.object(native_governor, "provider_answer", return_value=dict(route="decide")) as provider:
            answer = consult(packet(), dict(harness="codex", model="m"), ["Owner says so."], timeout=7)
        self.assertEqual(answer, dict(route="decide"))
        args, kwargs = provider.call_args
        self.assertEqual((args[1], kwargs["timeout"], kwargs["native"]), (dict(harness="codex", model="m"), 7, True))
        self.assertIn("Owner says so.", args[2])
        self.assertIn(CRITERION, args[2])
        self.assertEqual(args[3]["properties"]["route"]["enum"], native_governor.ROUTES)
        self.assertEqual(args[3]["required"], list(args[3]["properties"]))

    def test_a_measurement_is_trusted_only_with_a_verified_signature_for_its_own_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            authority = Mock()
            outcome = dict(route="decide")
            stored = save_bytes(archive, json.dumps(dict(entry=dict(source="d1", outcome=outcome), signature="s")).encode())
            state = dict(nativeGovernorOutcomes={"d1": stored, "d2": stored})
            self.assertIsNone(read_measurement(state, archive, authority, "unknown"))
            self.assertEqual(read_measurement(state, archive, authority, "d1"), outcome)
            authority.verify.assert_called_with(dict(source="d1", outcome=outcome), "s", "verified-executor")
            with self.assertRaisesRegex(Refused, "unauthenticated Governor measurement"):
                read_measurement(state, archive, authority, "d2")


class DecideNativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        begin_task(self.store.state, 7, [CRITERION])
        self.cfg = dict(project="r", machine="m", witness=self.tmp.name + "/head", governorSigningKey="k")
        self.trust = Mock()
        self.trust.sign.return_value = "signed"
        self.answer = dict(route="decide", criterion=1, evidence=[1], reason="Observed.", next="keep",
                           **{"pass": "", "fail": "", "excluded_checks": []})
        self.model = Mock(return_value=self.answer)

    def call(self, enabled=True, cfg=None, **changes):
        request = dict(issue=7, case="signal", command="decide", revision=None, packet=packet(), reopen=None, cache=None)
        return decide_native(cfg or self.cfg, self.store, self.trust, dict(request, **changes), lambda: enabled,
                             evaluate=self.model)

    def test_requests_are_refused_before_any_provider_is_consulted(self):
        cases = [
            ("shape", dict(extra=1), Refused, "invalid Governor decide request"),
            ("issue", dict(issue=0), Refused, "invalid issue or case"),
            ("case", dict(case="Bad Case"), Refused, "invalid issue or case"),
            ("cache", dict(cache=["x"]), Refused, "unauthenticated Governor journal; nothing"),
            ("command", dict(command="other"), Refused, "unknown Governor operation"),
            ("measure without check", dict(command="measure", revision=1, packet=None), Refused, "current signed check"),
            ("outcome without check", dict(command="outcome", revision=1, packet=None), Refused, "current signed check"),
            ("revision", dict(revision=1), Refused, "revision belongs"),
            ("reopen first", dict(reopen="Changed."), Refused, "reopening requires changed"),
            ("invalid packet", dict(packet=packet(criteria=[])), ValueError, "criterion"),
            ("unregistered criterion", dict(packet=packet(criteria=["Other."])), Refused, "lacks active dispatch"),
        ]
        for name, changes, error, message in cases:
            with self.subTest(name), self.assertRaisesRegex(error, message):
                self.call(**changes)
        with self.assertRaisesRegex(Refused, "lacks active dispatch"):
            self.call(enabled=False)
        for timeout in (0, 121, "5"):
            with self.subTest(timeout), self.assertRaisesRegex(Refused, "between one and 120"):
                self.call(cfg=dict(self.cfg, governorTimeoutSeconds=timeout))
        with self.assertRaisesRegex(Refused, "registered owning broker"):
            self.call(cfg=dict(self.cfg, machine="other"))
        self.model.assert_not_called()
        self.assertEqual(self.store.state["actions"], {})

    def test_failed_consultations_are_referred_and_a_reopened_case_replaces_them_only_with_new_facts(self):
        self.model.side_effect = ValueError("provider returned nonsense")
        with self.assertRaisesRegex(Refused, "no ruling recorded"):
            self.call()
        failed = next(iter(self.store.state["actions"].values()))
        self.assertEqual((failed["status"], failed["disposition"], failed["nativeRevision"]),
                         ("settled", "referred-to-owner", 1))
        self.assertIn("kind", failed["diagnostic"])
        with self.assertRaisesRegex(Refused, "no authenticated ruling"):
            self.call()
        with self.assertRaisesRegex(Refused, "changed evidence"):
            self.call(reopen="Retry.")
        self.model.side_effect = None
        fresh = packet(evidence=[dict(id="signal", content="Exit 130 again.", summary="exit")])
        result = self.call(reopen="New trace.", packet=fresh)
        self.assertEqual((result["reused"], result["decision"]["route"], result["decision"]["action"]["type"]),
                         (False, "decide", "retain"))
        self.assertEqual(len(result["history"]), 1)
        self.assertEqual(len(self.store.state["nativeGovernorHistory"]["7/signal"]), 1)
        self.model.side_effect = lambda *a, **k: dict(self.answer, route="check", next="keep")
        repeat = self.call(reopen="New trace.", packet=fresh)
        self.assertEqual(repeat["reused"], True)
        self.assertEqual(self.model.call_count, 2)


class LocalDecisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve() / "repo"
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.binding = dict(root=str(self.repo), slug="o/r")
        self.args = argparse.Namespace(issue=7, case="signal", packet=None, reopen=None, command="decide", revision=None)
        self.directory = self.repo / ".git/governor/7"

    def test_the_local_journal_is_sent_as_a_cache_and_replaced_only_by_the_brokers_history(self):
        history = [dict(entry=dict(n=1), signature="s")]
        request = Mock(return_value=dict(history=history, decision=dict(route="decide"), reused=False))
        packet_file = Path(self.tmp.name) / "packet.json"
        packet_file.write_text(json.dumps(packet()))
        result = local_decision(self.binding, argparse.Namespace(**dict(vars(self.args), packet=packet_file)), request)
        sent = json.loads(request.call_args.args[2])
        self.assertEqual((sent["cache"], sent["packet"]["question"], sent["command"]), (None, "Which exit?", "decide"))
        self.assertEqual(request.call_args.args[:2][1], "native-governor")
        self.assertEqual(json.loads((self.directory / "signal.json").read_text()), history)
        self.assertEqual((result["revision"], result["reused"], result["route"]), (1, False, "decide"))
        self.assertEqual(result["record"], str(self.directory / "signal.json"))
        again = Mock(return_value=dict(history=history, decision=dict(route="decide"), reused=True))
        before = (self.directory / "signal.json").stat().st_mtime_ns
        result = local_decision(self.binding, self.args, again)
        self.assertEqual(len(json.loads(again.call_args.args[2])["cache"][0]), 64)
        self.assertEqual(((self.directory / "signal.json").stat().st_mtime_ns, result["reused"]), (before, True))
        extended = history + [dict(entry=dict(n=2), signature="s")]
        local_decision(self.binding, self.args, Mock(return_value=dict(history=extended, decision={}, reused=False)))
        self.assertEqual(len(json.loads((self.directory / "signal.json").read_text())), 2)

    def test_tampered_or_unsafe_local_journals_are_never_sent_to_the_broker(self):
        request = Mock()
        with self.assertRaisesRegex(Refused, "invalid issue"):
            local_decision(self.binding, argparse.Namespace(**dict(vars(self.args), issue=0)), request)
        with self.assertRaisesRegex(Refused, "invalid issue"):
            local_decision(self.binding, argparse.Namespace(**dict(vars(self.args), case="Bad")), request)
        self.directory.mkdir(parents=True)
        path = self.directory / "signal.json"
        for content in (b"not json", b"[]", b"{}", b"\xff\xfe"):
            path.write_bytes(content)
            with self.subTest(content), self.assertRaisesRegex(Refused, "unauthenticated Governor journal"):
                local_decision(self.binding, self.args, request)
        path.unlink()
        path.mkdir()
        with self.assertRaisesRegex(Refused, "unauthenticated Governor journal"):
            local_decision(self.binding, self.args, request)
        path.rmdir()
        link = self.repo / ".git/governor/linked"
        link.symlink_to(self.directory)
        self.directory.rename(self.repo / ".git/governor/real")
        (self.repo / ".git/governor/7").symlink_to(self.repo / ".git/governor/real")
        with self.assertRaisesRegex(Refused, "journal directory"):
            local_decision(self.binding, self.args, request)
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
