"""kit/runtime/contracts.py: events, journal provenance and project portability read from the release's policy."""
import unittest

from kit.runtime.contracts import event_principal, journal_event, project_targets, project_values
from kit.runtime.dispatch import Refused


class ContractTests(unittest.TestCase):
    def test_an_event_needs_a_known_operation_and_exactly_its_declared_fields(self):
        start = dict(schema=1, operation="start", project="o/p", revision="r", machine="m", terminal="t", expires=9)
        self.assertEqual(event_principal(start), "process-owner")
        for name, request in (("not a mapping", "start"), ("unknown operation", dict(start, operation="fly")),
                              ("operation not text", dict(start, operation=3)),
                              ("missing field", {k: v for k, v in start.items() if k != "machine"}),
                              ("extra field", dict(start, extra=1)), ("schema text", dict(start, schema="1")),
                              ("schema bool", dict(start, schema=True)), ("other schema", dict(start, schema=2))):
            with self.subTest(name), self.assertRaises(Refused):
                event_principal(request)

    def test_a_journal_event_must_carry_its_exact_provenance(self):
        event = dict(version=1, project="o/p", purpose="project-state", parent=None, state=dict(project="o/p"))
        journal_event(event)
        journal_event(dict(event, state=dict(project="o/p", version=1)))
        for name, bad in (("not a mapping", []), ("extra field", dict(event, extra=1)),
                          ("version text", dict(event, version="1")), ("version", dict(event, version=2)),
                          ("purpose", dict(event, purpose="other")), ("blank project", dict(event, project="")),
                          ("state not a mapping", dict(event, state=[])),
                          ("state of another project", dict(event, state=dict(project="o/q"))),
                          ("state version", dict(event, state=dict(project="o/p", version=2))),
                          ("state version text", dict(event, state=dict(project="o/p", version="1")))):
            with self.subTest(name), self.assertRaises(ValueError):
                journal_event(bad)

    def test_project_configuration_refuses_private_values_and_unknown_stage_targets(self):
        self.assertEqual(project_values({"a": [{"b": "plain"}, 3]}), None)
        for name, value in (("credential name", {"deploy": {"clientSecret": "x"}}), ("machine path", ["/Users/someone/work"])):
            with self.subTest(name), self.assertRaises(Refused):
                project_values(value)
        good = {"stageTargets": {"plan": {"harness": "codex", "model": "gpt"}, "director": {"model": "m"}}}
        self.assertEqual(project_targets(good), good["stageTargets"])
        self.assertEqual(project_targets({}), {})
        for name, targets in (("not a mapping", []), ("unknown stage", {"nowhere": {"model": "m"}}),
                              ("empty spec", {"plan": {}}), ("spec not a mapping", {"plan": "m"}),
                              ("unknown key", {"plan": {"temperature": 1}}), ("harness", {"plan": {"harness": "vim"}}),
                              ("model not text", {"plan": {"model": 3}}), ("blank model", {"plan": {"model": " "}}),
                              ("option-like model", {"plan": {"model": "-x"}}), ("nul model", {"plan": {"model": "a\0b"}})):
            with self.subTest(name), self.assertRaises(Refused):
                project_targets({"stageTargets": targets})
