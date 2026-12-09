"""Race two broker processes with separate signed project repositories on one host."""
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from kit.runtime.authority import Authority
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.broker import Broker
from kit.runtime.dispatch import Refused,acknowledge
from kit.runtime.machine_capacity import MachineJournal
from kit.runtime.workflow import begin_task,finish_stage


class MachineAdmissionTests(unittest.TestCase):
    def test_manual_resume_and_refill_compete_for_slot_five_and_loser_stays_eligible(self):
        from kit.runtime.director_channel import DirectorChannel
        from kit.runtime.refill import refill
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            # Replay the two legal reads before either caller records its reservation.
            fixture=Path(__file__).resolve().parents[1]/"fixtures/admission/reserve.py.txt"
            self.assertEqual(hashlib.sha256(fixture.read_bytes()).hexdigest(),
                             "cb315cd4c010e62bbe4a57ac19cc2c6d9ef8dd35eba41962deac3db6cc832a4f")
            legacy=root/"reserve.py"
            legacy.write_bytes(fixture.read_bytes())
            def count():
                return int(subprocess.check_output([sys.executable,"-IB",legacy,"count"]))
            def add(number):
                folder=root/f"worktree-{number}"
                folder.mkdir()
                subprocess.run([sys.executable,"-IB",legacy,"add",str(number),folder],check=True)
            for occupied in range(4):
                add(occupied)
            measured=[count(),count()]
            self.assertEqual(measured,[4,4])
            for number,used in zip((10,11),measured):
                if used<5:
                    add(number)
            self.assertEqual((count(),len(list(root.glob("worktree-*")))),(6,6))
            key=root/"owner"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-f",key,"-N",""],check=True)
            signers=root/"signers"
            signers.write_text("process-owner,process-journal "+key.with_suffix(".pub").read_text())
            trust=Authority(signers)
            remote=root/"bare.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            def journal(name):
                return SignedJournal(Journal(root/name,str(remote)),"fixture",trust,key)
            seed=journal("seed")
            state=new_state("fixture")
            state.update(epoch=1,owner=dict(machine="host",terminal="t1"))
            for issue in (10,11):
                begin_task(state,issue,["Review this fixture"])
                state["tasks"][str(issue)].update(scope_evidence="fixture",candidatePlan="c"*64,
                                                 historyBaseline={"remaining":{"plan":5}})
            state["workerRefills"]={"stopped":dict(next="select-replacement",selectedIssue=11)}
            seed.append(None,state)
            barrier=Barrier(2)
            live={"t1","t2","t3","t4"}
            sends=[]
            def capacity():
                return 5,set(live)
            def contender(name,issue):
                store=MachineJournal(journal(name),root/"admission","fixture","host",capacity)
                first=True
                def preflight():
                    nonlocal first
                    measured=capacity()
                    if first:
                        first=False
                        barrier.wait(timeout=10)
                    return measured
                def transport(action):
                    sends.append(action["issue"])
                    return "t5"
                broker=Broker("fixture",store,trust,{"plan":transport},machine="host",capacity=preflight,clock=lambda:1)
                cfg=dict(project="fixture",machine="host",targets={"plan":dict(role="reviewer")},
                         directorSigningKey=str(key),dispatchEnabled=True)
                channel=DirectorChannel(cfg,store,broker,trust,team_transport=transport)
                self.addCleanup(channel.close)
                def dispatch():
                    try:
                        _,state=store.read()
                        if name=="resume":
                            return channel.dispatch(root,dict(issue=issue,nonce="manual"),state)
                        refill(channel,root,"stopped",state["owner"],state["epoch"])
                        _,state=store.read()
                        receipt=state["workerRefills"]["stopped"].get("replacementReceipt")
                        return state["actions"].get(receipt)
                    except Refused as error:
                        self.assertIn("cap",str(error))
                        return None
                return dispatch
            entries={10:contender("resume",10),11:contender("refill",11)}
            with ThreadPoolExecutor(max_workers=2) as pool:
                raced=list(pool.map(lambda item:item(),entries.values()))
            self.assertEqual(len(sends),1)
            winner=sends[0]
            loser=next(i for i in entries if i!=winner)
            receipt,=[r for r in raced if r]
            self.assertEqual(receipt["issue"],winner)
            live.add("t5")
            self.assertIsNone(entries[loser]())
            self.assertEqual(len(sends),1)
            tip,state=seed.read()
            self.assertIsNone(state["tasks"][str(loser)]["active"])
            acknowledge(state,receipt["id"],1,"t5")
            self.assertEqual(state["issueTeams"][str(winner)],receipt["id"])
            seed.append(tip,state)
            self.assertIsNone(entries[loser]())
            live.remove("t5")
            # The first issue still owns its slot between stages after the worker exits.
            self.assertIsNone(entries[loser]())
            tip,state=seed.read()
            from kit.runtime.issue_team import record_team_verdict
            record_team_verdict(state,winner,dict(status="Ready",action="review"),approved=True)
            state["landedTasks"]={str(winner):{"head":"a"*40}}
            seed.append(tip,state)
            self.assertEqual(entries[loser]()["issue"],loser)
            self.assertEqual(sends,[winner,loser])
    def test_two_projects_launch_their_directors_independently(self):
        broker = Path(__file__).resolve().parents[2] / "kit/bin/process-broker"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            key, trust = home / "key", home / "trust"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-f",key,"-N",""],check=True)
            trust.write_text("process-journal,process-owner " + key.with_suffix(".pub").read_text())
            hc = home / "hc"
            hc.write_text("""#!/usr/bin/env python3
import json, os, sys
if sys.argv[1] == "--skill":
    print("# Herdr fixture terminal controls")
elif sys.argv[1] == "ls":
    print(json.dumps({"terminals":[{"address":"t1"},{"address":"t2"}]}))
elif sys.argv[1] == "get":
    print(json.dumps(dict(address="t3",state="live",labels={"herdr.space":"s","herdr.tab":"t"},cwd=os.environ["CHECKOUT"])))
else:
    sys.exit(11)
""")
            hc.chmod(0o755)
            helper = home / "director/bin/director-session"
            helper.parent.mkdir(parents=True)
            helper.write_text('#!/bin/sh\necho launched >> "$HOME/launches"\necho \'{"address":"t3"}\'\n')
            helper.chmod(0o755)
            processes = []
            stores = []
            for slug in ("alpha","beta"):
                root = home / slug
                root.mkdir()
                remote = root / "journal.git"
                subprocess.run(["git","init","--bare","-q",remote],check=True)
                store = SignedJournal(Journal(root/"cache",str(remote)),slug,Authority(trust),key,
                                      ObservedHead(root/"head"))
                store.append(None,new_state(slug))
                stores.append(store)
                cfg = root / "config"
                cfg.write_text(json.dumps(dict(project=slug,machine="host",cache=str(root/"cache"),remote=str(remote),
                    allowedSigners=str(trust),signingKey=str(key),directorSigningKey=str(key),witness=str(root/"head"),
                    installedHerdr=tmp,worktree=str(root),workerImage="sha256:"+"a"*64,
                    director=dict(harness="codex",brief="Start",name="director"))))
                cfg.chmod(0o600)
                env = dict(os.environ, HOME=tmp, PATH=tmp+os.pathsep+os.environ["PATH"], CHECKOUT=str(root))
                processes.append((cfg,env))
            children = [subprocess.Popen([broker,"open-director","--config",cfg],env=env,
                                         stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for cfg,env in processes]
            replies = [child.communicate(timeout=45) for child in children]
            self.assertEqual([child.returncode for child in children],[0,0],replies)
            self.assertEqual((home/"launches").read_text().splitlines(),["launched","launched"])
            self.assertEqual(sum("directorLaunch" in store.read()[1] for store in stores),2)
