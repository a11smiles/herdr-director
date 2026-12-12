import copy
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import onboarding_security as security
from kit.runtime.dispatch import Refused,new_state
from kit.runtime.machine_capacity import reservations


def fresh_state(project):
    """A new dispatch state used as test setup (not the subject of the test)."""
    return new_state(project)


class Store:
    def __init__(self):
        self.state=new_state("org/project")
        self.version=0

    def read(self):
        return self.version,copy.deepcopy(self.state)

    def append(self,parent,state):
        assert parent==self.version
        self.state=copy.deepcopy(state)
        self.version+=1


class OnboardingSecurityTests(unittest.TestCase):
    def test_existing_task_review_binds_revisions_and_returns_signed_result_without_intake(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            def git(*args):
                return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-C",root,*args],text=True).strip()
            git("init","-qb","main")
            git("config","user.email","security@example.test")
            git("config","user.name","Fixture")
            (root/".process").mkdir()
            trusted=root/"allowed"
            trusted.write_text("process-journal ssh-ed25519 public\n")
            security.install_journal_anchor(root,trusted)
            git("add",".process")
            git("commit","-qm","installed")
            base=git("rev-parse","HEAD")
            git("switch","-qc","task")
            (root/"work").write_text("fixture\n")
            git("add","work")
            git("commit","-qm","task patch")
            head=git("rev-parse","HEAD")
            git("notes","--ref=agent","add","-m",'{"agent":{"model":"author"}}',head)
            remote=root/"remote.git"
            git("clone","-q","--bare","--no-local",str(root),str(remote))
            git("push","-q",str(remote),head+":refs/pull/7/head","refs/notes/agent")
            binding=dict(slug="org/project",root=str(root),branch="main",project={"prMetadata":{}})
            cfg=dict(project="org/project",worktree=str(root),allowedSigners=str(trusted),machine="fixture",
                     remote=str(remote),targets={"development":{"model":"author"},"security":{"model":"independent","harness":"codex"}},
                     witness=str(root/"journal-head"))
            body='Refs #42\n\n<!-- pr-metadata:\n{"agents":[{"model":"author"}]}\n-->'
            pull=dict(number=7,state="open",merged=False,body=body,base=dict(sha=base,ref="main",repo={"full_name":"org/project"}),
                      head=dict(sha=head,repo={"full_name":"org/project"}))
            task=dict(number=42,type={"name":"Task"},state="open",title="Do work",body="Named criterion")
            store=Store()
            def assess(_,source,packet,storage,evidence):
                self.assertEqual(packet["task"]["body"],task["body"])
                self.assertEqual((packet["base"],packet["head"]),(base,head))
                self.assertEqual(len(reservations(store.state,"fixture")),1)
                self.assertIn(b"fixture",security.read_plan(storage,packet["patch"]["sha256"]))
                return dict(issue=42,pr=7,head=head,evidence=evidence,findings=[],verdict="pass")
            def dispatch():
                return security.review(cfg,store,7,head,issue=42,expected_base=base)
            normal_target, normal_scope = security.target, security.task_scope
            tip={"object":{"sha":base}}
            with (patch.object(security,"project_binding",return_value=binding),
                  patch.object(security,"registered_remote",return_value=str(remote)),
                  patch.object(security,"target",side_effect=lambda b,p,h,**opts:normal_target(b,p,h,
                                    lambda args:tip if "/git/ref/" in args[-1] else pull,**opts)),
                  patch.object(security,"task_scope",side_effect=lambda b,i,t:normal_scope(b,i,t,lambda _:task)),
                  patch.object(security,"assess",side_effect=assess) as worker,
                  patch.object(security,"publish_security",return_value=88) as publish):
                receipt=dispatch()
                self.assertEqual((receipt["issue"],receipt["head"],receipt["base"]),(42,head,base))
                metadata=runpy.run_path(str(Path(__file__).resolve().parents[2]/"kit/scripts/pr-metadata.py"))
                def accepted(state, current_base=base, description=body):
                    return metadata["recorded_security_review"](state,{"number":7,"body":description,
                        "baseRefOid":base,"baseRef":{"target":{"oid":current_base}}},head,
                        {"databaseId":88},{"assessor":receipt["assessor"],"verdict":"pass"},lambda _:task)
                self.assertTrue(accepted(store.state))
                self.assertFalse(accepted(store.state,"a"*40))
                self.assertFalse(accepted(store.state,description="Refs #43"))
                mismatched=copy.deepcopy(store.state)
                mismatched["jobs"][next(iter(mismatched["jobs"]))]["securityReview"]["issue"]=43
                self.assertFalse(accepted(mismatched))
                self.assertEqual(dispatch(),receipt)
                tip["object"]["sha"]="a"*40
                with self.assertRaises(Refused):
                    dispatch()
                tip["object"]["sha"]=base
                task["body"]="Changed criterion"
                self.assertFalse(accepted(store.state))
                worker.assert_called_once()
                publish.assert_called_once()
                self.assertNotEqual(dispatch()["action"],receipt["action"])
                self.assertEqual(worker.call_count,2)
                [attempt]=store.state["taskPRReviewAttempts"]
                self.assertEqual(attempt,"org/project/task-pr-security/42")
            self.assertFalse(reservations(store.state,"fixture"))
            self.assertIsNone(store.state["owner"])
            self.assertFalse(store.state.get("tasks"))

    def test_operator_command_sends_only_the_named_task_and_revisions(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from kit.runtime import cli
        head, base = "a"*40, "b"*40
        with (patch.object(cli,"project_binding",return_value={"slug":"org/project"}),
              patch.object(cli,"broker_request",return_value={"review":88}) as broker,
              redirect_stdout(StringIO()) as output):
            self.assertEqual(cli.main(["review-task-pr","--project",".","--issue","42","--pr","7",
                                       "--head",head,"--base",base]),0)
        broker.assert_called_once_with("org/project","review-task-pr",
            flags=["--issue","42","--pr","7","--head",head,"--base",base],timeout=2400)
        self.assertEqual(json.loads(output.getvalue()),{"review":88})

    def test_task_must_be_explicitly_referenced_and_budget_survives_head_changes(self):
        task=dict(number=42,type={"name":"Task"},state="open",title="Existing",body="criterion")
        for text in ("#421","elsewhere/project#42","<!-- pr-metadata: #42 -->"):
            with self.subTest(text=text),self.assertRaises(Refused):
                security.task_scope({"slug":"org/project"},42,text,lambda _:task)
        self.assertEqual(security.task_scope({"slug":"org/project"},42,"Refs org/project#42",lambda _:task)["number"],42)
        self.assertEqual(security.task_scope({"slug":"org/project"},42,
            "<!-- pr-metadata:\n{}\n-->\nRefs #42",lambda _:task)["number"],42)
        state=new_state("org/project")
        for i in range(5):
            security.book(state,str(i),"machine","taskPRReviewAttempts","task-pr-security/42")
            state["taskPRReviewAttempts"]["task-pr-security/42"]["running"]=False
        with self.assertRaisesRegex(Refused,"five-turn"):
            security.book(state,"changed-head","machine","taskPRReviewAttempts","task-pr-security/42")

    def test_ownerless_review_validates_anchor_publishes_once_and_does_not_start_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-C",root,*args],text=True).strip()
            git("init","-q","-b","main")
            git("config","user.email","owner@example.test")
            git("config","user.name","Owner")
            git("commit","-q","--allow-empty","-m","base")
            base=git("rev-parse","HEAD")
            git("switch","-qc","onboard")
            folder=root/".process"; folder.mkdir()
            (folder/"project.json").write_text(json.dumps({"repository":{"slug":"org/project"}}))
            allowed=root/"allowed";allowed.write_text("process-journal ssh-ed25519 public\n")
            security.install_journal_anchor(root,allowed)
            git("add",".process");git("commit","-qm","onboard")
            head=git("rev-parse","HEAD")
            git("update-ref","refs/pull/7/head",head)
            # The review clone must fetch PR refs advertised only by its origin.
            repo=root/"remote.git"; git("clone","-q","--bare","--no-local",str(root),str(repo))
            subprocess.run(["git","-C",repo,"update-ref","refs/pull/7/head",head],check=True)
            git("notes","--ref=agent","add","-m",'{"agent":{"model":"author"}}',head)
            git("push","-q",str(repo),"refs/notes/agent")
            git("remote","add","origin",str(repo))
            binding=dict(slug="org/project",root=str(root),branch="main",project={"prMetadata":{}})
            cfg=dict(project="org/project",worktree=str(root),remote=str(repo),allowedSigners=str(allowed),machine="host",
                     targets={"development":{"model":"author"},"security":{"model":"reviewer","harness":"codex"}},
                     witness=str(root/"witness"))
            store=Store()
            pull=dict(base={"sha":base, "ref":"main"},body='<!-- pr-metadata:\n{"agents":[{"model":"author"}]}\n-->')
            def report(cfg, source, packet, storage, evidence):
                self.assertEqual(head,packet["patch"]["head"])
                self.assertTrue(reservations(store.state,"host"))
                return dict(issue=None,pr=7,head=head,evidence=evidence,findings=[],verdict="pass")
            with (patch.object(security,"project_binding",return_value=binding),
                  patch.object(security,"target",return_value=pull),
                  patch.object(security,"assess",side_effect=report) as assess,
                  patch.object(security,"publish_security",side_effect=[Refused("unavailable"),72]) as publish):
                with patch.object(security,"assess",side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    security.review(cfg,store,7,head)
                self.assertEqual({},reservations(store.state,"host"))
                with self.assertRaisesRegex(Refused,"unavailable"):
                    security.review(cfg,store,7,head)
                receipt=security.review(cfg,store,7,head)
                self.assertEqual(receipt,security.review(cfg,store,7,head))
                policy=binding["project"]["prMetadata"].setdefault("security",{})
                policy["blockAtLevel"]="R2"
                with self.assertRaisesRegex(Refused,"policy changed"):
                    security.review(cfg,store,7,head)
                policy["blockAtLevel"]="R3"
                policy["intermediateModel"]="replacement"
                with self.assertRaisesRegex(Refused,"registered independent"):
                    security.review(cfg,store,7,head)
            self.assertEqual(1,assess.call_count)
            self.assertEqual(2,publish.call_count)
            self.assertEqual(72,receipt["review"])
            self.assertEqual((receipt["base"],store.state["actions"][receipt["action"]]["reviewBase"]),(base,base))
            self.assertEqual({},reservations(store.state,"host"))
            self.assertIsNone(store.state["owner"])
            self.assertNotIn("tasks",store.state)

    def test_grant_access_for_unprivileged_reviewer_with_private_host_umask(self):
        with tempfile.TemporaryDirectory() as tmp:
            grant=Path(tmp)/"grant"
            out=Path(tmp)/"out"
            previous=os.umask(0o077)
            try:
                security.prepare_grant(grant,out,{"packet.json":b"{}"})
            finally:
                os.umask(previous)
            for path,mode in ((grant,0o755),(out,0o755),(grant/"packet.json",0o444),(out/"assessment.json",0o666)):
                self.assertEqual(mode,path.stat().st_mode & 0o777)

    def test_rejects_changed_head_foreign_source_and_wrong_base(self):
        binding=dict(slug="org/project",branch="main")
        base={"ref":"main","repo":{"full_name":binding["slug"]}}
        head={"sha":"a"*40,"repo":base["repo"]}
        pull=dict(number=7,state="open",merged=False,base=base,head=head)
        self.assertEqual(pull,security.target(binding,7,head["sha"],lambda _:pull))
        for changed in ({"sha":"b"*40},{"repo":{"full_name":"other/project"}}):
            with self.assertRaises(Refused):
                security.target(binding,7,head["sha"],lambda _:dict(pull,head={**head,**changed}))
        with self.assertRaises(Refused):
            security.target(binding,7,head["sha"],lambda _:dict(pull,base={**base,"ref":"other"}))

    def test_broker_limits_attempts_and_refuses_another_machine(self):
        prior = fresh_state("org/project")
        prior["onboardingReviewAttempts"] = {}
        for index in range(3):
            key = str(index) * 64
            prior["actions"][key] = {"slot": "onboarding/7/" + str(index) * 40}
            prior["onboardingReviewAttempts"][key] = {"machine": "one", "turns": 1, "running": False}
        for expected in (4,5):
            security.book(prior,"new-head-"+str(expected),"one",budget_key="onboarding/7")
            self.assertEqual(prior["onboardingReviewAttempts"]["onboarding/7"]["turns"],expected)
            prior["onboardingReviewAttempts"]["onboarding/7"]["running"]=False
        with self.assertRaisesRegex(Refused,"five-turn"):
            security.book(prior,"different-base","one",budget_key="onboarding/7")
        state=fresh_state("org/project")
        security.book(state,"key","one")
        with self.assertRaisesRegex(Refused,"another machine"):
            security.book(state,"key","two")
        for _ in range(4):
            security.book(state,"key","one")
        with self.assertRaisesRegex(Refused,"five-turn"):
            security.book(state,"key","one")

    def test_anchor_accepts_a_different_key_comment_but_preserves_key_constraints(self):
        key="process-journal ssh-ed25519 YWJj"
        self.assertEqual(security.signer_rules(key),security.signer_rules(key+" operator label"))
        self.assertNotEqual(security.signer_rules(key),security.signer_rules(key.replace("YWJj","Y2Jh")))
        self.assertNotEqual(security.signer_rules(key),security.signer_rules(key.replace(" ssh-", ' namespaces="other" ssh-')))
