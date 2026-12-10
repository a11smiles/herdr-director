import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.guard_sessions import cleanup_candidates,reap_worker
from kit.runtime.worker_receipts import action_area
from test_effects import MemoryStore


class GuardSessionTests(unittest.TestCase):
    def test_cleanup_proves_image_labels_grant_and_terminal_before_stopping_the_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="m",checkoutRoot=tmp,workerImage="sha256:"+"e"*64)
            store=MemoryStore()
            owner=dict(machine="m",terminal="t1")
            receipt="a"*64
            ident="b"*64
            store.state.update(owner=owner,actions={receipt:dict(epoch=1,status="settled")})
            mount=dict(Source=str(action_area(cfg,receipt)/"grant"),Destination="/run/process-grant",RW=False)
            info=dict(Id=ident,Image=cfg["workerImage"],Config={"Labels":{"process.worker":receipt,"process.worker.project":"r"}},
                      State={"Running":True},Mounts=[mount])
            stopped=[]
            def docker(args,**kwargs):
                if args[1]=="ps":
                    output=(receipt+"\n"+"f"*64+"\n") if "--format" in args else ("" if stopped else ident+"\n")
                elif args[1]=="inspect":output=json.dumps([info])
                else:
                    self.assertEqual(args,["docker","stop","--time","5",ident])
                    self.assertEqual(store.state["workerCleanup"][receipt]["state"],"pending")
                    stopped.append(ident)
                    raise subprocess.TimeoutExpired(args,20)
                return subprocess.CompletedProcess(args,0,output)
            observed=dict(delivery="settled",herdr="finished")
            def cleanup():
                return reap_worker(cfg,store,owner,receipt,observe=lambda *args:observed,run=docker)
            self.assertEqual(cleanup_candidates(cfg,store.state,owner,docker),[receipt])
            with self.assertRaises(Refused):
                cleanup_candidates(cfg,store.state,dict(machine="other",terminal="t9"),docker)
            for obj,key,unsafe in ((info,"Image","other"),(mount,"Source",str(Path(tmp)/"foreign")),
                                   (mount,"RW",True),(info["Config"]["Labels"],"process.worker.project","another"),
                                   (observed,"herdr","live"),(observed,"delivery","acknowledged")):
                saved=obj[key]
                obj[key]=unsafe
                with self.assertRaises(Refused):cleanup()
                obj[key]=saved
            self.assertFalse(stopped)
            with self.assertRaises(subprocess.TimeoutExpired):cleanup()
            self.assertEqual(cleanup(),dict(container=ident,epoch=1,state="clear"))
            self.assertEqual(cleanup()["state"],"clear")
            self.assertEqual(stopped,[ident])
