from pathlib import Path
import hashlib
import json
import os
import subprocess
import tempfile
import unittest

from kit.runtime.artifacts import import_head, Refused


class DeveloperArtifactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root/"repo"
        subprocess.run(["git","init","-q",self.repo],check=True)
        self.git("commit","--allow-empty","-qm","base")
        self.base = self.git("rev-parse","HEAD").decode().strip()
        self.source = {"repository":str(self.repo), "revision":self.base}
        (self.root/"outbox").mkdir()

    def git(self, *args, stdin=None):
        return subprocess.check_output(["git","-C",self.repo,"-c","user.name=fixture",
                                        "-c","user.email=fixture@example.test",*args],input=stdin)

    def pack(self):
        head = self.git("rev-parse","HEAD").decode().strip()
        packet = self.git("pack-objects","--stdout","--revs",stdin=(head+"\n^"+self.base+"\n").encode())
        path = self.root/"outbox"/(head+".pack")
        path.write_bytes(packet)
        return head, path

    def test_each_developer_commit_requires_the_issue_lane_before_signing(self):
        from kit.runtime.worker_receipts import action_area, issue_grant
        cfg = dict(project="fixture/lanes", checkoutRoot=str(self.root), workerImage="fixture")
        action = dict(id="b"*64, stage="development", issue=657, epoch=1)
        area = action_area(cfg, action["id"])
        area.mkdir()
        issue_grant(cfg, action, ["docker","run","fixture","worker"], base=self.base, lane="Trivial")
        grant, out = area/"grant", area/"outbox"
        env = dict(os.environ, PROCESS_WORKER_GRANT=str(grant), PROCESS_WORKER_OUTBOX=str(out), HC_TERMINAL_ID="t1")
        def settle():
            return subprocess.run([grant/"process-worker","settle","approved"], cwd=self.repo, env=env,
                                  capture_output=True, text=True)
        self.git("commit","--allow-empty","-qm","red")
        self.git("commit","--allow-empty","-qm","green","-m","Lane: Trivial")
        rejected = settle()
        self.assertNotEqual(rejected.returncode,0)
        self.assertIn("Lane: Trivial",rejected.stderr)
        self.assertFalse((out/"settle.json").exists())
        self.git("reset","--hard",self.base)
        for subject in ("red","green"):
            self.git("commit","--allow-empty","-qm",subject,"-m","Lane: Trivial")
        accepted = settle()
        self.assertEqual(accepted.returncode,0,accepted.stderr)
        self.assertTrue((out/"settle.json").is_file())

    def test_developer_can_correct_invalid_attribution_before_the_first_signed_settlement(self):
        from kit.runtime.worker_receipts import action_area, issue_grant
        cfg = dict(project="fixture/notes",checkoutRoot=str(self.root),workerImage="fixture")
        action = dict(id="a"*64,stage="development",issue=637,epoch=1)
        area = action_area(cfg,action["id"])
        area.mkdir()
        issue_grant(cfg,action,["docker","run","fixture","worker"],base=self.base)
        grant, out = area/"grant",area/"outbox"
        env = dict(os.environ,PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(out),HC_TERMINAL_ID="t1")
        def settle():
            return subprocess.run([grant/"process-worker","settle","approved"],cwd=self.repo,env=env,
                                  capture_output=True,text=True)
        self.git("commit","--allow-empty","-qm","work")
        self.git("notes","--ref=agent","add","-m",'{"agent":"developer-637"}')
        rejected = settle()
        self.assertNotEqual(rejected.returncode,0)
        self.assertIn("attribution",rejected.stderr)
        self.assertFalse((out/"settle.json").exists())
        note = json.dumps(dict(schemaVersion=1,agent={},session={},lines={}))
        self.git("notes","--ref=agent","add","-f","-m",note)
        corrected = settle()
        self.assertEqual(corrected.returncode,0,corrected.stderr)
        self.assertEqual(json.loads((out/"settle.json").read_bytes())["request"]["target"],"approved")

    def test_preserves_commits_and_rejects_corrupt_pack(self):
        self.git("commit","--allow-empty","-qm","red")
        self.git("commit","--allow-empty","-qm","green")
        head, path = self.pack()
        original = path.read_bytes()
        path.write_bytes(original[:20])
        with self.assertRaises(Refused):
            import_head(self.root,self.source,head,scope=[])
        path.unlink()
        os.mkfifo(path)
        with self.assertRaisesRegex(Refused,"must be a regular file"):
            import_head(self.root,self.source,head,scope=[])
        path.unlink()
        dest = self.root/("verified-"+head+".git")
        self.assertFalse(dest.exists())
        path.write_bytes(original)
        import_head(self.root,self.source,head,scope=[])
        import_head(self.root,self.source,head,scope=[])
        history = subprocess.check_output(["git","-C",dest,"log","--format=%s",head],text=True).splitlines()
        self.assertEqual(history,["green","red","base"])

    def test_refuses_unapproved_files_and_unrelated_or_invalid_heads_even_when_objects_are_valid(self):
        (self.repo/"extra").write_text("change")
        self.git("add","extra")
        self.git("commit","-qm","extra")
        head,_ = self.pack()
        with self.assertRaisesRegex(Refused,"scope"):
            import_head(self.root,self.source,head,scope=["intended"])
        with self.assertRaisesRegex(Refused,"project-protected"):
            import_head(self.root,self.source,head,scope=["extra"],protected=["extra"])
        self.assertFalse((self.root/("verified-"+head+".git")).exists())
        import_head(self.root,self.source,head,scope=["extra"])
        with self.assertRaisesRegex(Refused,"project-protected"):
            import_head(self.root,self.source,head,scope=["extra"],protected=["extra"])
        self.git("checkout","--orphan","foreign")
        self.git("read-tree","--empty")
        self.git("commit","--allow-empty","-qm","unrelated")
        head, _ = self.pack()
        with self.assertRaises(Refused):
            import_head(self.root,self.source,head,scope=[])
        self.assertFalse((self.root/("verified-"+head+".git")).exists())
        for invalid in ("short","A"*40,None):
            with self.assertRaisesRegex(Refused,"invalid developer head"):
                import_head(self.root,self.source,invalid,scope=[])
        blob = self.git("hash-object","-w","--stdin",stdin=b"not a commit").decode().strip()
        packet = self.git("pack-objects","--stdout",stdin=(blob+"\n").encode())
        (self.root/"outbox"/(blob+".pack")).write_bytes(packet)
        with self.assertRaisesRegex(Refused,"must name a commit"):
            import_head(self.root,self.source,blob,scope=[])

    def test_accepts_signed_notes_only_for_commits_created_in_this_round(self):
        self.git("commit","--allow-empty","-qm","implementation")
        head,_ = self.pack()
        note=json.dumps(dict(schemaVersion=1,agent=dict(role="developer",model="model"),session=dict(id="session"),
                             lines=dict(added=0,removed=0)))
        def evidence(commit):
            data=json.dumps({commit:note}).encode()
            digest=hashlib.sha256(data).hexdigest()
            (self.root/"outbox"/(digest+".notes")).write_bytes(data)
            return digest
        with self.assertRaisesRegex(Refused,"outside"):
            import_head(self.root,self.source,head,scope=[],attribution=evidence(self.base))
        digest=evidence(head)
        import_head(self.root,self.source,head,scope=[],attribution=digest)
        dest=self.root/("verified-"+head+".git")
        self.assertEqual(subprocess.check_output(["git","-C",dest,"notes","--ref=agent","show",head],text=True).strip(),note)
        with self.assertRaisesRegex(Refused,"different attribution"):
            import_head(self.root,self.source,head,scope=[],attribution=None)
        self.git("commit","--allow-empty","-qm","second")
        second,_ = self.pack()
        for value,message in ((7,"invalid developer commit note"),("x"*16385,"invalid developer commit note"),
                              (json.dumps(dict(schemaVersion=2,agent={},session={},lines={})),"invalid attribution note format"),
                              (json.dumps(dict(schemaVersion=1,agent={},session={})),"invalid attribution note format")):
            data=json.dumps({second:value}).encode()
            digest=hashlib.sha256(data).hexdigest()
            (self.root/"outbox"/(digest+".notes")).write_bytes(data)
            with self.subTest(message=message,value=str(value)[:20]),self.assertRaisesRegex(Refused,message):
                import_head(self.root,self.source,second,scope=[],attribution=digest)
        self.assertFalse((self.root/("verified-"+second+".git")).exists())


