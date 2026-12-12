import hashlib
import json
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest
from release_snapshot import entries, manifest, project_target_blobs, staged_project

SCRIPT = Path(__file__).resolve().parents[2] / "build-release.py"


class ReleaseTests(unittest.TestCase):
    def test_staging_uses_the_projects_own_claude_settings(self):
        source,repo = self.root/"source",self.root/"project"
        (source/"register").mkdir(parents=True)
        (source/"register/migration.tsv").write_text("source\taction\tblob\n")
        overlay = source/"integration/multipli/.claude"
        overlay.mkdir(parents=True)
        (overlay/"settings.json").write_text('{"agent":"reference"}\n')
        (overlay/"instructions.md").write_text("shared guidance")
        subprocess.run(["git","init","-q",repo],check=True)
        actual=repo/".claude/settings.json"
        actual.parent.mkdir()
        current=b'{ "agent": "owner", "env": {"PROJECT_ONLY": "fixture"} }\n'
        actual.write_bytes(current)
        git=["git","-C",repo,"-c","user.name=Fixture","-c","user.email=fixture@invalid"]
        subprocess.run([*git,"add","."],check=True)
        subprocess.run([*git,"commit","-qm","project settings"],check=True)
        with staged_project(source,repo,"HEAD") as checkout:
            self.assertEqual((checkout/".claude/settings.json").read_bytes(),current)
            self.assertEqual((checkout/".claude/instructions.md").read_text(),"shared guidance")
        self.assertEqual(actual.read_bytes(),current)
        revision = subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
        (source/"register/migration.tsv").write_text("source\taction\tsource revision\n"
                + "".join(f".claude/{name}\tproject\t{revision}\n" for name in ("settings.json","instructions.md","missing")))
        (source/"register/caller-proofs.tsv").write_text("installed target\n"
                + "".join(f"project-checkout/.claude/{name}\n" for name in ("settings.json","instructions.md","missing")))
        expected = {".claude/settings.json":subprocess.check_output([*git,"hash-object",actual],text=True).strip(),
                    ".claude/instructions.md":subprocess.check_output([*git,"hash-object",overlay/"instructions.md"],text=True).strip()}
        self.assertEqual(project_target_blobs(source,repo),expected)

    def test_staging_a_retirement_refuses_changed_history_and_preserves_the_source(self):
        source = self.root / "source"
        repo = self.root / "project"
        (source/"register").mkdir(parents=True)
        (source/"integration/multipli").mkdir(parents=True)
        subprocess.run(["git","init","-q",repo],check=True)
        path = repo/"old-command"
        path.write_text("original\n")
        git = ["git","-C",repo,"-c","user.name=Fixture","-c","user.email=fixture@invalid"]
        subprocess.run([*git,"add","."],check=True)
        subprocess.run([*git,"commit","-qm","pinned"],check=True)
        revision = subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
        blob = subprocess.check_output([*git,"rev-parse","HEAD:old-command"],text=True).strip()
        (source/"register/migration.tsv").write_text("source\taction\tblob\nold-command\tretire\t"+blob+"\n")
        (source/"integration/multipli/new-command").write_text("replacement\n")
        path.write_text("local change\n")
        with staged_project(source,repo,revision) as checkout:
            self.assertFalse((checkout/"old-command").exists())
            self.assertEqual((checkout/"new-command").read_text(),"replacement\n")
        self.assertEqual(path.read_text(),"local change\n")
        subprocess.run([*git,"commit","-qam","operator change"],check=True)
        with self.assertRaisesRegex(ValueError,"differs from audited source"), staged_project(source,repo,"HEAD"):
            self.fail("staged a changed retirement")
        self.assertEqual(path.read_text(),"local change\n")

    def test_qualification_command_selects_unit_receipt_and_requires_hosted_evidence(self):
        from qualify import GROUPS
        from distribution_evidence import verification_digest
        source=self.root/"development"
        source.mkdir()
        for name in ("qualify.py","release_snapshot.py","distribution_evidence.py","build-release.py","audit-executables.py"):
            shutil.copy2(SCRIPT.parent/name,source/name)
        shutil.copytree(self.kit,source/"kit")
        packaging=source/"packaging"
        packaging.mkdir()
        (source/"integration").mkdir()
        bootstrap=packaging/"process-bootstrap"
        bootstrap.write_text("#!/bin/sh\nexit 0\n")
        bootstrap.chmod(0o755)
        shutil.copyfile(self.bindings,packaging/"bundle-files.json")
        reports=self.root/"vetting/reports"
        reports.mkdir(parents=True)
        units=json.loads(self.tests.read_bytes())
        sig=verification_digest(source)
        units.update(verificationSha256=sig,integrationSha256=hashlib.sha256(manifest({})).hexdigest(),
                     bootstrapSha256=hashlib.sha256(bootstrap.read_bytes()).hexdigest())
        (reports/"executable-unit-evidence.json").write_text(json.dumps(units))
        dist=dict(payloadSha256=units["payloadSha256"],verificationSha256=sig,suites={k:["ok"] for k in GROUPS})
        (reports/"criterion-evidence.json").write_text(json.dumps(dict(candidate=units["payloadSha256"],verificationSha256=sig)))
        def package():
            (reports/"distribution-executable-evidence.json").write_text(json.dumps(dist))
            return subprocess.run([sys.executable,"-B",source/"qualify.py","--package"],capture_output=True,text=True)
        self.assertNotEqual(package().returncode,0)
        dist["suites"]["hosted"]=["hosted-ok"]
        result=package()
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stdout.strip(),units["payloadSha256"])
        self.assertTrue((self.root/"vetting/release"/units["payloadSha256"]/"entry").is_file())

    def test_rejects_distribution_inputs_that_changed_after_testing(self):
        integration = self.root/"integration"
        integration.mkdir()
        tool = integration/"mod.js"
        tool.write_text("export default {}")
        bootstrap = self.root/"packaging/process-bootstrap"
        bootstrap.parent.mkdir()
        bootstrap.write_text("#!/bin/sh\nexit 0\n")
        bootstrap.chmod(0o755)
        record = json.loads(self.tests.read_text())
        record.update(integrationSha256=hashlib.sha256(manifest(entries(integration))).hexdigest(),
                      bootstrapSha256=hashlib.sha256(bootstrap.read_bytes()).hexdigest())
        self.tests.write_text(json.dumps(record))
        self.assertEqual(self.run_build().returncode,0)
        tool.chmod(0o755)
        self.assertNotEqual(self.run_build().returncode,0)
        tool.chmod(0o644)
        bootstrap.chmod(0o644)
        self.assertNotEqual(self.run_build().returncode,0)
        bootstrap.chmod(0o755)
        bootstrap.write_text("#!/bin/sh\nexit 1\n")
        self.assertNotEqual(self.run_build().returncode,0)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.kit = self.root / "kit"
        self.kit.mkdir()
        self.bindings = self.root / "files.json"
        self.tests = self.root / "results.json"
        self.p = self.kit / "entry"
        self.p.write_text("#!/bin/sh\nexit 0\n")
        self.p.chmod(0o755)
        (self.kit / "policy").mkdir()
        (self.kit / "policy/executables.json").write_text('{"entry":["ok"]}')
        self.bindings.write_text('["entry","policy/executables.json"]')
        self.tests.write_text(
            json.dumps(
                {
                    "payloadSha256": hashlib.sha256(manifest(entries(self.kit))).hexdigest(),
                    "entry": {
                        "sha256": hashlib.sha256(self.p.read_bytes()).hexdigest(),
                        "passed": ["ok"],
                    }
                }
            )
        )

    def run_build(self):
        return subprocess.run(
            [
                sys.executable,
                "-IB",
                str(SCRIPT),
                str(self.kit),
                str(self.bindings),
                str(self.tests),
                str(self.root / "out"),
            ],
            text=True,
            capture_output=True,
        )

    def test_reproducible_digest_and_mode(self):
        a = self.run_build()
        self.assertEqual(a.returncode, 0, a.stderr)
        b = self.run_build()
        self.assertEqual(a.stdout, b.stdout)
        expected = json.loads((SCRIPT.parent/"tests/fixtures/releases.json").read_bytes())
        actual = self.root/"out"/a.stdout.strip()/"release-manifest.json"
        self.assertEqual(json.loads(actual.read_bytes()),expected)
        self.assertTrue(
            (self.root / "out" / a.stdout.strip() / "entry").stat().st_mode & 0o100
        )

    def test_undeclared_stale_outside_and_damaged_output_refused(self):
        unexpected = self.kit / "private"
        unexpected.write_text("unlisted")
        self.assertNotEqual(self.run_build().returncode, 0)
        unexpected.unlink()
        self.tests.write_text("{}")
        self.assertNotEqual(self.run_build().returncode, 0)
        self.bindings.write_text('["../files.json"]')
        self.assertNotEqual(self.run_build().returncode, 0)

    def test_detect_damaged_preexisting_release(self):
        a = self.run_build()
        self.assertEqual(a.returncode, 0)
        (self.root / "out" / a.stdout.strip() / "entry").write_text("damage")
        self.assertNotEqual(self.run_build().returncode, 0)

    def test_stale_non_executable_dependency_requires_new_evidence(self):
        rules = self.kit / "policy/executables.json"
        rules.write_text(rules.read_text() + "\n")
        failed = self.run_build()
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("differs from tested payload", failed.stderr)
