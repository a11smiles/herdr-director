import json
import shutil
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit.runtime import jobs, train_candidates, train_measure  # noqa: E402


def graphql(updated="t1", state="ok", notes="n1"):
    row = lambda n: dict(headRefOid="a" * 40, updatedAt=updated, body="b",
                         commits=dict(nodes=[dict(commit=dict(oid="a" * 40, statusCheckRollup=dict(state=state)))]))
    return lambda argv: dict(data=dict(repository=dict(main=dict(target=dict(oid="m")), state=dict(target=dict(oid="s")),
                                                         notes=dict(target=dict(oid=notes)),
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
            self.markers = options["env"].get("PROCESS_BROKER_BUILD")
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
        self.assertEqual(self.markers, "1")

    def test_a_changed_fingerprint_measures_again(self):
        calls = []
        self.owed(calls, graphql())
        self.owed(calls, graphql(updated="t2"))
        self.owed(calls, graphql(state="failing"))
        self.assertEqual(len(calls), 6)

    def test_a_new_head_of_the_agent_notes_measures_every_member_again_and_the_query_names_the_notes(self):
        calls, asked = [], []
        def reads(argv):
            asked.append(argv)
            return graphql(notes="n1")(argv)
        self.owed(calls, reads)
        self.owed(calls, graphql(notes="n1"))
        self.assertEqual(len(calls), 2)
        self.owed(calls, graphql(notes="n2"))
        self.assertEqual(len(calls), 4)
        self.assertIn("notes=refs/notes/agent", asked[0])
        self.assertIn("$notes:String!", [part for part in asked[0] if part.startswith("query=")][0])

    def test_a_measurement_outlives_the_hour_between_builds(self):
        calls = []
        self.owed(calls, graphql())
        import time
        real = time.time
        time.time = lambda: real() + 3700
        self.addCleanup(setattr, time, "time", real)
        self.owed(calls, graphql())
        self.assertEqual(len(calls), 2)
        time.time = lambda: real() + 2 * 3600 + 400
        self.owed(calls, graphql())
        self.assertEqual(len(calls), 4)

    def test_members_of_the_draft_train_are_measured_first_and_each_answer_is_kept_as_it_arrives(self):
        order = []
        def run(argv, **options):
            order.append(int(argv[argv.index("--notes-only") - 1]))
            if len(order) == 2:
                raise OSError("worker killed")
            return SimpleNamespace(stdout="", returncode=0, stderr="")
        from unittest.mock import patch
        with patch.object(train_candidates, "VALIDATORS", 1):
            self.assertEqual(train_candidates.security_owed(
                dict(root="/x", slug="o/r", branch="main"), [(2, "a" * 40), (1, "a" * 40)], run=run,
                checkout=lambda b: nullcontext(dict(root="/x")), read=graphql()), {})
        self.assertEqual(order, [2, 1])
        calls = []
        self.owed(calls, graphql(), answer="")
        self.assertEqual(len(calls), 1)  # only the member whose measurement did not finish is measured again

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

    def test_the_measurement_folder_and_files_are_private_and_hold_only_the_verdict(self):
        import os
        import stat
        train_measure.MEASURED_DIR = str(Path(self.folder.name) / "sub")
        train_measure.remember(4, "k", "- verdict line")
        mine = Path(train_measure.MEASURED_DIR)
        self.assertEqual(stat.S_IMODE(mine.stat().st_mode), 0o700)
        held = mine / "measured-4.json"
        self.assertEqual(stat.S_IMODE(held.stat().st_mode), 0o600)
        self.assertEqual(sorted(json.loads(held.read_text())), ["answer", "at", "key"])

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
    SHA = "a" * 40
    OTHER = "b" * 40

    def setUp(self):
        import importlib.machinery
        import importlib.util
        import os
        path = Path(__file__).resolve().parents[2] / "kit/scripts/pr-metadata.py"
        sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_loader("prm", importlib.machinery.SourceFileLoader("prm", str(path)))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.folder = tempfile.mkdtemp()
        patch = mock.patch.dict(os.environ, {"PROCESS_GH_READ_CACHE": self.folder, "PROCESS_BROKER_BUILD": "1"})
        patch.start()
        os.environ.pop("GITHUB_ACTIONS", None)
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.calls = []

    def asked(self, *args, parse=False, secret=b'{"sha":"x"}', code=0):
        def run(command, **kw):
            self.calls.append(command)
            return mock.Mock(returncode=code, stdout=secret, stderr=b"")
        with mock.patch.object(self.module.subprocess, "run", run):
            return self.module.gh(*args, parse=parse)

    def test_only_commit_addressed_reads_are_shared(self):
        shared = self.module.shared_read
        self.assertTrue(shared(("api", "repos/o/r/git/commits/" + self.SHA)))
        self.assertTrue(shared(("api", "repos/o/r/contents/ci.yml?ref=" + self.SHA)))
        self.assertTrue(shared(("api", "repos/o/r/compare/%s...%s" % (self.SHA, self.OTHER))))
        for live in ("repos/o/r/git/ref/heads/process-state", "repos/o/r/git/ref/heads/main", "repos/o/r/rulesets/3",
                     "repos/o/r/rules/branches/process-state", "repos/o/r/contents/ci.yml?ref=main",
                     "repos/o/r/contents/ci.yml", "repos/o/r/git/commits/main", "repos/o/r/compare/main...%s" % self.SHA,
                     "repos/o/r/pulls/5", "repos/o/../../x/git/commits/" + self.SHA):
            self.assertIsNone(shared(("api", live)), live)
        self.assertIsNone(shared(("auth", "token")))
        self.assertIsNone(shared(("api", "graphql", "-f", "query=x")))
        self.assertIsNone(shared(("api", "-X", "POST", "repos/o/r/git/commits/" + self.SHA)))

    def test_it_is_off_without_the_broker_marker_and_inside_github_actions(self):
        import os
        path = ("api", "repos/o/r/git/commits/" + self.SHA)
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            self.assertIsNone(self.module.shared_read(path))
        del os.environ["PROCESS_BROKER_BUILD"]
        self.assertIsNone(self.module.shared_read(path))
        os.environ["PROCESS_BROKER_BUILD"] = "1"
        del os.environ["PROCESS_GH_READ_CACHE"]
        self.assertIsNone(self.module.shared_read(path))
        os.environ["PROCESS_GH_READ_CACHE"] = self.folder

    def test_notes_are_fetched_unless_the_marker_is_missing_or_it_runs_in_github_actions(self):
        import os
        with mock.patch.dict(os.environ, {"PROCESS_NOTES_PREFETCHED": "1"}), \
                mock.patch.object(self.module, "git") as git:
            self.module.fetch_notes()
            git.assert_not_called()
            os.environ["GITHUB_ACTIONS"] = "true"
            self.module.fetch_notes()
            self.assertEqual(git.call_count, 1)
            del os.environ["GITHUB_ACTIONS"]
            del os.environ["PROCESS_BROKER_BUILD"]
            self.module.fetch_notes()
            self.assertEqual(git.call_count, 2)

    def test_refs_and_rules_are_read_live_each_time_and_commits_by_sha_once(self):
        for path in ("repos/o/r/git/ref/heads/process-state", "repos/o/r/rules/branches/process-state", "repos/o/r/rulesets/3",
                     "repos/o/r/contents/f?ref=main"):
            self.calls.clear()
            self.asked("api", path)
            self.asked("api", path)
            self.assertEqual(len(self.calls), 2, path)
        for path in ("repos/o/r/git/commits/" + self.SHA, "repos/o/r/contents/f?ref=" + self.SHA):
            self.calls.clear()
            self.asked("api", path)
            self.asked("api", path)
            self.assertEqual(len(self.calls), 1, path)

    def test_two_process_state_reads_can_return_different_shas(self):
        path = ("api", "repos/o/r/git/ref/heads/process-state")
        first = self.asked(*path, parse=True, secret=b'{"object":{"sha":"%s"}}' % self.SHA.encode())
        second = self.asked(*path, parse=True, secret=b'{"object":{"sha":"%s"}}' % self.OTHER.encode())
        self.assertEqual((first["object"]["sha"], second["object"]["sha"]), (self.SHA, self.OTHER))

    def test_no_credential_reaches_the_disk_and_files_are_private(self):
        import os
        import stat
        token = self.asked("auth", "token", secret=b"ghp_DUMMYCREDENTIAL123\n")
        self.assertEqual(token.strip(), b"ghp_DUMMYCREDENTIAL123")
        def run(command, **kw):
            self.calls.append(command)
            return mock.Mock(returncode=0, stdout=b"ghp_DUMMYCREDENTIAL123\n", stderr=b"")
        with mock.patch.object(self.module.subprocess, "run", run):
            self.assertTrue(self.module.token_available())
        self.asked("api", "repos/o/r/git/commits/" + self.SHA)
        for root, folders, files in os.walk(self.folder):
            for name in files:
                self.assertNotIn(b"DUMMYCREDENTIAL", (Path(root) / name).read_bytes())
                self.assertEqual(stat.S_IMODE((Path(root) / name).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)
        self.assertEqual(len(os.listdir(self.folder)), 1)

    def test_a_failed_read_is_not_kept(self):
        path = "repos/o/r/git/commits/" + self.SHA
        with self.assertRaises(self.module.Failure):
            self.asked("api", path, code=1)
        import os
        self.assertEqual(os.listdir(self.folder), [])
        self.asked("api", path)
        self.assertEqual(len(self.calls), 2)


if __name__ == "__main__":
    unittest.main()
