from pathlib import Path
import hashlib
import json
import os
import subprocess
import runpy
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.build_checks import build_policy
from kit.runtime.train_source import train_source, confirm_train_refs


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


class TrainSourceTests(unittest.TestCase):
    def test_train_resolves_each_named_build_row_only_from_its_base_commit(self):
        config = self.repo / ".process/project.json"
        config.parent.mkdir()
        document = {"train": {"buildRows": ["checks", "compile"]},
                    "matrix": [{"id": "checks", "command": ["pnpm", "typecheck"]}],
                    "gate": [{"id": "compile", "command": ["pnpm", "build"]}]}
        config.write_text(json.dumps(document))
        git(self.repo, "add", ".process/project.json")
        base = self.commit("configured checks")
        document["gate"][0]["id"] = "checks"
        config.write_text(json.dumps(document))
        git(self.repo, "add", ".process/project.json")
        candidate = self.commit("duplicate check in candidate")
        self.assertEqual(build_policy(self.repo, base, candidate), [["pnpm", "typecheck"], ["pnpm", "build"]])
        with self.assertRaisesRegex(Refused, "unambiguous"):
            build_policy(self.repo, candidate, candidate)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.repo = root / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main", "--template=")
        self.binding = dict(root=str(self.repo), slug="example/repo", branch="main")
        self.cache = root / "cache"
        git(self.repo, "remote", "add", "origin", self.repo.as_uri())
        self.base = self.commit("base")
        self.head = self.commit("train")
        git(self.repo, "update-ref", "refs/pull/7/head", self.head)
        git(self.repo, "reset", "-q", "--hard", self.base)
        self.train = dict(pr=7, base=self.base, head=self.head)

    def commit(self, message):
        git(self.repo, "-c", "user.email=test@localhost", "-c", "user.name=test",
            "commit", "-qm", message, "--allow-empty")
        return git(self.repo, "rev-parse", "HEAD")

    def test_exact_source_survives_restart_without_changing_project_refs(self):
        before = git(self.repo, "show-ref")
        path = train_source(self.cache, self.binding, self.train)
        self.assertEqual(git(path, "rev-parse", "refs/remotes/origin/main"), self.base)
        self.assertEqual(git(path, "rev-parse", "refs/pull/7/head"), self.head)
        self.assertEqual(git(path, "remote"), "")
        self.assertFalse((path / "FETCH_HEAD").exists())
        self.assertEqual(train_source(self.cache, self.binding, self.train), path)
        self.assertEqual(git(self.repo, "show-ref"), before)
        git(path, "update-ref", "refs/pull/7/head", self.base)
        with self.assertRaises(Refused):
            train_source(self.cache, self.binding, self.train)

    def test_changed_remote_ref_never_enters_cache(self):
        confirm_train_refs(self.binding,self.train)
        git(self.repo, "update-ref", "refs/pull/7/head", self.base)
        with self.assertRaises(Refused):
            confirm_train_refs(self.binding,self.train)
        with self.assertRaises(Refused):
            train_source(self.cache, self.binding, self.train)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_offline_matrix_reads_its_base_and_head_from_the_pinned_repository(self):
        source = train_source(self.cache, self.binding, self.train)
        script = Path(__file__).resolve().parents[2] / "kit/scripts/qa-matrix.py"
        matrix = runpy.run_path(str(script))
        pair = matrix["promotion_commits"]
        self.assertEqual(pair(source,"7","main",self.base,self.head), (self.head,self.base))
        with self.assertRaises(matrix["Failure"]):
            pair(source,"7","main",self.head,self.base)

    def test_matrix_entry_refuses_a_stale_pr_before_launching_a_worker(self):
        folder = self.repo/".process"
        folder.mkdir()
        (folder/"project.json").write_text(json.dumps(dict(repository=dict(slug="example/repo",defaultBranch="main"))))
        job = Path(__file__).resolve().parents[2]/"kit/bin/process-job"
        run = subprocess.run([job,"verify-matrix","--project",self.repo,"--pr","7","--base",self.base,
                              "--head",self.base,"--image","sha256:"+"a"*64,"--evidence-dir",self.cache/"evidence"],
                             capture_output=True,text=True)
        self.assertEqual(run.returncode,2)
        self.assertIn("promotion refs differ",run.stderr)
        self.assertFalse(self.cache.exists())
        home = self.repo.parent/"home"
        brokers = home/".process/brokers"
        brokers.mkdir(parents=True)
        config = brokers/(hashlib.sha256(self.binding["slug"].encode()).hexdigest()+".json")
        config.write_text(json.dumps(dict(project=self.binding["slug"],matrixExecutor=dict(
            kind="macos",image="sha256:"+"b"*64))))
        config.chmod(0o600)
        run = subprocess.run(run.args,capture_output=True,text=True,env=dict(os.environ,HOME=str(home)))
        self.assertEqual(run.returncode,2)
        self.assertIn("registered native matrix image",run.stderr)
        self.assertFalse(self.cache.exists())
