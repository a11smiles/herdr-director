import json
from contextlib import nullcontext, redirect_stdout
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.assembly_service import AssemblyService, isolate_build_failure
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.assembly_publish import verify_drop_receipts
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore


class AssemblyServiceTests(unittest.TestCase):
    def test_unmeasured_build_cannot_trigger_bisection_or_drop_any_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            run = Mock()
            for checks in ([], [dict(exit=0)]):
                build = dict(passed=False, image="image", checks=checks)
                job = dict(build=save_bytes(storage,json.dumps(build).encode()))
                with self.subTest(checks=checks), self.assertRaisesRegex(Refused,"no measured build failure"):
                    isolate_build_failure({}, storage, job, "image", run=run)
            run.assert_not_called()

    def test_failed_member_is_reported_before_another_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(machine="host",worktree=tmp,witness=str(Path(tmp)/"journal"))
            storage=Path(tmp)/"journal.build-evidence"
            slot="o/r/train-build/2026-12-09T01:17:00+00:00"
            failed=dict(pr=7,head="a"*40,issue=17,message="failed hosted checks: verify")
            record=dict(head="b"*40,included=[failed])
            job=dict(job="train-build",state="reserved",next="report-member-failures",candidates=[failed],
                     failedMembers={"7":failed},assembly=save_bytes(storage,json.dumps(dict(record=record)).encode()))
            store=MemoryStore()
            store.state.update(project="o/r",owner=dict(machine="host"),jobs={slot:job})
            service=AssemblyService(cfg,store,lambda:True)
            entry=dict(pr=7,head=failed["head"])
            try:
                with patch("kit.runtime.assembly_service.project_binding",return_value=dict(slug="o/r")), \
                     patch("kit.runtime.promotion_rebuild.publish_drops",return_value=([entry],"confirmed")) as publish:
                    service.advance()
                    self.assertEqual(publish.call_args.args[3]["failedMembers"],{"7":failed})
                    saved=store.state["jobs"][slot]
                    self.assertEqual((saved["next"],saved["reportedMemberDrops"],saved["memberDropReceipts"]),
                                     ("assemble-train",[entry],["confirmed"]))
            finally:
                service.close()

    def test_bisection_reports_the_observed_build_count_and_the_correct_failing_log(self):
        command = ["build", "app"]
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            lines = [f"ERROR {i}" for i in range(12)] + [f"tail {i}" for i in range(35)]
            head_log = save_bytes(storage, "\n".join(lines).encode())
            report = dict(base="base", head="pr", image="image", passed=False,
                          checks=[dict(command=command, exit=1, log=head_log)])
            job = dict(build=save_bytes(storage, json.dumps(report).encode()))
            record = dict(base="base", head="pr", included=[dict(pr=7, issue=9, head="pr", added_by_run="run")])
            for base_passes in (True, False):
                with self.subTest(base_passes=base_passes):
                    base_log = save_bytes(storage, b"BASE ERROR")
                    run = Mock(return_value=dict(head="base", passed=base_passes,
                               checks=[dict(command=command, exit=int(not base_passes), log=base_log)]))
                    output = io.StringIO()
                    with patch("kit.runtime.assembly_service.stored_assembly", return_value=nullcontext(
                              (dict(root=tmp), dict(record=record, run="run")))), patch(
                              "kit.runtime.assembly_service.train_prefixes", return_value=["base", "pr"]), redirect_stdout(output):
                        result = isolate_build_failure({}, storage, job, "image", run=run)
                    evidence = json.loads(read_plan(storage, result["buildBisection"]))
                    self.assertEqual((evidence["builds"], evidence["maximumBuilds"]), (1, 1))
                    self.assertEqual(evidence["command"], command)
                    self.assertIn("1 of 1", output.getvalue())
                    self.assertEqual(run.call_args.kwargs["selected"], command)
                    if base_passes:
                        self.assertIn("7", result["buildDrops"])
                        self.assertEqual(evidence["errors"], lines[:10])
                        self.assertEqual(evidence["tail"], lines[-30:])
                    else:
                        self.assertNotIn("buildDrops", result)
                        self.assertIn("fails before this run's PRs", output.getvalue())
                        self.assertEqual(evidence["errors"], ["BASE ERROR"])

    def test_publication_verifies_each_dropped_pr_and_its_closing_issue(self):
        record = dict(dropped=[dict(pr=2,reason="build",run="now"),dict(pr=5,reason="conflict",run="past")])
        saved = dict(buildDrops={"2":dict(issue=17)})
        row = dict(pr=2,issue=17,reason="build",result="already done")
        verify_drop_receipts(record,"now",dict(dropped=[row]),saved)
        for rows in ([],[row,row],[dict(row,issue=18)],[dict(row,result="marker, other status")]):
            with self.subTest(rows=rows),self.assertRaises(Refused):
                verify_drop_receipts(record,"now",dict(dropped=rows),saved)

    def test_restart_runs_checks_on_saved_assembly_and_reuses_the_completed_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"))))
            cfg = dict(machine="host",worktree=tmp,witness=str(root/"witness"),workerImage="image")
            store = MemoryStore()
            slot = "o/r/train-build/2026-12-03T02:17:00+00:00"
            store.state.update(project="o/r",owner=dict(machine="host"),jobs={slot:dict(job="train-build",state="reserved",
                               candidates=[{"pr":2}])})
            record = dict(head="a"*40,base="b"*40,included=[dict(pr=2)])
            def write(binding,packet,at,image,bundle):
                bundle.write_bytes(b"fixture")
                return dict(record=record)
            capture = Mock(return_value=dict(prior=None,prs=[{"pr":2}]))
            assemble = Mock(side_effect=write)
            build = Mock(return_value=dict(project="o/r",head=record["head"],base=record["base"],image="image",passed=True))
            publish = Mock(return_value=dict(pr=29,head=record["head"]))
            metadata = Mock(return_value="verified")
            provenance = Mock(return_value=dict(head=record["head"],report={"exit":0,"manual":[]}))
            for _ in range(5):
                service = AssemblyService(cfg,store,lambda:True)
                try:
                    service.advance(capture=capture,assemble=assemble,build=build,publish=publish,metadata=metadata,
                                    provenance=provenance,member_checks=lambda *_:{})
                finally:
                    service.close()
            self.assertEqual(store.state["jobs"][slot]["result"],"verified-draft")
            metadata.assert_called_once()
            provenance.assert_called_once()
            self.assertEqual((capture.call_count,assemble.call_count,build.call_count,publish.call_count),(2,1,1,1))
