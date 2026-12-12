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


class InstalledPayload(unittest.TestCase):
    def test_install_from_theme_then_use_without_theme_or_development_tree(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            out=root/"releases"
            evidence=D.parent/"vetting/reports/executable-unit-evidence.json"
            build=subprocess.run(["python3","-IB",str(D/"build-release.py"),str(D/"kit"),
                                  str(D/"packaging/bundle-files.json"),str(evidence),str(out)],
                                 text=True,capture_output=True,check=True)
            digest=build.stdout.strip()
            installed=root/"installed/director";(installed/"bin").mkdir(parents=True)
            (out/digest).rename(installed/".process")
            update=installed/"bin/director-process-update"
            shutil.copy2(D/"integration/herdr-director/director/bin/director-process-update",update)
            key=root/"signer"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-f",str(key),"-N",""],check=True)
            trust=installed/"process-release.allowed-signers"
            trust.write_text("publisher "+key.with_suffix(".pub").read_text())
            (installed/"process-release.sig").write_text(Authority(trust).sign({"namespace":"process-release","digest":digest},key))
            home=root/"user";env=dict(os.environ,HOME=str(home))
            run=subprocess.run([update],env=env,capture_output=True,text=True,check=True)
            self.assertEqual(run.stdout.strip(),digest)
            installed.rename(root/"theme-now-unavailable")
            cli = home/".process/bin/process"
            verified = subprocess.check_output([cli,"verify"],cwd=root,env=env,text=True)
            self.assertEqual(json.loads(verified)["release"],digest)
            repo=root/"other project";subprocess.run(["git","init","-q",str(repo)],check=True)
            (repo/".process").mkdir()
            (repo/".process/project.json").write_text('{"repository":{"slug":"test/sample","defaultBranch":"master"}}')
            proc=subprocess.run([home/".process/bin/process","inspect","--project",str(repo)],
                                cwd=root,env=env,capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(proc.stdout)["branch"],"master")
            (home/".process/guide/worker.md").write_text("changed")
            self.assertNotEqual(subprocess.run([cli,"verify"],env=env,capture_output=True).returncode,0)