class HostedDeveloperNotes(unittest.TestCase):
    """A hosted developer's checkout runs no note hook unless the project carries one, so its handoff names no note:
    the process records the turn's own commits from the journal, and the metadata writer finds a developer."""
    setUp, git, pack = DeveloperArtifactTests.setUp, DeveloperArtifactTests.git, DeveloperArtifactTests.pack

    def metadata(self):
        import importlib.util
        from kit.runtime import artifacts
        path = Path(artifacts.__file__).resolve().parents[1]/"scripts/pr-metadata.py"
        spec = importlib.util.spec_from_file_location("pr_metadata_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def measured(self, dest, commits):
        """(the agents, the band) the metadata writer computes for these commits from the notes in `dest`."""
        writer, here = self.metadata(), os.getcwd()
        os.chdir(dest)
        try:
            found = writer.notes(("refs/notes/agent",))
            authors = {commit: "Claude <noreply@example.test>" for commit in commits}
            settings = dict(agentAuthors=[], enforceAttribution=False)
            counts = {"src/feature.py": {commit: 3 for commit in commits}}
            retained, _, _, counted = writer.retained_from(counts, authors, writer.agent_commits(authors, found, settings), False)
            return writer.agents_of(authors, found, ledger=False), writer.band(retained["agentLines"], retained["humanLines"], counted)
        finally:
            os.chdir(here)

    def change(self, text):
        (self.repo/"src").mkdir(exist_ok=True)
        (self.repo/"src/feature.py").write_text(text)
        self.git("add","src/feature.py")
        self.git("commit","-qm","change")
        return self.git("rev-parse","HEAD").decode().strip()

    def test_commits_without_a_note_are_unattributed_until_the_process_records_the_turn(self):
        from kit.runtime.worker_receipts import developer_rounds
        first = self.change("a\nb\nc\n")
        self.pack()
        empty = hashlib.sha256(b"{}").hexdigest()  # what every hosted developer handoff carried: no note at all
        (self.root/"outbox"/(empty+".notes")).write_bytes(b"{}")
        import_head(self.root,self.source,first,scope=["src"],attribution=empty)
        agents, band = self.measured(self.root/("verified-"+first+".git"), [first])
        self.assertEqual((agents, band), ({}, "unknown"))
        # the journal's record of the turn: the registered developer target, as a correction turn that names no agent
        cfg = dict(targets=dict(development=dict(harness="claude", role="developer", model="model-5")))
        action = dict(id="d"*64, issue=123, stage="development", acknowledgedAt=1797685040)
        second = self.change("a\nb\nc\nd\n")
        self.pack()
        rounds = developer_rounds(cfg, dict(tasks={}, actions={}), action, second)
        import_head(self.root,self.source,second,scope=["src"],attribution=empty,rounds=rounds)
        dest = self.root/("verified-"+second+".git")
        agents, band = self.measured(dest, [first, second])
        self.assertEqual((list(agents), band == "unknown"), (["developer-claude-code-model-5"], False))
        entry = agents["developer-claude-code-model-5"]
        self.assertEqual((entry["role"], entry["harness"], entry["commits"], entry["lines"], entry["sessions"]),
                         ("developer", "Claude Code", 2, dict(added=4, removed=0), ["process-turn-"+"d"*16]))
        note = json.loads(subprocess.check_output(["git","-C",dest,"notes","--ref=agent","show",second],text=True))
        self.assertEqual((note["recordedBy"], note["session"]["started"], note["lines"]),
                         ("process", "2026-12-19T12:57:20Z", dict(added=1, removed=0)))

    def test_a_note_the_worker_wrote_stands_and_an_earlier_turn_is_recorded_as_its_own(self):
        from kit.runtime.worker_receipts import developer_rounds
        first = self.change("a\n")
        second = self.change("a\nb\n")
        self.pack()
        own = json.dumps(dict(schemaVersion=1,agent=dict(role="developer",harness="codex",model="m"),session=dict(id="s"),
                              lines=dict(added=1,removed=0),recordedAt="2026-12-19T00:00:00Z"))
        data = json.dumps({second: own}).encode()
        digest = hashlib.sha256(data).hexdigest()
        (self.root/"outbox"/(digest+".notes")).write_bytes(data)
        cfg = dict(targets=dict(development=dict(harness="claude", role="developer", model="model-5")))
        earlier = dict(id="e"*64, issue=123, stage="development", status="settled", disposition="approved", head=first,
                       settledAt=5, assignedAgent=dict(harness="codex", model="other"))
        state = dict(tasks={"123": dict(started=dict(head=self.base))}, actions={"e"*64: earlier})
        rounds = developer_rounds(cfg, state, dict(id="d"*64, issue=123, stage="development"), second)
        self.assertEqual([(turn["since"], turn["head"], turn["agent"]["harness"], turn["agent"]["model"]) for turn in rounds],
                         [(self.base, first, "codex", "other"), (None, second, "claude-code", "model-5")])
        import_head(self.root,self.source,second,scope=["src"],attribution=digest,rounds=rounds)
        dest = self.root/("verified-"+second+".git")
        show = lambda commit: json.loads(subprocess.check_output(["git","-C",dest,"notes","--ref=agent","show",commit],text=True))
        self.assertEqual((show(second), show(first)["agent"]["model"], show(first)["session"]["id"]),
                         (json.loads(own), "other", "process-turn-"+"e"*16))
