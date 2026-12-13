import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused, new_state
from kit.runtime.handoff import package, restore
from kit.runtime.handoff_transport import incoming, project_key, receive, restore_retirement
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.task_source import materialize_source
from kit.runtime.train_source import git


class HandoffTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.a=dict(project="o/r",machine="first",witness=str(self.root/"first"))
        self.b=dict(project="o/r",machine="second",witness=str(self.root/"second"),handoffPeers={"first":"first-host"})
        self.state=new_state("o/r")
        self.state["retirement"]=dict(owner=dict(machine="first"),successor="second")
        self.key=project_key("o/r")

    def test_retirement_transfers_project_evidence_and_excludes_credentials_and_answer_logs(self):
        sha=save_bytes(self.root/"first.plans",b"approved plan")
        (self.root/"first.plans"/"private-key").write_text("sample ignored credential")
        self.assertIsNone(package(self.b,self.state,"c"*40,"first"))
        record=package(self.a,self.state,"c"*40,"second")
        archive=self.root/"first.handoffs"/record["sha256"]
        with tarfile.open(archive) as tar:
            self.assertEqual(tar.getnames(),["plans/"+sha,"manifest.json"])
        home=self.root/"receiver"
        raw=archive.read_bytes()
        with self.assertRaises(Refused):
            receive(home,self.key,record["sha256"],len(raw),io.BytesIO(raw[:-1]))
        self.assertFalse(incoming(home,self.key,record["sha256"]).exists())
        def ssh(argv,**kwargs):
            self.assertEqual(argv[-2],"first-host")
            self.assertIn("StrictHostKeyChecking=yes",argv)
            self.assertIn(self.key,argv[-1])
            kwargs["stdout"].write(raw)
            return Mock(returncode=0)
        with patch("kit.runtime.handoff_transport.subprocess.run",side_effect=ssh) as connect:
            restore_retirement(self.b,self.state,record,home=home)
            restore_retirement(self.b,self.state,record,home=home)
            connect.assert_called_once()
        self.assertEqual(read_plan(self.root/"second.plans",sha),b"approved plan")
        with self.assertRaisesRegex(Refused,"successor"):
            restore(dict(self.b,machine="different"),self.state,record,archive)

    def test_restarted_local_director_restores_signed_archive_without_ssh(self):
        sha = save_bytes(self.root / "first.plans", b"approved plan")
        self.state["retirement"]["successor"] = "first"
        record = package(self.a, self.state, "c"*40, "first")
        (self.root / "first.plans" / sha).unlink()
        with patch("kit.runtime.handoff_transport.subprocess.run", side_effect=AssertionError("unexpected SSH")):
            restore_retirement(self.a, self.state, record, home=self.root)
        self.assertEqual(read_plan(self.root / "first.plans", sha), b"approved plan")

    def test_restore_refuses_a_tampered_or_incomplete_archive_and_leaves_evidence_intact(self):
        cases = (self._case_failed_proof_leaves_original_evidence_intact,
                 self._case_successor_requires_every_journaled_governor_ruling,
                 self._case_transfer_requires_both_the_owner_question_and_its_recorded_answer)
        for number, case in enumerate(cases):
            with self.subTest(case.__name__):
                if number:
                    self.setUp()  # each case starts from a fresh fixture
                case()

    def _case_failed_proof_leaves_original_evidence_intact(self):
        sha=save_bytes(self.root/"first.plans",b"original")
        record=package(self.a,self.state,"c"*40,"second")
        path=self.root/"first.handoffs"/record["sha256"]
        path.write_bytes(path.read_bytes()+b"changed")
        with self.assertRaisesRegex(Refused,"signed retirement"):
            restore(self.b,self.state,record,path)
        (self.root/"first.plans"/sha).write_bytes(b"changed")
        with self.assertRaisesRegex(Refused,"digest"):
            package(self.a,self.state,"c"*40,"second")
        self.assertFalse((self.root/"second.plans").exists())

    def test_cold_successor_receives_review_feedback_coaching_windows_and_repair_queue(self):
        def evidence(area, value):
            return save_bytes(self.root/("first."+area),value.encode())
        review = dict(stage="native-review", evidence=evidence("native-reviews","assigned plan"),
                      assessment=evidence("native-reviews","criterion one feedback"),
                      coachingSnapshots={"settle":evidence("coaching-evidence","worker counts")})
        window = dict(job="coaching", evidence=evidence("coaching-evidence","session inventory"))
        repair = dict(job="review-repair", receipt=evidence("repair-evidence","review threads"))
        self.state["actions"]["review"] = review
        self.state["jobs"] = {"yesterday":window,"repair":repair}
        record = package(self.a,self.state,"a"*40,"second")
        self.assertIsNotNone(record)
        window["assessment"] = evidence("coaching-evidence","verified coach report")
        finding = evidence("coaching-evidence","security correction")
        window["securityRechecks"] = [dict(id=finding+"/0")]
        with self.assertRaisesRegex(Refused,"handoff archive"):
            restore(self.b,self.state,record,self.root/"first.handoffs"/record["sha256"])
        record = package(self.a,self.state,"b"*40,"second")
        restore(self.b,self.state,record,self.root/"first.handoffs"/record["sha256"])
        for area, key, content in (("native-reviews",review["assessment"],"criterion one feedback"),
                                   ("coaching-evidence",review["coachingSnapshots"]["settle"],"worker counts"),
                                   ("coaching-evidence",window["assessment"],"verified coach report"),
                                   ("repair-evidence",repair["receipt"],"review threads")):
            self.assertEqual(read_plan(self.root/("second."+area),key),content.encode())
        self.assertEqual(read_plan(self.root/"second.coaching-evidence",finding),b"security correction")
        (self.root/"first.coaching-evidence"/finding).unlink()
        with self.assertRaisesRegex(Refused,"before retirement"):
            package(self.a,self.state,"b"*40,"second")
        evidence("coaching-evidence","security correction")
        (self.root/"first.native-reviews"/review["evidence"]).unlink()
        with self.assertRaisesRegex(Refused,"before retirement"):
            package(self.a,self.state,"b"*40,"second")

    def test_registered_source_survives_on_successor_after_original_ref_is_unavailable(self):
        repo=self.root/"repository"
        repo.mkdir()
        git(repo,"init","-qb","main","--template=")
        (repo/"task.txt").write_text("approved starting point")
        git(repo,"add","task.txt")
        git(repo,"-c","user.name=Fixture","-c","user.email=f@localhost","commit","-qm","source")
        source=dict(ref="refs/heads/main",revision=git(repo,"rev-parse","HEAD"))
        self.state["tasks"]={"7":dict(launchAdmission=dict(source=source))}
        self.a["remote"]=str(repo)
        self.b["remote"]=str(self.root/"unavailable")
        record=package(self.a,self.state,"c"*40,"second")
        restore(self.b,self.state,record,self.root/"first.handoffs"/record["sha256"])
        result=materialize_source(self.b,source)
        self.assertEqual(git(result["repository"],"show",result["revision"]+":task.txt"),"approved starting point")
        self.assertTrue(Path(result["repository"]).is_relative_to(self.root/"second.source-cache"))

    def test_retirement_refuses_to_fence_the_owner_when_an_active_approved_plan_is_missing(self):
        self.state["tasks"]={"7":dict(approvedPlan="a"*64)}
        with self.assertRaisesRegex(Refused,"before retirement"):
            package(self.a,self.state,"a"*40,"second")

    def _case_successor_requires_every_journaled_governor_ruling(self):
        save_bytes(self.root/"first.plans",b"original")
        record=package(self.a,self.state,"c"*40,"second")
        self.state["governorCases"]={"a"*64:"b"*64}
        self.state["actions"]["b"*64]=dict(evidence="f"*64)
        with self.assertRaisesRegex(Refused,"handoff archive"):
            restore(self.b,self.state,record,self.root/"first.handoffs"/record["sha256"])
        self.assertFalse((self.root/"second.plans").exists())

    def _case_transfer_requires_both_the_owner_question_and_its_recorded_answer(self):
        area=self.root/"first.alerts"
        details=save_bytes(area,b"Which option satisfies AC1?")
        question=dict(state="open",details=details)
        self.state["questions"]={"case":question}
        open_record=package(self.a,self.state,"c"*40,"second")
        question.update(state="answered",answer=save_bytes(area,b"Use the first option"))
        with self.assertRaisesRegex(Refused,"handoff archive"):
            restore(self.b,self.state,open_record,self.root/"first.handoffs"/open_record["sha256"])
        record=package(self.a,self.state,"d"*40,"second")
        restore(self.b,self.state,record,self.root/"first.handoffs"/record["sha256"])
        self.assertEqual(read_plan(self.root/"second.alerts",question["answer"]),b"Use the first option")
        (area/details).unlink()
        with self.assertRaisesRegex(Refused,"before retirement"):
            package(self.a,self.state,"d"*40,"second")

    def test_signed_governor_record_and_review_finding_survive_the_move(self):
        case="d"*64
        action="b"*64
        ruling=b"original signed ruling"
        self.a["governorEvidence"]=str(self.root/"first-governor")
        self.b["governorEvidence"]=str(self.root/"second-governor")
        self.a["checkoutRoot"]=str(self.root/"workers-a")
        self.b["checkoutRoot"]=str(self.root/"workers-b")
        from kit.runtime.worker_receipts import action_area
        gov=Path(self.a["governorEvidence"])
        gov.mkdir(mode=0o700)
        (gov/case).write_bytes(ruling)
        self.state["governorCases"]={case:action}
        sha=hashlib.sha256(b"review finding").hexdigest()
        self.state["actions"][action]=dict(evidence=hashlib.sha256(ruling).hexdigest(),finding=sha)
        area=action_area(self.a,action)
        area.mkdir(mode=0o700,parents=True)
        (area/("finding-"+sha)).write_bytes(b"review finding")
        record=package(self.a,self.state,"a"*40,"second")
        restore(self.b,self.state,record,self.root/"first.handoffs"/record["sha256"])
        self.assertEqual((Path(self.b["governorEvidence"])/case).read_bytes(),ruling)
        self.assertEqual((action_area(self.b,action)/("finding-"+sha)).read_bytes(),b"review finding")

    def test_successor_requires_the_signed_resolution_for_an_approved_revision(self):
        sha=save_bytes(Path(self.a["witness"]).with_suffix(".review-evidence"),b"independent resolution proof")
        self.state["actions"]["a"*64]=dict(stage="plan",assessment=sha)
        record=package(self.a,self.state,"a"*40,"second")
        restore(self.b,self.state,record,self.root/"first.handoffs"/record["sha256"])
        self.assertEqual((Path(self.b["witness"]).with_suffix(".review-evidence")/sha).read_bytes(),b"independent resolution proof")
        (Path(self.a["witness"]).with_suffix(".review-evidence")/sha).unlink()
        with self.assertRaisesRegex(Refused,"before retirement"):
            package(self.a,self.state,"a"*40,"second")
