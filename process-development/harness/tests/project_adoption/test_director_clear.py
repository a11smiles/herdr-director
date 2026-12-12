import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from kit.runtime.authority import canonical
from kit.runtime.broker import Broker
from kit.runtime.director_channel import DirectorChannel,mailbox,mount_mailbox
from kit.runtime.directions import record_direction
from kit.runtime.dispatch import acknowledge,record_launch,reserve
from kit.runtime.resume_sources import observe_tasks
from kit.runtime.task_create import complete_create
from test_matrix_tools import DEVELOPMENT
import test_native_review_permits as native


class ContextClearTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        native.ProtectedReviewTests.setUpClass()

    def test_1804_uninterrupted_and_cleared_directors_execute_one_dispatch_and_preserve_decisions(self):
        for point in ("uninterrupted","before-launch","after-launch"):
            with self.subTest(point=point):
                self.replay(point)

    def replay(self,point):
        fixture=native.ProtectedReviewTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        root=fixture.home.parent
        scripts=root/".process/scripts"
        legacy=scripts/"director-state.py"
        journal=root/"native-state.json"
        journal.write_text(json.dumps(dict(version=1,assignments=[],actions=[])))
        def old(op,*args):
            return subprocess.check_output([sys.executable,"-B",legacy,op,"--state",journal,*args],text=True)
        old("record","--phase","before","--id","worker-launch","--task","1804","--action","launch")
        self.assertIn("unfinished #1804 launch",old("resume","--alive","/usr/bin/true","--relaunch","/usr/bin/false"))
        before=json.loads(journal.read_bytes())["actions"][0]
        cfg=dict(fixture.director_config,automaticSources=True)
        store=fixture.store
        owner=dict(machine="fixture",terminal="t1")
        receipt="f"*64
        tip,state=store.read()
        state.update(owner=owner,directorLaunch=dict(owner,id=receipt,state="launched"))
        git=["git","-C",fixture.repo.main]
        head=subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
        source=dict(ref="refs/heads/main",revision=head)
        remote=root/"project.git"
        subprocess.run(["git","init","--bare","-q",remote],check=True)
        subprocess.run([*git,"push","-q",remote,"HEAD:refs/heads/main"],check=True)
        subprocess.run([*git,"config","remote.origin.url",str(remote)],check=True)
        cfg["remote"]=str(remote)
        key=hashlib.sha256(canonical([state["project"],state["epoch"],before["task"],"issue-team"])).hexdigest()
        action=state["actions"][key]=dict(id=key,epoch=state["epoch"],issue=before["task"],stage="issue-team",
                                          cause="issue-assignment",ordinal=1,status="reserved",transport="not-sent")
        qa=reserve(state,1805,"qa","existing",1)
        record_launch(state,qa["id"],1,"t2")
        acknowledge(state,qa["id"],1,"t2")
        for row in (action,qa):
            state.setdefault("tasks",{})[str(row["issue"])]=dict(stage=row["stage"],active=row["id"],source=source,
                                                               scope_evidence="a"*64,
                                                               criteria=["Deliver the issue within its written scope."])
        state["pendingTaskCreates"]={"50":dict(digest="c"*64,token="original",author=8)}
        state["nativeReviewPermits"]={"d"*64:dict(status="spent")}
        store.append(tip,state)
        record_direction(cfg,store,dict(source="Written owner decision",instruction="Hold Task 1806 development.",
                                        scope=dict(issue=1806,action="development"),supersedes=None,effect="hold-dispatch"))
        mount_mailbox(cfg,receipt,["docker","run","fixture"])
        area=mailbox(cfg,receipt)
        env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
        terminals={qa["id"]:"t2"}
        sent=[]
        def send(row):
            self.assertEqual(row["id"],action["id"])
            self.assertNotIn(row["id"],terminals)
            sent.append(row["id"])
            terminals[row["id"]]="t3"
            return "t3"
        if point=="after-launch":
            tip,state=store.read()
            state["actions"][action["id"]]["transport"]="send-claimed"
            store.append(tip,state)
            send(action)
        broker=Broker(cfg["project"],store,fixture.authority,{"development":send},machine="fixture",
                      capacity=lambda:(3,["t1",*terminals.values()]))
        binding=dict(root=fixture.repo.main,slug=cfg["project"],branch="main")
        def worker(key,*_):
            return dict(address=terminals[key],state="live") if key in terminals else None
        def inventory(*args,**kw):
            return observe_tasks(*args,**kw,status=lambda *_:"In Progress",pulls=lambda *_:dict(state="OPEN",pulls=[]),
                                 worker=worker)
        def created(*args):
            return complete_create(*args,observe=lambda *_:1810)
        with patch("kit.runtime.director_channel.find_director",return_value="t1"), \
             patch("kit.runtime.herdr.find_launch",side_effect=lambda key,*_:terminals.get(key)), \
             patch("kit.runtime.resume_sources.project_binding",return_value=binding), \
             patch("kit.runtime.resume_sources.observe_tasks",side_effect=inventory), \
             patch("kit.runtime.task_create.complete_create",side_effect=created):
            channels=[]
            try:
                for attempt in range(3):
                    if not channels or point!="uninterrupted":
                        channels.append(DirectorChannel(cfg,store,broker,fixture.authority,team_transport=send))
                    operation=["dispatch","1804"] if attempt==0 and point=="before-launch" else ["resume"]
                    with subprocess.Popen([DEVELOPMENT/"kit/bin/process-director",*operation],env=env,
                                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as cli:
                        try:
                            deadline=time.monotonic()+15
                            while cli.poll() is None and time.monotonic()<deadline:
                                channels[-1].process(area)
                                time.sleep(.02)
                            out,err=cli.communicate(timeout=1)
                        finally:
                            if cli.poll() is None:
                                cli.kill()
                    self.assertEqual(cli.returncode,0,err)
                    if operation[0]=="dispatch":
                        self.assertEqual(json.loads(out)["id"],action["id"])
                        self.assertFalse(store.read()[1]["pendingTaskCreates"])
                        continue
                    brief=json.loads(out)["brief"]
                    self.assertEqual(brief["sourceReadback"]["1805"]["next"],"observe-worker")
                    if attempt==0:
                        self.assertEqual(brief["creationReadback"]["50"]["issue"],1810)
            finally:
                for channel in channels:
                    channel.close()
        _,final=store.read()
        self.assertEqual(sent,[action["id"]])
        self.assertEqual(final["actions"][action["id"]]["terminal"],"t3")
        self.assertFalse(final.get("questions"))
        self.assertFalse(final["pendingTaskCreates"])
        self.assertEqual(final["nativeReviewPermits"]["d"*64]["status"],"spent")
        from kit.runtime.admission import LaunchHeld
        with self.assertRaises(LaunchHeld):
            reserve(final,1806,"development","another launch",1)
