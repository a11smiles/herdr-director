"""Exercise a real signed request, competing journal, per-worker acknowledgment and bounded review stop."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.authority import Authority,InvalidSignature
from kit.runtime.broker import Broker
from kit.runtime.dispatch import new_state,Refused
from kit.runtime.journal import Journal,SignedJournal


class SignedDeliveryTests(unittest.TestCase):
    def test_five_turns_stop_and_real_worker_ack_required(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            owner=root/"owner";worker=root/"worker";scope=root/"scope";trustfile=root/"trust";remote=root/"journal.git"
            for key in [owner,worker,scope]:
                subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(key)],check=True)
            trustfile.write_text("process-owner,process-journal "+owner.with_suffix(".pub").read_text()
                                 +"process-scope "+scope.with_suffix(".pub").read_text())
            authority=Authority(trustfile)
            subprocess.run(["git","init","--bare","-q",str(remote)],check=True)
            journal=SignedJournal(Journal(root/"cache",str(remote)),"p",authority,owner)
            state=new_state("p");state["epoch"]=1;journal.append(None,state)
            launches=[]
            def send(action):
                launches.append(action["id"])
                return "t"+str(action["ordinal"])
            broker=Broker("p",journal,authority,{"plan":send},clock=lambda:100)
            def submit(request,key):return broker.apply(request,authority.sign(request,key))
            scope_request = dict(schema=1,operation="register-task",project="p",issue=3016,
                                 epoch=1,criteria=["AC1"],evidence="a"*64,expires=110,history={"newTask":True})
            with self.assertRaises(InvalidSignature):submit(scope_request,owner)
            registered = submit(scope_request,scope)
            self.assertEqual(submit(scope_request,scope),registered)
            supplied = dict(scope_request, resources=dict(files=["src/one"],heavy=False,sql=True))
            with self.assertRaises(InvalidSignature):
                submit(supplied,owner)
            receipt = submit(supplied,scope)
            self.assertEqual(submit(supplied,scope),receipt)
            with self.assertRaises(Refused):
                submit(dict(supplied,resources=dict(files=[],heavy=False,sql=True)),scope)
            with self.assertRaises(Refused):submit(dict(scope_request,criteria=["AC2"]),scope)
            for i in range(5):
                req=dict(schema=1,project="p",issue=3016,epoch=1,stage="plan",target="plan",cause="round"+str(i),operation="dispatch",expires=110)
                launched=submit(req,owner)
                self.assertEqual(launched["status"],"launched")
                self.assertEqual(submit(req,owner)["id"],launched["id"])
                keyid=launched["id"]
                with trustfile.open("a") as f:f.write("worker-"+keyid+" "+worker.with_suffix(".pub").read_text())
                ack=dict(req,operation="ack",target=launched["terminal"],cause=keyid)
                with self.assertRaises(InvalidSignature):submit(ack,owner)
                submit(ack,worker)
                decision = dict(req,operation="settle",target="revision-required",cause=keyid)
                with self.assertRaises(InvalidSignature):submit(decision,owner)
                settled=submit(decision,worker)
                self.assertEqual(settled["disposition"],"exhausted" if i==4 else "revision-required")
            with self.assertRaises(Refused):submit(dict(req,cause="six"),owner)
            self.assertEqual(len(launches),5)
            self.assertEqual(journal.read()[1]["tasks"]["3016"]["stage"],"owner-decision")
            migrated = dict(scope_request, issue=1945,
                            history={"plan":dict(receipts=["one","two","three","four","four"],complete=True,
                                                 stopped=False,lastRejected=True)})
            submit(migrated, scope)
            with self.assertRaises(Refused):
                submit(dict(migrated,history={"newTask":True}),scope)
            req = dict(req, issue=1945, cause="different-session")
            last = submit(req,owner)
            self.assertEqual(last["ordinal"],5)
            with trustfile.open("a") as f:
                f.write("worker-"+last["id"]+" "+worker.with_suffix(".pub").read_text())
            submit(dict(req,operation="ack",target=last["terminal"],cause=last["id"]),worker)
            submit(dict(req,operation="settle",target="revision-required",cause=last["id"]),worker)
            with self.assertRaises(Refused):
                submit(dict(req,cause="fresh-plan-version"),owner)
            unknown = dict(migrated,issue=2794,history={})
            submit(unknown,scope)
            with self.assertRaises(Refused):
                submit(dict(req,issue=2794),owner)
            self.assertEqual(len(launches),6)
