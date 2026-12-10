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

    def test_refuses_unrelated_commit_even_when_its_objects_are_valid(self):
        self.git("checkout","--orphan","foreign")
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

    def test_valid_commit_with_an_unapproved_file_is_refused(self):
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
