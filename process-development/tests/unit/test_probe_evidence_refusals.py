import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.probe_evidence import observed, probe_contracts, verify_probes, verify_proof
from kit.runtime.train_source import git
from test_probe_evidence import ProbeEvidenceTests as Fixture


class ProbeContractRefusalTests(unittest.TestCase):
    setUp = Fixture.setUp

    def plan(self, *probes, extra=""):
        return (f"## Criterion 1\n{self.spec['criterion']}\n" + extra + "```process-probes\n" + json.dumps(list(probes))
                + "\n```\n## Scope\n- `a.py`\n")

    def test_probe_blocks_with_malformed_contracts_are_refused_before_they_bind_a_plan(self):
        criteria = [self.spec["criterion"]]
        text = lambda *p, **k: self.plan(*p, **k)
        refusals = [
            ("complete process-probes block", "```process-probes\n[]\n```\n```process-probes\n[]\n```\n"),
            ("invalid probe contract JSON", "```process-probes\n{nope\n```\n"),
            ("at least one required probe", "```process-probes\n[]\n```\n"),
            ("identify the criterion", text(dict(self.spec, windows=[]))),
            ("identify the criterion", text(dict(self.spec, redRequired="yes"))),
            ("IDs must be distinct", text(self.spec, dict(self.spec))),
            ("argument vector", text(dict(self.spec, testCommand=[]))),
            ("argument vector", text(dict(self.spec, testCommand=["ok", "bad\0"]))),
            ("written requirement and approved test file", text(dict(self.spec, retainedTest=dict(path="a.py", requirementQuote="Nothing")))),
            ("written requirement and approved test file", text(dict(self.spec, retainedTest=dict(path="b.py", requirementQuote="Observe")))),
            ("written requirement and approved test file", text(dict(self.spec, retainedTest="a.py"))),
        ]
        for message, block in refusals:
            with self.subTest(message=message, block=block[:60]), self.assertRaisesRegex(Refused, message):
                probe_contracts(block, criteria)
        accepted = dict(self.spec, testCommand=["python3", "-m", "unittest"], retainedTest=dict(path="a.py", requirementQuote="Observe"))
        self.assertEqual(probe_contracts(text(accepted), criteria), [accepted])
        self.assertEqual(probe_contracts(text(self.spec), criteria, [self.spec]), [self.spec])
        with self.subTest("an unchanged-id revision keeps an unrelated probe's missing case check"):
            prior = [dict(self.spec, caseCheck=dict(command=["x"], expected={}, verification="v"))]
            with self.assertRaisesRegex(Refused, "established decision predicate"):
                probe_contracts(text(self.spec), criteria, prior)

    def test_reported_observations_that_are_not_individual_cells_of_the_contract_are_refused(self):
        def refuses(message, rows, reported=None):
            with self.subTest(message=message, rows=str(rows)[:50]), self.assertRaisesRegex(Refused, message):
                verify_probes([self.spec], {"git": rows} if reported is None else reported, self.head)
        good = self.rows[0]
        refuses("individual probe observation", [None])
        refuses("differs from the approved contract", [dict(good, environment="Z")])
        refuses("differs from the approved contract", [dict(good, window=None)])
        refuses("a green observation must name the reviewed head", [dict(good, phase="green", head="a" * 40)])
        refuses("has phase 'amber'", [dict(good, phase="amber")])
        refuses("missing probe fixture", [dict(good, fixture=None)])
        refuses("repeat of an unchanged", [good, dict(good)])
        refuses("retain every approved probe", None, reported=[])
        refuses("retain every approved probe", None, reported={"git": [], "other": []})
        refuses("expected probe attempts", None, reported={"git": "rows"})
        refuses("is inconclusive for criterion", self.rows[:-1])
        refuses("is defect for criterion", [dict(good, holds=False)])
        verify_probes([self.spec], {"git": self.rows}, self.head)
        self.assertEqual(observed(self.spec, "not a row"), "inconclusive")


class ProofVerificationRefusalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "--template=", "-qb", "main")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@localhost")
        heads = []
        for name in ("one", "two", "three"):
            (self.repo / "driver.py").write_text(f"# {name}\n")
            if name == "three":
                (self.repo / "test_driver.py").write_text("# regression\n")
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-qm", name)
            heads.append(git(self.repo, "rev-parse", "HEAD"))
        self.red, self.base, self.head = heads
        self.assignment = dict(purpose="disposable", criterion="C", check="probe")
        self.report = dict(assignment=self.assignment, command="python3 driver.py",
                           red=dict(head=self.red, exit=1, observation="stays open"),
                           green=dict(head=self.base, exit=0, observation="closed"))

    def verify(self, report=None, assignment=None, head=None):
        return verify_proof(assignment or self.assignment, report or self.report, self.base, head or self.base, self.repo)

    def test_proof_must_identify_assigned_check_ancestor_revisions_and_the_retained_regression(self):
        self.assertIsNone(self.verify())
        def changed(**parts):
            report = json.loads(json.dumps(self.report))
            for key, value in parts.items():
                report[key] = value if not isinstance(value, dict) else dict(report[key], **value)
            return report
        refusals = [
            ("field command: expected the reproduction command", changed(command=" ")),
            ("field command", changed(command=["node", ""])),
            ("field assignment: expected the object in proof-assignment.json", changed(assignment=dict(self.assignment, check="other"))),
            ("field assignment", changed(assignment="f" * 64)),
            ("field check: this action is assigned the check probe", changed(check="other")),
            ("field red.exit: expected the nonzero exit", changed(red=dict(exit=0))),
            ("field green.exit: expected 0", changed(green=dict(exit=1))),
            ("field red.head: expected the full commit", changed(red=dict(head="short"))),
            ("field green.observation", changed(green=dict(observation=" "))),
            ("field red: expected an object", changed(red=None)),
            ("field red.head: expected an earlier commit", changed(red=dict(head=self.base))),
            ("two different observations", changed(red=dict(observation="closed"))),
            ("field green.head: expected the submitted head " + self.base, changed(green=dict(head=self.red))),
            ("field red.head: expected an ancestor", changed(red=dict(head="f" * 40))),
            ("must be one JSON object", ["not", "an", "object"]),
        ]
        for message, report in refusals:
            with self.subTest(message=message, report=str(report)[-60:]), self.assertRaisesRegex(Refused, message):
                self.verify(report)
        retained = dict(purpose="retained", criterion="C", check="probe", path="test_driver.py", requirementQuote="C")
        report = dict(self.report, assignment=retained, green=dict(self.report["green"], head=self.head))
        self.assertIsNone(verify_proof(retained, report, self.base, self.head, self.repo))
        with self.subTest("the approved regression file did not change"), self.assertRaisesRegex(Refused, "must change the approved regression file driver.py"):
            verify_proof(dict(retained, path="driver.py"), dict(report, assignment=dict(retained, path="driver.py")),
                         self.head, self.head, self.repo)
