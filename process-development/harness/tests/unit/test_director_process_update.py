import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from kit.runtime.authority import Authority

D=Path(__file__).resolve().parents[2]


class InstallerTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name);self.h=self.root/"installed/director";(self.h/"bin").mkdir(parents=True)
        self.tool=self.h/"bin/director-process-update"
        shutil.copy2(D/"integration/herdr-director/director/bin/director-process-update",self.tool)
        self.payload=self.h/".process";(self.payload/"runtime").mkdir(parents=True)
        for f in ("runtime/update.py","runtime/authority.py","bin/process"):
            dest=self.payload/f;dest.parent.mkdir(exist_ok=True)
            shutil.copy2(D/"kit"/f,dest)
        files={f.relative_to(self.payload).as_posix():{"mode":f.stat().st_mode&0o777,"sha256":hashlib.sha256(f.read_bytes()).hexdigest()}
               for f in self.payload.rglob("*") if f.is_file()}
        raw=json.dumps({"format":1,"files":files}).encode()
        (self.payload/"release-manifest.json").write_bytes(raw)
        key=self.root/"key";subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
        trust=self.h/"process-release.allowed-signers";trust.write_text("publisher "+key.with_suffix(".pub").read_text())
        self.digest=hashlib.sha256(raw).hexdigest()
        (self.h/"process-release.sig").write_text(Authority(trust).sign({"namespace":"process-release","digest":self.digest},key))
    def invoke(self,*args):
        return subprocess.run([self.tool,*args],env=dict(os.environ,HOME=str(self.root/"user")),capture_output=True,text=True)
    def test_fresh_install_and_repeat_from_installed_theme(self):
        for _ in range(2):
            run=self.invoke();self.assertEqual(run.returncode,0,run.stderr);self.assertEqual(run.stdout.strip(),self.digest)
        machine=self.root/"user/.process"
        self.assertFalse((machine/"bin/process").is_symlink())
        self.assertEqual((machine/"bin/process").read_bytes(),(self.payload/"bin/process").read_bytes())
        self.assertFalse(os.path.lexists(machine/"current"))
        self.assertFalse((machine/"releases").exists())
    def test_tampered_module_refused_before_execution(self):
        (self.payload/"runtime/update.py").write_text("raise RuntimeError('EXECUTED')")
        r=self.invoke();self.assertNotEqual(r.returncode,0);self.assertNotIn("EXECUTED",r.stderr)
        self.assertFalse((self.root/"user/.process/current").exists())
        self.assertNotEqual(self.invoke("unexpected").returncode,0)

    def test_existing_user_entry_prevents_activation(self):
        entry=self.root/"user/.process/bin/process"
        entry.parent.mkdir(parents=True)
        entry.write_text("user owned")
        self.assertNotEqual(self.invoke().returncode,0)
        self.assertEqual(entry.read_text(),"user owned")
        self.assertFalse((self.root/"user/.process/current").exists())
