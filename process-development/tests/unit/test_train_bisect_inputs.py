"""train_bisect: estimate inputs, registered evidence lookup, prefix recovery and probe preconditions."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import train_bisect as tb
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes

HEAD = "a" * 40
EVIDENCE = ("# QA matrix\n\nPR 2 at head " + HEAD + ".\n\n## Row timing\n\n"
            "| selected | 2026-01-01T03:00:00+00:00 | 2026-01-01T03:01:30+00:00 | 0 | 1.5 | FAIL |\n")


class EstimateTests(unittest.TestCase):
    def test_the_estimate_requires_distinct_rows_with_one_finite_measured_duration_each(self):
        record = dict(included=[dict(pr=n) for n in range(4)])
        timing = lambda **fields: [dict(dict(id="row", seconds=60), **fields)]
        self.assertEqual(tb.estimate(record, ["row"], timing()),
                         "At most 2 row runs for this bisection; estimated 2.00 minutes.")
        self.assertIn("estimated 0.50 minutes", tb.estimate(record, ["row"], timing(seconds=15.0)))
        self.assertIn("estimated 0.00", tb.estimate(record, ["row"], [dict(id="row", seconds=0), dict(id="other", seconds=-5)]))
        refused = (("no members", dict(included=[]), ["row"], timing()), ("not a list", dict(included="x"), ["row"], timing()),
                   ("no rows", record, [], timing()), ("repeated rows", record, ["row", "row"], timing()))
        for name, rec, rows, timings in refused:
            with self.subTest(name), self.assertRaisesRegex(Refused, "included train and distinct selected rows"):
                tb.estimate(rec, rows, timings)
        for name, timings in (("missing", []), ("duplicate", timing() * 2), ("negative", timing(seconds=-1)),
                              ("infinite", timing(seconds=float("inf"))), ("text", timing(seconds="9")),
                              ("nan", timing(seconds=float("nan")))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "row timing"):
                tb.estimate(record, ["row"], timings)


class EvidenceEstimateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.record = dict(included=[{}, {}, {}], matrix=None, head=HEAD)
        self.path = self.root / "record.json"
        self.path.write_text(json.dumps(self.record))

    def run_estimate(self, **options):
        execute = Mock(return_value="searched")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = tb.run_with_estimate(self.path, ["selected"], options.pop("dry", False), execute, **options)
        return result, output.getvalue(), execute

    def test_timing_comes_from_the_recorded_matrix_a_supplied_report_or_the_registered_promotion_evidence(self):
        report = self.root / "evidence.md"
        report.write_text(EVIDENCE)
        result, printed, execute = self.run_estimate(evidence=report)
        self.assertEqual((result, printed), ("searched", "At most 2 row runs for this bisection; estimated 3.00 minutes.\n"))
        self.assertEqual(execute.call_args.args[1], ["selected"])
        report.write_text(EVIDENCE.replace(HEAD, "b" * 40))
        with self.assertRaisesRegex(Refused, "belongs to a different head"):
            self.run_estimate(evidence=report)
        report.write_text("short\n")
        with self.assertRaisesRegex(Refused, "different head"):
            self.run_estimate(evidence=report)
        storage = self.root / "journal.matrix-evidence"
        report_digest = save_bytes(storage, EVIDENCE.encode())
        matrix = save_bytes(storage, json.dumps(dict(files={"evidence.md": report_digest})).encode())
        registered = ({}, dict(), self.root / "journal"), ({}, {}, dict(matrix=dict(evidence=matrix)))
        with patch.object(tb, "registered_project", return_value=(registered[0][0], registered[0][1], registered[0][2])), \
                patch.object(tb, "registered_promotion", return_value=registered[1]):
            result, printed, execute = self.run_estimate(project="registered", dry=True)
        self.assertIn("estimated 3.00 minutes", printed)
        execute.assert_not_called()
        self.assertIsNone(result)
        self.path.write_text(json.dumps(dict(self.record, matrix=[dict(id="selected", seconds=30)])))
        self.assertIn("estimated 1.00 minutes", self.run_estimate(project="registered")[1])

    def test_registered_project_resolves_the_binding_its_private_configuration_and_witness(self):
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="o/r")) as binding, \
                patch("kit.runtime.config.broker_config", return_value="broker") as broker, \
                patch("kit.runtime.config.private_configuration", return_value=dict(witness="/state/witness")) as private:
            found = tb.registered_project("project")
        self.assertEqual(found, (dict(slug="o/r"), dict(witness="/state/witness"), Path("/state/witness")))
        binding.assert_called_once_with("project")
        broker.assert_called_once_with("o/r")
        private.assert_called_once_with("broker")

    def test_the_public_search_requires_the_owning_directors_enabled_train(self):
        cfg = dict(trainEnabled=False)
        search = Mock()
        with patch.object(tb, "registered_project", return_value=({}, cfg, None)), \
                patch.object(tb, "registered_promotion", return_value=({}, None, None)), \
                patch.object(tb, "search_rows", search), self.assertRaisesRegex(Refused, "owning Director's active train"):
            tb.registered_search("project", {}, ["row"])
        search.assert_not_called()


class PrefixRecoveryTests(unittest.TestCase):
    def test_a_generated_integration_commit_between_two_diverged_members_is_the_next_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                                                "-C", str(repo), *args], text=True).strip()
            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "base")
            base = git("rev-parse", "HEAD")
            git("checkout", "-q", "-b", "first")
            git("commit", "-q", "--allow-empty", "-m", "first")
            first = git("rev-parse", "HEAD")
            git("checkout", "-q", "main")
            git("checkout", "-q", "-b", "second")
            git("commit", "-q", "--allow-empty", "-m", "second")
            second = git("rev-parse", "HEAD")
            git("checkout", "-q", "first")
            git("merge", "-q", "--no-ff", "-m", "integrate", "second")
            merged = git("rev-parse", "HEAD")
            record = dict(base=base, head=merged, included=[dict(head=first), dict(head=second)])
            self.assertEqual(tb.train_prefixes(repo, record), [base, first, merged])
            self.assertTrue(tb.ancestor(repo, base, merged))
            self.assertFalse(tb.ancestor(repo, merged, base))
            with patch.object(tb.subprocess, "run", return_value=subprocess.CompletedProcess([], 128)), \
                    self.assertRaisesRegex(Refused, "cannot verify a train prefix"):
                tb.ancestor(repo, base, merged)

    def test_a_search_needs_a_measured_failing_final_train(self):
        for name, prefixes, observed in (("one commit", ["a"], {"0": dict(passed=True)}), ("unmeasured", ["a", "b"], {}),
                                         ("passing", ["a", "b"], {"1": dict(passed=True)})):
            with self.subTest(name), self.assertRaisesRegex(Refused, "measured failing final train"):
                tb.next_probe(prefixes, observed)
