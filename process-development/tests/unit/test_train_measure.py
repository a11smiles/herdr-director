import json
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit.runtime import jobs, train_candidates, train_measure  # noqa: E402


def graphql(updated="t1", state="ok"):
    row = lambda n: dict(headRefOid="a" * 40, updatedAt=updated, body="b",
                         commits=dict(nodes=[dict(commit=dict(oid="a" * 40, statusCheckRollup=dict(state=state)))]))
    return lambda argv: dict(data=dict(repository=dict(main=dict(target=dict(oid="m")), state=dict(target=dict(oid="s")),
                                                         p1=row(1), p2=row(2))))


class MeasureCache(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        train_measure.MEASURED_DIR = self.folder.name
        self.addCleanup(self.clean)

    def clean(self):
        train_measure.MEASURED_DIR = None
        train_measure.PHASES.clear()
        self.folder.cleanup()

    def owed(self, calls, read, answer="- needs a completed security review"):
        def run(argv, **options):
            calls.append(argv[-4])
            return SimpleNamespace(stdout=answer + "\n" if answer else "", returncode=1 if answer else 0, stderr="")
        return train_candidates.security_owed(dict(root="/x", slug="o/r", branch="main"), [(1, "a" * 40), (2, "a" * 40)],
                                              run=run, checkout=lambda b: nullcontext(dict(root="/x")), read=read)

    def test_unchanged_members_are_not_measured_again_and_verdicts_are_equal(self):
        calls = []
        first = self.owed(calls, graphql())
        second = self.owed(calls, graphql())
        self.assertEqual(len(calls), 2)
        self.assertEqual(first, second)
        self.assertEqual(set(first), {1, 2})

    def test_a_changed_fingerprint_measures_again(self):
        calls = []
        self.owed(calls, graphql())
        self.owed(calls, graphql(updated="t2"))
        self.owed(calls, graphql(state="failing"))
        self.assertEqual(len(calls), 6)

    def test_valid_members_are_remembered_too_and_unreadable_fingerprints_cache_nothing(self):
        calls = []
        self.assertEqual(self.owed(calls, graphql(), answer=""), {})
        self.assertEqual(self.owed(calls, graphql(), answer=""), {})
        self.assertEqual(len(calls), 2)
        def broken(argv):
            raise OSError("down")
        self.owed(calls, broken)
        self.owed(calls, broken)
        self.assertEqual(len(calls), 6)

    def test_a_member_that_ran_out_of_time_is_not_remembered(self):
        from kit.runtime import check_budget
        check_budget.start(0)
        self.addCleanup(check_budget.clear)
        calls = []
        found = self.owed(calls, graphql())
        self.assertEqual(set(found.values()), {check_budget.PENDING % "metadata"})
        check_budget.clear()
        self.owed(calls, graphql())
        self.assertEqual(len(calls), 2)

    def test_no_cache_folder_measures_every_time(self):
        train_measure.MEASURED_DIR = None
        calls = []
        self.owed(calls, graphql())
        self.owed(calls, graphql())
        self.assertEqual(len(calls), 4)

    def test_report_line(self):
        train_measure.PHASES.update(metadata=3, notes=2)
        self.assertEqual(train_measure.report("p/train-build/s1", 8),
                         "Train build s1: 8 candidates measured in 5 s (clone 0, metadata 3, notes 2, threads 0, assembly 0)")


class SecondBuild(unittest.TestCase):
    def test_a_second_build_returns_at_once_while_the_first_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            lock = str(Path(folder) / "b.lock")
            with jobs.building(lock) as first:
                self.assertTrue(first)
                with jobs.building(lock) as second:
                    self.assertFalse(second)
            with jobs.building(lock) as again:
                self.assertTrue(again)


class SharedReads(unittest.TestCase):
    def test_only_build_wide_reads_are_shared(self):
        import importlib.machinery
        import importlib.util
        path = Path(__file__).resolve().parents[2] / "kit/scripts/pr-metadata.py"
        sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_loader("prm", importlib.machinery.SourceFileLoader("prm", str(path)))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        import os
        os.environ["PROCESS_GH_READ_CACHE"] = "/x"
        self.addCleanup(os.environ.pop, "PROCESS_GH_READ_CACHE")
        self.assertTrue(module.shared_read(("api", "repos/o/r/contents/ci.yml?ref=main")))
        self.assertTrue(module.shared_read(("api", "repos/o/r/rulesets/3")))
        self.assertTrue(module.shared_read(("auth", "token")))
        self.assertIsNone(module.shared_read(("api", "repos/o/r/pulls/5")))
        self.assertIsNone(module.shared_read(("api", "graphql", "-f", "query=x")))
        self.assertIsNone(module.shared_read(("api", "-X", "POST", "repos/o/r/contents/x")))
        del os.environ["PROCESS_GH_READ_CACHE"]
        self.assertIsNone(module.shared_read(("api", "repos/o/r/rulesets/3")))
        os.environ["PROCESS_GH_READ_CACHE"] = "/x"


if __name__ == "__main__":
    unittest.main()
