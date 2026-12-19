from pathlib import Path
import hashlib
import fcntl
import json
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from kit.runtime.update import export_worker_payload, install, verify_current


class Trust:
    def verify(self, event, sig, principal):
        if sig != event["digest"] or principal != "publisher":
            raise ValueError("bad signature")


class UpdateTests(unittest.TestCase):
    def test_relative_script_keeps_its_release_until_the_reader_exits(self):
        from kit.runtime.update import require_legacy_drain
        release = self.user/"releases"/self.digest
        scripts = release/"scripts"
        scripts.mkdir(parents=True)
        (scripts/"qa-matrix.py").write_text("print('ready',flush=True)\ninput()\n")
        with patch("subprocess.check_output", return_value=""):
            with subprocess.Popen([sys.executable, "-I", "-B", "scripts/qa-matrix.py"], cwd=release,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
                try:
                    self.assertEqual(proc.stdout.readline().strip(), "ready")
                    with self.assertRaisesRegex(ValueError, "drain"):
                        require_legacy_drain(release.parent)
                finally:
                    proc.communicate("\n", timeout=10)
            require_legacy_drain(release.parent)

    def test_legacy_script_or_adapter_with_interpreter_options_delays_removal(self):
        from kit.runtime.update import require_legacy_drain
        release = self.user/"releases"/self.digest
        release.mkdir(parents=True)
        (self.user/"current").symlink_to(release)
        for prefix, name in ((self.user/"current","scripts/qa-matrix.py"),
                             (release,"adapters/codex/review.py")):
            program = prefix/name
            program.parent.mkdir(parents=True)
            program.write_text("print('ready',flush=True)\ninput()\n")
            with subprocess.Popen([sys.executable,"-I","-B","-X","utf8",program],
                                  stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as proc:
                try:
                    self.assertEqual(proc.stdout.readline().strip(),"ready")
                    with patch("subprocess.check_output",return_value=""), self.assertRaisesRegex(ValueError,"drain"):
                        require_legacy_drain(release.parent)
                finally:
                    proc.communicate("\n",timeout=10)

    def test_compatibility_entry_releases_its_snapshot_after_an_error_exit(self):
        kit = Path(__file__).resolve().parents[2]/"kit"
        self.user = self.root/"home/.process"
        self.user.parent.mkdir()
        (self.payload/"a").unlink()
        shutil.copytree(kit/"runtime",self.payload/"runtime",ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("bin/process","scripts/director-state.py"):
            target = self.payload/name
            target.parent.mkdir()
            shutil.copy2(kit/name,target)
        (self.payload/"scripts/director-state.py").write_text("raise SystemExit(23)\n")
        files = {str(p.relative_to(self.payload)):dict(mode=p.stat().st_mode & 0o777,
                 sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in self.payload.rglob("*")
                 if p.is_file() and p.name!="release-manifest.json"}
        raw = json.dumps(dict(format=1,files=files)).encode()
        (self.payload/"release-manifest.json").write_bytes(raw)
        self.digest = hashlib.sha256(raw).hexdigest()
        self.apply()
        env = dict(os.environ,HOME=str(self.user.parent),TMPDIR=str(self.root))
        run = subprocess.run([self.user/"bin/process","entry","director-state.py"],env=env,capture_output=True)
        self.assertEqual(run.returncode,23,run.stderr)
        self.assertEqual(list((self.user/"state/snapshots").iterdir()),[])
        self.assertEqual(list(self.root.glob("herdr-runtime-*")),[])

    def test_worker_export_holds_the_install_lock_until_its_copy_is_verified(self):
        self.apply()
        def inspect(root, destination):
            with (root/".update.lock").open("r+b") as writer, self.assertRaises(BlockingIOError):
                fcntl.flock(writer,fcntl.LOCK_EX | fcntl.LOCK_NB)
            return destination
        target = self.root/"worker"
        with patch("kit.runtime.update._export_worker_payload",side_effect=inspect):
            self.assertEqual(export_worker_payload(self.user,target),target)
        with (self.user/".update.lock").open("r+b") as writer:
            fcntl.flock(writer,fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_running_entry_reads_one_release_across_an_update(self):
        kit = Path(__file__).resolve().parents[2]/"kit"
        self.user = self.root/"home/.process"
        self.user.parent.mkdir()
        (self.payload/"a").unlink()
        for name in ("runtime/__init__.py","runtime/update.py","bin/process"):
            target = self.payload/name
            target.parent.mkdir(exist_ok=True)
            shutil.copy2(kit/name,target)
        (self.payload/"runtime/cli.py").write_text(
            "def main():\n    from .first import value\n    print(value, flush=True)\n"
            "    input()\n    from .second import value\n    print(value)\n")
        def publish(version):
            for name in ("first","second"):
                (self.payload/"runtime"/(name+".py")).write_text(f"value={version!r}\n")
            files = {str(p.relative_to(self.payload)):dict(mode=p.stat().st_mode & 0o777,
                     sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in self.payload.rglob("*")
                     if p.is_file() and p.name!="release-manifest.json"}
            raw = json.dumps(dict(format=1,files=files)).encode()
            (self.payload/"release-manifest.json").write_bytes(raw)
            self.digest = hashlib.sha256(raw).hexdigest()
            self.apply()
        publish("first release")
        env = dict(os.environ,HOME=str(self.user.parent),PYTHONDONTWRITEBYTECODE="1")
        entry = self.user/"bin/process"
        with subprocess.Popen([entry],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,env=env) as live:
            try:
                self.assertEqual(live.stdout.readline().strip(), "first release")
                publish("second release")
                output,_ = live.communicate("\n",timeout=10)
                self.assertEqual((live.returncode,output.strip()),(0,"first release"))
            finally:
                if live.poll() is None:
                    live.kill()
        result = subprocess.run([entry],input="\n",text=True,capture_output=True,env=env,timeout=10)
        self.assertEqual((result.returncode,result.stdout.splitlines()),(0,["second release"]*2),result.stderr)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.payload = self.root / "payload"
        self.payload.mkdir()
        p = self.payload / "a"
        p.write_text("v1")
        p.chmod(0o644)
        raw = json.dumps(
            {
                "format": 1,
                "files": {
                    "a": {"mode": 0o644, "sha256": hashlib.sha256(b"v1").hexdigest()}
                },
            }
        ).encode()
        (self.payload / "release-manifest.json").write_bytes(raw)
        self.digest = hashlib.sha256(raw).hexdigest()
        self.user = self.root / "user"

    def apply(self, sig=None):
        return install(
            self.payload, self.user, sig or self.digest, Trust(), "publisher"
        )

    def test_idempotent_and_does_not_overwrite_project_state(self):
        self.assertEqual(self.apply(), self.digest)
        (self.user / "state").mkdir()
        (self.user / "state/spent").write_text("5")
        self.assertEqual(self.apply(), self.digest)
        self.assertEqual((self.user / "a").read_text(), "v1")
        self.assertFalse((self.user / "current").is_symlink())
        self.assertFalse((self.user / "releases").exists())
        self.assertEqual((self.user / "state/spent").read_text(), "5")

    def test_invalid_release_keeps_active_version(self):
        self.apply()
        (self.payload / "a").write_text("broken")
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual((self.user / "a").read_text(), "v1")

    def test_signed_update_repairs_missing_and_damaged_managed_files(self):
        self.apply()
        path = self.user/"a"
        for missing, upgrade in ((False,False),(True,False),(True,True)):
            with self.subTest(missing=missing,upgrade=upgrade):
                if missing:
                    path.unlink()
                else:
                    path.write_text("damaged")
                if upgrade:
                    self.prepare_replacement()
                self.apply()
                self.assertEqual(path.read_bytes(),(self.payload/"a").read_bytes())

    def test_untrusted_previous_manifest_cannot_claim_project_state(self):
        self.apply()
        data = self.user/"state.json"
        data.write_text("keep")
        manifest = self.user/"release-manifest.json"
        previous = json.loads(manifest.read_bytes())
        previous["files"]["state.json"] = dict(mode=0o644,sha256=hashlib.sha256(b"keep").hexdigest())
        manifest.write_text(json.dumps(previous))
        with self.assertRaises((ValueError,FileNotFoundError)):
            self.apply()
        self.assertEqual(data.read_text(),"keep")

    def test_legacy_install_waits_for_containers_bound_to_its_release(self):
        release = self.user/"releases"/self.digest
        shutil.copytree(self.payload,release)
        (self.user/"current").symlink_to(release)
        (self.user/"bin").mkdir()
        (self.user/"bin/process").symlink_to("../current/bin/process")
        container = "a"*64
        inspected = [{"Mounts":[{"Type":"bind","Source":str(release),"Destination":"/process"}]}]
        with patch("subprocess.check_output",side_effect=[container,json.dumps(inspected)]):
            with self.assertRaisesRegex(ValueError,"drain"):
                self.apply()
        self.assertTrue((release/"a").is_file())
        self.assertTrue((self.user/"current").is_symlink())
        with patch("subprocess.check_output",return_value=""):
            self.apply()
        self.assertFalse(release.exists())

    def test_legacy_install_waits_for_a_host_broker_with_no_containers(self):
        broker = self.payload/"bin/process-broker"
        broker.parent.mkdir()
        broker.write_text("print('ready',flush=True)\ninput()\n")
        manifest = self.payload/"release-manifest.json"
        content = json.loads(manifest.read_bytes())
        content["files"]["bin/process-broker"] = dict(mode=0o644,sha256=hashlib.sha256(broker.read_bytes()).hexdigest())
        manifest.write_text(json.dumps(content))
        self.digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        release = self.user/"releases"/self.digest
        shutil.copytree(self.payload,release)
        (self.user/"current").symlink_to(release)
        (self.user/"bin").mkdir()
        (self.user/"bin/process").symlink_to("../current/bin/process")
        with subprocess.Popen([sys.executable,"-IB",self.user/"current/bin/process-broker","serve"],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as live:
            try:
                self.assertEqual(live.stdout.readline().strip(),"ready")
                with patch("subprocess.check_output",return_value=""), self.assertRaisesRegex(ValueError,"drain"):
                    self.apply()
                self.assertTrue(release.exists())
            finally:
                live.communicate("\n",timeout=10)
        with patch("subprocess.check_output",return_value=""):
            self.apply()
        self.assertFalse(release.exists())

    def prepare_replacement(self):
        (self.payload / "a").write_text("v2")
        manifest = self.payload / "release-manifest.json"
        data = json.loads(manifest.read_bytes())
        data["files"]["a"]["sha256"] = hashlib.sha256(b"v2").hexdigest()
        manifest.write_text(json.dumps(data))
        self.digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    def kill_after_replacing(self, target_path):
        replace = os.replace

        def interrupt(source, target):
            replace(source, target)
            if Path(target) == target_path:
                os.kill(os.getpid(), signal.SIGKILL)

        pid = os.fork()
        if not pid:
            try:
                with patch("kit.runtime.update.os.replace", side_effect=interrupt):
                    self.apply()
            finally:
                os._exit(1)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)

    def test_update_recovers_after_installer_is_killed_mid_replacement(self):
        self.apply()
        private = self.user / "project-state"
        private.write_text("keep")
        self.prepare_replacement()
        self.kill_after_replacing(self.user.resolve() / "a")
        self.kill_after_replacing(self.user.resolve() / "a")
        self.assertEqual(self.apply(), self.digest)
        self.assertEqual((self.user / "a").read_text(), "v2")
        self.assertEqual(private.read_text(), "keep")

    def test_first_install_recovers_after_file_publication(self):
        self.kill_after_replacing(self.user.resolve() / "a")
        self.assertEqual(self.apply(), self.digest)
        self.assertFalse((self.user / ".update-transaction").exists())

    def test_committed_update_recovers_after_manifest_publication(self):
        self.apply()
        self.prepare_replacement()
        self.kill_after_replacing(self.user.resolve() / "release-manifest.json")
        self.assertEqual(self.apply(), self.digest)
        self.assertFalse((self.user / ".update-transaction").exists())

    def test_verify_uses_installed_publisher_receipt_and_detects_tampering(self):
        install(self.payload,self.user,self.digest,Trust(),"publisher",publisher_keys=b"fixture signer")
        def trusted(path):
            self.assertEqual(path.read_bytes(),b"fixture signer")
            return Trust()
        self.assertEqual(verify_current(self.user,trusted)["release"],self.digest)
        receipt = self.user/"publisher-receipts"/(self.digest+".sig")
        receipt.write_text("invalid")
        with self.assertRaisesRegex(ValueError,"bad signature"):
            verify_current(self.user,trusted)

    def test_bad_signature_and_escape(self):
        with self.assertRaises(ValueError):
            self.apply("bad")
        (self.payload / "outside").symlink_to(self.root)
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse((self.user / "current").exists())
