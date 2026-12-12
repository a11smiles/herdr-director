"""Run Herdr's native checker on the staged files over the pinned Director mod."""
import os
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from kit.runtime.authority import Authority


class ModCheckTests(unittest.TestCase):
    def test_installed_director_views_theme_and_layout_survive_overlay(self):
        source = Path(os.environ["PROCESS_VETTING_DIRECTOR_CLONE"]).resolve(strict=True)
        installed = Path(os.environ.get("PROCESS_VETTING_HERDR_PROFILE",Path.home()/".config/herdr-app"))
        overlay = Path(__file__).resolve().parents[2]/"integration/herdr-director"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/"tests.tar"
            subprocess.run(["git","-C",source,"archive","--output="+str(archive),
                            "4a8ab4253109135edc6e2a255bc8d6aa4be08c40","tests"],check=True)
            subprocess.run(["tar","-xf",archive,"-C",root],check=True)
            paths = [Path("themes/director.json"),Path("layouts/director.json")]
            paths.extend(file.relative_to(installed) for file in (installed/"mods/director").rglob("*") if file.is_file())
            before = {}
            reconciled = {}
            for name in paths:
                dest = root/name
                dest.parent.mkdir(exist_ok=True,parents=True)
                shutil.copy2(installed/name,dest)
                if (overlay/name).exists():
                    # This is the distributed Director revision immediately before the flat-layout update.
                    original = subprocess.check_output(["git","-C",source,"show",
                          "3f2466ca5283ade454d99dde7fcc8d700a66fb4c:"+name.as_posix()])
                    if dest.read_bytes() != original:
                        base = root / "base-file"
                        base.write_bytes(original)
                        merged = subprocess.run(["git","merge-file","-p",dest,base,overlay/name],
                                                capture_output=True)
                        self.assertEqual(merged.returncode,0,f"installed edits conflict in {name}")
                        # Reversing only our patch must reproduce every installed edit byte for byte.
                        candidate = root / "merged-file"
                        candidate.write_bytes(merged.stdout)
                        reverse = subprocess.run(["git","merge-file","-p",candidate,overlay/name,base],
                                                 check=True,capture_output=True)
                        self.assertEqual(reverse.stdout,dest.read_bytes(),str(name))
                        reconciled[name] = merged.stdout
                else:
                    before[name] = hashlib.sha256(dest.read_bytes()).digest()
            shutil.copytree(overlay,root,dirs_exist_ok=True)
            for name,contents in reconciled.items():
                (root/name).write_bytes(contents)
            for name,digest in before.items():
                self.assertEqual(hashlib.sha256((root/name).read_bytes()).digest(),digest,name)
            profile = root/"profile"
            profile.mkdir()
            env = dict(os.environ,HOME=str(root),HERDR_APP_HOME=str(profile),HC_SOCKET=str(root/"unused.sock"))
            checked = subprocess.run(["herdr-app","check",root/"mods/director"],env=env,capture_output=True,text=True,timeout=45)
            self.assertEqual(checked.returncode,0,checked.stderr)
            self.exercise_update(root,env)

    def test_initial_render_of_assembled_director(self):
        source = Path(os.environ["PROCESS_VETTING_DIRECTOR_CLONE"]).resolve(strict=True)
        overlay = Path(__file__).resolve().parents[2]/"integration/herdr-director"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root/"base.tar"
            subprocess.run(["git","-C",source,"archive","--output="+str(archive),
                            "4a8ab4253109135edc6e2a255bc8d6aa4be08c40",
                            "mods/director","director","tests","layouts","themes"],check=True)
            subprocess.run(["tar","-xf",archive,"-C",root],check=True)
            mod = root/"mods/director"
            shutil.copytree(overlay,root,dirs_exist_ok=True)
            profile = root/"profile"
            profile.mkdir()
            env = dict(os.environ,HOME=str(root),HERDR_APP_HOME=str(profile),HC_SOCKET=str(root/"unused.sock"))

            def check():
                return subprocess.run(["herdr-app","check",mod],env=env,
                                      capture_output=True,text=True,timeout=45)

            good = check()
            self.assertEqual(good.returncode,0,good.stderr)
            self.assertIn("check passed",good.stdout+good.stderr)
            regression = subprocess.run(["node",root/"tests/run.mjs"],cwd=root,env=env,
                                        capture_output=True,text=True,timeout=180)
            self.assertEqual(regression.returncode,0,regression.stdout+regression.stderr)
            self.exercise_update(root, env)
            (mod/"main.js").write_text("export default {")
            self.assertNotEqual(check().returncode,0)

    def exercise_update(self, root, env):
        dev = Path(__file__).resolve().parents[2]
        evidence = dev.parent/"vetting/reports/executable-unit-evidence.json"
        digest = subprocess.check_output(["python3","-IB",dev/"build-release.py",dev/"kit",
            dev/"packaging/bundle-files.json",evidence,root/"releases"],text=True).strip()
        installed = Path(env["HERDR_APP_HOME"])/"director"
        (installed/"bin").mkdir(parents=True)
        shutil.copy2(root/"director/bin/director-process-update", installed/"bin")
        (root/"releases"/digest).rename(installed/".process")
        key = root/"publisher"
        subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
        signers = installed/"process-release.allowed-signers"
        signers.write_text("publisher "+key.with_suffix(".pub").read_text())
        signature = Authority(signers).sign({"namespace":"process-release","digest":digest},key)
        (installed/"process-release.sig").write_text(signature)
        for file in [".claude/CLAUDE.md",".codex/AGENTS.md",".copilot/copilot-instructions.md"]:
            target = root/file
            target.parent.mkdir(exist_ok=True)
            target.write_text("Personal settings\n")
        env = dict(env, CODEX_HOME=str(root/".codex"), EXPECTED_RELEASE=digest)
        check = subprocess.run(["node",root/"tests/render/process-update.mjs"], env=env,
                                capture_output=True,text=True,timeout=60)
        self.assertEqual(check.returncode,0,check.stderr)
        machine=root/".process"
        self.assertEqual(hashlib.sha256((machine/"release-manifest.json").read_bytes()).hexdigest(),digest)
        self.assertTrue((machine/"bin/process").is_file())
        self.assertFalse(os.path.lexists(machine/"current"))
        self.assertFalse((machine/"releases").exists())
