import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import onboarding_security as security
from kit.runtime.dispatch import Refused,new_state
from kit.runtime.machine_capacity import reservations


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
            binding=dict(slug="org/project",root=str(root),branch="main",project={"prMetadata":{"security":{"blockAtLevel":"R3"}}})
            cfg=dict(project="org/project",worktree=str(root),allowedSigners=str(allowed),machine="host",
                     targets={"development":{"model":"author"},"security":{"model":"reviewer","harness":"codex"}},
                     witness=str(root/"witness"))
            store=Store()
            pull=dict(base={"sha":base},body='<!-- pr-metadata:\n{"agents":[{"model":"author"}]}\n-->')
            def report(cfg, source, packet, storage, evidence):
                self.assertEqual(head,packet["patch"]["head"])
                self.assertTrue(reservations(store.state,"host"))
                return dict(issue=None,pr=7,head=head,evidence=evidence,findings=[],verdict="pass")
            with (patch.object(security,"project_binding",return_value=binding),
                  patch.object(security,"registered_remote",return_value=str(repo)),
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
                policy=binding["project"]["prMetadata"]["security"]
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
        state=new_state("org/project")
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
