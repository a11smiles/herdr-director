import hashlib
import json
import os
from pathlib import Path
import shutil
import runpy
import subprocess
import tempfile
import unittest


class VerifiedInstallerModuleTests(unittest.TestCase):
    def setUp(self):
        self.load = runpy.run_path(str(Path(__file__).resolve().parents[2]/"director/bin/director-process-update"))["load_verified"]

    def test_installer_module_runs_from_the_bytes_identified_by_the_release_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp)/"installer.py"
            module.write_bytes(b"INSTALL_LAYOUT = 'flat'\n")
            digest = hashlib.sha256(module.read_bytes()).hexdigest()
            loaded = self.load("installer",module,digest)
            self.assertEqual(loaded.INSTALL_LAYOUT,"flat")

    def test_altered_installer_module_is_rejected_before_its_code_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp)/"executed"
            module = Path(tmp)/"installer.py"
            module.write_text(f"open({str(marker)!r},'w').close()")
            with self.assertRaisesRegex(ValueError,"invalid installer module"):
                self.load("installer",module,hashlib.sha256(b"published bytes").hexdigest())
            self.assertFalse(marker.exists())


class MachineUpdateTests(unittest.TestCase):
    def test_install_from_theme_then_use_without_theme_or_development_tree(self):
        source=Path(__file__).resolve().parents[2]/"director"
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            theme=root/"distribution"
            shutil.copytree(source/".process",theme/".process")
            (theme/"bin").mkdir()
            for name in ("bin/director-process-update","process-release.allowed-signers","process-release.sig"):
                shutil.copy2(source/name,theme/name)
            home=root/"user"
            home.mkdir()
            env=dict(os.environ,HOME=str(home))
            digest=subprocess.check_output([theme/"bin/director-process-update"],env=env,cwd=root,text=True).strip()
            shutil.rmtree(theme)
            cli=home/".process/bin/process"
            def run(*args):
                return subprocess.run([cli,*args],cwd=root,env=env,text=True,capture_output=True)
            verified=run("verify")
            self.assertEqual(verified.returncode,0,verified.stderr)
            self.assertEqual(json.loads(verified.stdout)["release"],digest)
            project=root/"another project"
            subprocess.run(["git","init","-q",project],check=True)
            (project/".process").mkdir()
            (project/".process/project.json").write_text(json.dumps({"repository":{"slug":"test/sample","defaultBranch":"stable"}}))
            inspected=run("inspect","--project",project)
            self.assertEqual(inspected.returncode,0,inspected.stderr)
            self.assertEqual(json.loads(inspected.stdout)["branch"],"stable")
            (home/".process/guide/worker.md").write_text("changed")
            self.assertNotEqual(run("verify").returncode,0)

    def test_director_distributes_the_current_process_source_under_its_signed_manifest(self):
        source = Path(__file__).resolve().parents[2] / ".process"
        director = source.parent / "director"
        payload = director / ".process"
        raw = (payload / "release-manifest.json").read_bytes()
        event = json.dumps(dict(digest=hashlib.sha256(raw).hexdigest(), namespace="process-release"),
                           separators=(",", ":")).encode()
        subprocess.run(["ssh-keygen", "-Y", "verify", "-f", director / "process-release.allowed-signers",
                        "-I", "publisher", "-n", "herdr-process-event-v1", "-s", director / "process-release.sig"],
                       input=event, capture_output=True, check=True)
        manifest = json.loads(raw)["files"]
        paths = subprocess.check_output(["git", "ls-files", "-z", "--", ".process"], cwd=source.parent)
        tracked = {Path(os.fsdecode(path)).relative_to(".process").as_posix() for path in paths.split(b"\0") if path}
        self.assertEqual(set(manifest), tracked)
        for name, receipt in manifest.items():
            with self.subTest(file=name):
                self.assertEqual((source / name).read_bytes(), (payload / name).read_bytes())
                self.assertEqual(hashlib.sha256((payload / name).read_bytes()).hexdigest(), receipt["sha256"])
                self.assertEqual((source / name).stat().st_mode & 0o111, (payload / name).stat().st_mode & 0o111)

    def test_signed_install_migrates_managed_entry_and_repeats_in_place(self):
        source = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            director = root / "director"
            helper = director / "bin/director-process-update"
            helper.parent.mkdir(parents=True)
            shutil.copy2(source / "director/bin/director-process-update", helper)
            payload = director / ".process"
            files = {}
            for name, mode in (("runtime/update.py", 0o644), ("runtime/authority.py", 0o644), ("bin/process", 0o755)):
                dest = payload / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / ".process" / name, dest)
                dest.chmod(mode)
                files[name] = dict(mode=mode, sha256=hashlib.sha256(dest.read_bytes()).hexdigest())
            raw = json.dumps(dict(format=1, files=files)).encode()
            (payload / "release-manifest.json").write_bytes(raw)
            digest = hashlib.sha256(raw).hexdigest()
            key = root / "fixture-key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
            (director / "process-release.allowed-signers").write_text("publisher " + key.with_suffix(".pub").read_text())
            event = json.dumps(dict(digest=digest, namespace="process-release"), separators=(",", ":")).encode()
            signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "herdr-process-event-v1", "-f", key, "-"],
                                    input=event, capture_output=True, check=True)
            (director / "process-release.sig").write_bytes(signed.stdout)
            home = root / "home"
            machine = home / ".process"
            legacy = machine / "releases" / digest
            shutil.copytree(payload, legacy)
            (machine / "current").symlink_to(legacy.relative_to(machine))
            (machine / "bin").mkdir()
            entry = machine / "bin/process"
            entry.symlink_to("../current/bin/process")
            commands = root / "fixture-bin"
            commands.mkdir()
            for tool, expected in (("docker","ps"),("ps","-Aww")):
                stub = commands / tool
                stub.write_text(f'#!/bin/sh\n[ "$1" = "{expected}" ] || exit 2\n')
                stub.chmod(0o700)
            env = dict(os.environ, HOME=str(home), PATH=str(commands)+os.pathsep+os.environ["PATH"])
            for _ in range(2):
                result = subprocess.run([helper], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), digest)
                self.assertFalse(entry.is_symlink())
                self.assertEqual(entry.read_bytes(), (payload / "bin/process").read_bytes())
                self.assertFalse(os.path.lexists(machine / "current"))
                self.assertFalse((machine / "releases").exists())
            (payload / "bin/process").write_text("tampered")
            self.assertNotEqual(subprocess.run([helper], env=env,
                                               capture_output=True).returncode, 0)
            self.assertEqual(entry.read_bytes(), (source / ".process/bin/process").read_bytes())


if __name__ == "__main__":
    unittest.main()
