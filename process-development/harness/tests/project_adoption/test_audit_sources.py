"""Exercise the three one-time migration audit programs against a disposable machine layout."""
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


SOURCES = {
    "inventory.py":"452f92209bea67003b301ff5332380869a56d507c8053515dbda3718b45efdda",
    "surfaces.py":"6d5bc9762b5e95a34de9b8b78c57d56a731bbed4bb22562da4881974989c4df2",
    "reconcile.py":"7604af505d142e7a7332070b498d3ea4108a4a72b936491a0397fc3d43d53d70"}


class MigrationAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.audit = self.home/"audit"
        self.audit.mkdir()
        original = Path(os.environ.get("PROCESS_VETTING_AUDIT_SOURCE",Path(__file__).resolve().parents[1]/"fixtures/audit-sources"))
        for name,digest in SOURCES.items():
            path = original/name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),digest)
            shutil.copyfile(path,self.audit/name)
        self.repo = self.home/"projects/multipli"
        self.repo.mkdir(parents=True)
        self.env = dict(os.environ,HOME=temp.name,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
        self.git("init","-q","-b","main")
        self.put(self.repo/"AGENTS.md","# Instruction\n1. Read .process/task.md\n")
        self.put(self.repo/".process/task.md","# Task\n")
        self.git("add",".")
        self.git("-c","user.name=Fixture","-c","user.email=a@localhost","commit","-qm","baseline")
        self.git("update-ref","refs/remotes/origin/main","HEAD")
        child = dict(number=7,title="child",state="OPEN",body="## Acceptance criteria\n- Visible result",
                     subIssues=dict(totalCount=0,nodes=[]))
        parent = dict(child,number=2774,title="parent",subIssues=dict(totalCount=1,nodes=[child]))
        self.put(self.audit/"2719-tree.json",json.dumps(dict(subIssues=dict(totalCount=1,nodes=[parent]))))

    def put(self,path,data):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(data)

    def git(self,*args):
        subprocess.run(["git","-C",self.repo,*args],check=True,env=self.env,capture_output=True)

    def rows(self,name):
        with (self.audit/name).open() as file:
            return list(csv.DictReader(file,delimiter="\t"))

    def execute(self,program,driver=None):
        args = ["-c",driver] if driver else [self.audit/program]
        return subprocess.run([sys.executable,"-IB",*args],cwd=self.audit,env=self.env,
                              text=True,capture_output=True,check=True,timeout=60)

    def test_inventory_captures_both_git_revisions_and_the_literal_caller(self):
        self.put(self.repo/".process/task.md","# Changed task\n")
        self.git("-c","user.name=Fixture","-c","user.email=a@localhost","commit","-qam","change")
        self.execute("inventory.py")
        rows = [r for r in self.rows("source-inventory.tsv") if r["path"]==".process/task.md"]
        self.assertEqual({r["revision"] for r in rows},{"origin/main","checkout HEAD"})
        self.assertEqual(len({r["git blob"] for r in rows}),2)
        self.assertEqual(self.rows("calls-and-references.tsv"),[{"caller":"AGENTS.md","literal repository target":".process/task.md"}])

    def test_reconcile_preserves_the_child_criterion_and_counts_unreadable_worktrees(self):
        self.put(self.audit/"worktrees.tsv","worktree\tstatus exit\n"+str(self.repo)+"\t1\n")
        self.execute("reconcile.py")
        child = next(r for r in self.rows("requirements-to-plan.tsv") if r["issue"]=="7")
        self.assertEqual((child["direct requirement"],child["written criteria or original description"]),("2774","- Visible result"))
        self.assertEqual(self.rows("unreadable-worktree-status.tsv")[0]["on-disk process files"],"2")

    def test_surfaces_counts_fixture_hooks_timers_and_nested_requirements(self):
        for path in (self.repo/".claude/settings.json",self.repo/".claude/settings.local.json",self.home/".claude/settings.json"):
            self.put(path,json.dumps({"hooks":{"Stop":[{"hooks":[{"type":"command","command":"fixture"}]}]}}))
        self.put(self.audit/"mvp1-board.json",json.dumps([{"data":{"organization":{"projectV2":{"items":{
            "nodes":[],"totalCount":0,"pageInfo":{"hasNextPage":False}}}}}}]))
        db = self.home/".pane/sessions.db"
        db.parent.mkdir()
        with sqlite3.connect(db) as conn:
            conn.executescript("create table loops(id,name,cron,enabled,agent);"
                               "create table loop_runs(loop_id,slot_at_ms,status);"
                               "insert into loops values(1,'old hourly','hourly',0,'codex');")
        # The archived one-time inventory hardcoded a temporary main checkout. Redirect that
        # sole read to this fixture so the test works on machines that never had the checkout.
        driver = """import runpy
from pathlib import Path
original = Path.read_text
def fixture(self,*args,**kwargs):
    if str(self)=='/private/tmp/multipli-herdr-only/.claude/settings.json':
        self=Path.home()/'projects/multipli/.claude/settings.json'
    return original(self,*args,**kwargs)
Path.read_text=fixture
runpy.run_path('surfaces.py',run_name='__main__')
"""
        self.execute("surfaces.py",driver)
        self.assertEqual({r["configuration"] for r in self.rows("hook-routing.tsv")},{"main","checkout","local overrides","personal"})
        self.assertEqual(self.rows("legacy-timers.tsv")[0]["enabled"],"0")
        self.assertEqual(self.rows("2719-coverage.tsv")[0]["child issues"],"7")
