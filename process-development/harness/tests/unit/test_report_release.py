import csv
import hashlib
import json
from pathlib import Path
import subprocess
import runpy
import sys
import tempfile
import unittest

SCRIPT=Path(__file__).resolve().parents[2]/"report-release.py"


class ScopeTests(unittest.TestCase):
    def test_routes_pinned_to_historical_blobs_do_not_point_to_changed_project_fixtures(self):
        source = SCRIPT.parent
        with (source / "register/migration.tsv").open() as stream:
            pinned = {row["source"]: row["blob"] for row in csv.DictReader(stream, delimiter="\t")}
        with (source / "register/caller-proofs.tsv").open() as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                target = row["installed target"]
                if not target.startswith("project-checkout/"):
                    continue
                name = target.removeprefix("project-checkout/")
                overlay = source / "integration/multipli" / name
                # The fixture settings.json only records the reviewed hook matchers (staging never copies it), and is
                # neutral about machine paths; test_claude_hooks binds its hooks to the project's pinned file.
                if overlay.is_file() and name != ".claude/settings.json":
                    data = overlay.read_bytes()
                    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
                    with self.subTest(caller=row["caller"], target=name):
                        self.assertEqual(blob, pinned[name], "bind the caller to its adopted project file")

    def test_production_workers_require_real_provider_evidence_from_the_governed_launch(self):
        check = runpy.run_path(str(SCRIPT))["provider_failures"]
        targets = {"development": {"harness":"claude","model":"example-model"},
                   "security": {"harness":"codex","model":"security-model"}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"receipt.json"
            digest, signature = "a"*64, "b"*64
            def evaluate():
                return check(path, digest, signature, targets)
            self.assertTrue(evaluate())
            rows = {stage:dict(**target, isolatedTool=True, authenticatedAnswer=True,
                               refusedHostFallback=True, governedLaunch=True)
                    for stage,target in targets.items()}
            record = dict(candidate=digest, verificationSha256=signature, stages=rows)
            def save():
                path.write_text(json.dumps(record))
            save()
            self.assertEqual(evaluate(), {})
            rows["security"]["model"]="different"
            save()
            self.assertIn("qualification/provider/security", evaluate())
            rows["security"]["model"]="security-model"
            rows["development"]["governedLaunch"]=False
            save()
            self.assertIn("qualification/provider/development", evaluate())
            record["candidate"]="c"*64
            save()
            self.assertIn("qualification/production-provider-readiness", evaluate())
    def test_migration_requires_the_pinned_source_contract_and_observed_case(self):
        coverage = runpy.run_path(str(SCRIPT))["migration_coverage"]
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            (source/"register").mkdir()
            path = source/"register/migration.tsv"
            header = "source revision\tsource\tblob\taction\tdestination\tunchanged client contract\trequired permission\tdurable state\tunit binding\trollback\n"
            line = "\t".join(("a"*40, "docs/history", "b"*40, "archive", "docs/history", "read original",
                              "read repository", "git blob", "archive-case", "restore prior blob"))+"\n"
            path.write_text(header+line)
            self.assertEqual(coverage(source,set()),{("a"*40,"docs/history")})
            self.assertEqual(coverage(source,{"archive-case"}),set())
            path.write_text(header+line.replace("restore prior blob","pending"))
            with self.assertRaisesRegex(ValueError,"incomplete migration contract"):
                coverage(source,{"archive-case"})
            path.write_text(header+line+line)
            with self.assertRaisesRegex(ValueError,"invalid migration source"):
                coverage(source,{"archive-case"})

    def test_caller_receipt_needs_the_candidate_entry_and_observed_behavior(self):
        coverage=runpy.run_path(str(SCRIPT))["caller_coverage"]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            register=root/"register"
            register.mkdir()
            (register/"callers.tsv").write_text("caller\ttarget\tproof\nhook\told\tpending\n")
            proof=register/"caller-proofs.tsv"
            line="hook\told\thook.sh\tredirect\tcase\n"
            proof.write_text("caller\tbaseline target\tinstalled target\tdisposition\tproof case\n"+line)
            missing={("hook","old")}
            self.assertEqual(coverage(root,{"case"}),missing)
            (root/"hook.sh").touch()
            self.assertEqual(coverage(root,set()),missing)
            self.assertEqual(coverage(root,{"case"}),set())
            with proof.open("a") as out:
                out.write(line)
            with self.assertRaisesRegex(ValueError,"duplicate"):
                coverage(root,set())
    def test_project_owned_route_requires_the_observed_staged_blob_for_its_exact_target(self):
        coverage = runpy.run_path(str(SCRIPT))["caller_coverage"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            register = root/"register"
            register.mkdir()
            blob = "a"*40
            (register/"callers.tsv").write_text("caller\ttarget\nselector\ttests/run.py\n")
            (register/"caller-proofs.tsv").write_text("caller\tbaseline target\tinstalled target\tdisposition\tproof case\n"
                +"selector\ttests/run.py\tproject-checkout/tests/run.py\tproject\tselection\n")
            (register/"migration.tsv").write_text("source\tblob\ntests/run.py\t"+blob+"\n")
            missing = {("selector","tests/run.py")}
            for receipts in ({},{"other":blob},{"tests/run.py":"b"*40}):
                self.assertEqual(coverage(root,{"selection"},receipts),missing)
            self.assertEqual(coverage(root,set(),{"tests/run.py":blob}),missing)
            self.assertEqual(coverage(root,{"selection"},{"tests/run.py":blob}),set())

    def test_runtime_files_need_manifest_membership_and_test_files_need_actual_sources(self):
        check=runpy.run_path(str(SCRIPT))["planned_files"]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ("register","kit","tests","packaging","integration"):
                (root/name).mkdir()
            register=root/"register/planned-files.tsv"
            register.write_text("planned file\tspecification lines\nK/tool\t1\nT/unit.py\t2\nO/hook\t3\n")
            (root/"packaging/bundle-files.json").write_text("[]")
            (root/"kit/tool").write_text("tool")
            (root/"tests/unit.py").write_text("test")
            self.assertEqual(check(root),{"K/tool":False,"T/unit.py":True,"O/hook":False})
            (root/"packaging/bundle-files.json").write_text('["tool"]')
            (root/"integration/hook").symlink_to(root/"kit/tool")
            self.assertEqual(check(root),{"K/tool":True,"T/unit.py":True,"O/hook":False})
    def test_supplied_success_cannot_replace_the_frozen_verification_records(self):
        check=runpy.run_path(str(SCRIPT))["qualification_failures"]
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/"development"
            source.mkdir()
            self.assertEqual(set(check(source,"a"*64)),{
                "qualification/executable-unit-evidence.json","qualification/distribution-executable-evidence.json",
                "qualification/criterion-evidence.json"})
    def test_portable_contract_requires_the_named_public_path_in_the_payload_and_manifest(self):
        check=runpy.run_path(str(SCRIPT))["portable_contracts"]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for directory in ("packaging","register","kit"):
                (root/directory).mkdir()
            (root/"register/portable-contracts.tsv").write_text(
                "destination\tblob\trevision\nentry\t"+"a"*40+"\t"+"b"*40+"\n")
            inventory=root/"packaging/bundle-files.json"
            inventory.write_text('["entry"]')
            self.assertEqual(check(root),{"entry":False})
            (root/"kit/entry").write_text("verified contents")
            self.assertEqual(check(root),{"entry":True})
            inventory.write_text("[]")
            self.assertEqual(check(root),{"entry":False})

    def test_criterion_evidence_requires_every_named_case_and_exact_written_contract(self):
        report=runpy.run_path(str(SCRIPT))
        root=SCRIPT.parent
        bindings=json.loads((root/"register/criterion-cases.json").read_bytes())
        key=next(iter(bindings))
        def measure(cases):
            return report["coverage"](root,"a"*64,"b"*64,set(cases))
        self.assertEqual(measure(bindings[key][:-1])["criteria"][key]["result"],"pending")
        result=measure(bindings[key])
        self.assertEqual(result["criteria"][key]["result"],"passed")
        self.assertEqual(result["total"],len(result["unmapped"])+result["bound"])
    def test_one_passing_check_cannot_approve_the_release_without_the_registered_criteria(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            digest = "a"*64
            required,observed = root/"required",root/"observed"
            required.write_text('{"example":"unit"}')
            observed.write_text(json.dumps({"example":dict(candidate=digest,kind="unit",result="passed",receipt="example")}))
            run = subprocess.run([sys.executable,"-IB",SCRIPT,digest,required,observed],capture_output=True,text=True)
            self.assertEqual(run.returncode,1)
            result = json.loads(run.stdout)
            self.assertFalse(result["approved"])
            self.assertIn("packaged-payload",result["failures"])
            self.assertTrue(any(key.startswith("criterion/2772/1/") for key in result["failures"]))


class ReleaseDecisionTests(unittest.TestCase):
    def test_all_required_observations_are_for_exact_release_and_environment(self):
        digest="a"*64
        with tempfile.TemporaryDirectory() as tmp:
            required=Path(tmp)/"required";observed=Path(tmp)/"actual"
            required.write_text('{"gate":"hosted"}')
            def run(obj):
                observed.write_text(json.dumps(obj))
                return subprocess.run([sys.executable,"-IB",SCRIPT,"--checks-only",digest,required,observed],text=True,capture_output=True)
            good={"candidate":digest,"kind":"hosted","result":"passed","receipt":"run-1"}
            self.assertEqual(run({"gate":good}).returncode,0)
            for update in [{"kind":"fixture"},{"candidate":"b"*64},{"result":"skipped"},{"receipt":""}]:
                result=run({"gate":dict(good,**update)})
                self.assertEqual(result.returncode,1);self.assertIn("gate",json.loads(result.stdout)["failures"])
            self.assertEqual(run({}).returncode,1)
            required.write_text("{}");self.assertEqual(run({}).returncode,2)
