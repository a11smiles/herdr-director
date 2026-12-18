"""Drive a scope handoff through the Director executable with an offline tracker."""
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from recovery_fixture import recovery_sources
from unittest.mock import Mock,patch

from kit.runtime.authority import Authority
from kit.runtime.broker import Broker
from kit.runtime.director_channel import DirectorChannel,mailbox,mount_mailbox
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.plans import save_plan
from kit.runtime.reviews import apply_review_ruling
from kit.runtime.scope_split import route_split
from kit.runtime.scope_intake import register_selected
from kit.runtime.worker_receipts import action_area
from kit.runtime.workflow import begin_task


def director_command(channel,box,*args):
    program=Path(__file__).resolve().parents[2]/"kit/bin/process-director"
    env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(box/"requests"),PROCESS_DIRECTOR_REPLIES=str(box/"replies"))
    with subprocess.Popen([program,*args],env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as child:
        try:
            deadline=time.monotonic()+15
            while child.poll() is None and time.monotonic()<deadline:
                channel.process(box)
                time.sleep(.015)
            out,err=child.communicate(timeout=2)
            if child.returncode:
                raise AssertionError(err or out)
            return json.loads(out)
        finally:
            if child.poll() is None:
                child.kill()


class DirectorSplitTests(unittest.TestCase):
    def test_director_selects_the_runner_fix_and_inventory_under_the_original_limits(self):
        for issue,criteria in ((1945,["Stop the suite cooperatively.","Observe the fetch lock."]),
                               (2794,["Produce the source inventory.","Measure migration compatibility."])):
            with self.subTest(issue=issue),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                key=root/"key"
                subprocess.run(["ssh-keygen","-q","-t","ed25519","-f",key,"-N",""],check=True)
                allowed=root/"trust"
                allowed.write_text("process-owner,process-journal,process-scope,worker-* "+key.with_suffix(".pub").read_text())
                auth=Authority(allowed)
                remote=root/"journal.git"
                subprocess.run(["git","init","--bare","-q",remote],check=True)
                store=SignedJournal(Journal(root/"cache",str(remote)),"r",auth,key)
                owner=dict(machine="m",terminal="t1")
                director="d"*64
                cfg=dict(project="r",machine="m",worktree=tmp,checkoutRoot=tmp,witness=tmp+"/head",workerImage="fixture",dispatchEnabled=True,
                         directorSigningKey=str(key),automaticSources=True,
                         targets={"plan":{"role":"reviewer"},"refinement":{"role":"architect"}})
                state=new_state("r")
                state.update(epoch=1,owner=owner,directorLaunch=dict(owner,id=director,state="launched"))
                for number,scope in ((issue,criteria),(41,criteria[:1]),(42,criteria[1:])):
                    begin_task(state,number,scope)
                    state["tasks"][str(number)].update(scope_evidence="s",candidatePlan=str(number),
                                                     historyBaseline={"remaining":{"plan":5}})
                if issue==2794:
                    del state["tasks"]["41"]
                    state["scopeIntake"]=dict(issue=1,since="2025-01-01T00:00:00+00:00")
                store.append(None,state)
                transport=Mock(return_value="t2")
                broker=Broker("r",store,auth,{"plan":transport,"refinement":transport},machine="m",capacity=lambda:(3,{"t1"}))
                broker.archive_plan=lambda text,criteria:save_plan(root/"head.plans",text,criteria)
                observation=json.dumps(dict(kind="criterion-gap",criterion=criteria[1],expected="measured",
                                            observed="probe did not observe the checkpoint")).encode()
                digest=hashlib.sha256(observation).hexdigest()
                def verify_finding(state,action,finding):
                    self.assertEqual(finding,digest)
                    area=action_area(cfg,action["id"])
                    area.mkdir()
                    (area/("finding-"+digest)).write_bytes(observation)
                broker.verify_finding=verify_finding
                def event(op,**params):
                    packet=dict(schema=1,operation=op,issue=issue,project="r",epoch=1,expires=int(time.time())+90,**params)
                    return broker.apply(packet,auth.sign(packet,key))
                previous=str(issue)
                for version in range(3):
                    text=f"## Criterion 1\n{criteria[0]}\nDeliver the first result.\n## Criterion 2\n{criteria[1]}\nRun probe {version}.\n## Scope\n- `probe`\n"
                    previous=event("submit-plan",previous=previous,text=text)["plan"]
                    if version==2:
                        operation=f"review/plan/{receipt}/{previous}"
                        apply_review_ruling(store,"m",1,dict(project="r",issue=issue,action=operation),
                            dict(route="implement",action=operation,choice="review-corrected-candidate",criterion=criteria[1]))
                        # An owner's own permit carries no process mark, so its rejection is the Director's to scope.
                        tip,live=store.read()
                        live["tasks"][str(issue)].pop("forwardPermit")
                        store.append(tip,live)
                    receipt=event("dispatch",stage="plan",target="plan",cause=f"review/{version}")["id"]
                    event("ack",stage="plan",target="t2",cause=receipt)
                    event("settle",stage="plan",target="revision-required",cause=receipt,finding=digest)
                self.assertEqual(transport.call_count,3)
                channel=DirectorChannel(cfg,store,broker,auth,team_transport=transport)
                mount_mailbox(cfg,director,["docker","run","fixture"])
                box=mailbox(cfg,director)
                def invoke(*args):
                    return director_command(channel,box,*args)
                edges={issue:[],41:[],42:[]}
                def dependencies(binding,n):
                    return dict(issue=n,repository=binding["slug"],relationships=[
                        dict(number=other,repository=binding["slug"],rule="same-parent-peer",state="open")
                        for other in edges[n]])
                split=partial(route_split,dependencies=dependencies,size=lambda *_:dict(iteration="MVP1",requirement=11,tasks=[issue,41,42],otherIteration=[]),
                              verify=lambda _,n,obs,cs:self.assertEqual(cs,{issue:criteria,41:criteria[:1],42:criteria[1:]}[n]),
                              ready=lambda _,n:n==41,
                              read_scope=lambda _,n:{41:criteria[:1]}[n])
                queue=dict(iteration="MVP1",issues=[dict(issue=n,status="Planned") for n in (41,42)],finished=[9])
                intake=partial(register_selected,ready=lambda _,n:n==41,observe=lambda _,row:(
                    dict(createdAt="2026-01-01T00:00:00+00:00",closedByPullRequestsReferences={"totalCount":0}),criteria[:1]))
                try:
                    with recovery_sources("r",lambda key:"t2" if any(c.args[0]["id"]==key for c in transport.call_args_list) else None), \
                            patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                            patch("kit.runtime.director_channel.project_binding",return_value=dict(slug="r",root=tmp,project={})), \
                            patch("kit.runtime.director_channel.selection_queue",return_value=queue), \
                            patch("kit.runtime.director_channel.register_selected",intake), \
                            patch("kit.runtime.scope_split.route_split",split):
                        invoke("accept-review",receipt)
                        # A native edge alone cannot make the runner fix wait for an independent experiment.
                        edges[41]=[42]
                        with self.assertRaisesRegex(AssertionError,"unverified split prerequisite"):
                            invoke("split-review",receipt,"41","42")
                        self.assertNotIn("splitDelivery",store.read()[1]["tasks"][str(issue)])
                        edges[42]=[41]
                        with self.assertRaisesRegex(AssertionError,"cycle"):
                            invoke("split-review",receipt,"41","42")
                        self.assertEqual(transport.call_count,3)
                        edges[41]=[]
                        edges[42]=[]
                        result=invoke("split-review",receipt,"41","42")
                        self.assertEqual((result["next"],result["issue"]),("dispatch",41))
                        from kit.runtime.refill import refill
                        tip,current=store.read()
                        current["workerRefills"]={"stopped-worker":dict(issue=issue,source="stopped-worker",
                                                                       owner="director",next="select-replacement")}
                        store.append(tip,current)
                        refill(channel,box,"stopped-worker",owner,1)
                        _,after=store.read()
                        replacement=after["workerRefills"]["stopped-worker"]
                        self.assertEqual((replacement["next"],replacement["selectedIssue"]),("replacement-dispatched",41))
                        launched=after["actions"][replacement["replacementReceipt"]]
                        self.assertEqual(launched["issue"],41)
                        self.assertEqual(launched["stage"],"issue-team")
                        channel.close()
                        channel=DirectorChannel(cfg,store,broker,auth,team_transport=transport)
                        refill(channel,box,"stopped-worker",owner,1)
                        self.assertEqual(invoke("split-review",receipt,"42","41")["next"],"follow-split-delivery")
                        self.assertEqual(invoke("dispatch","41")["id"],launched["id"])
                        from kit.runtime.dispatch import Refused
                        duplicate=dict(schema=1,operation="dispatch",project="r",issue=42,epoch=1,
                                       stage="plan",target="plan",cause="renamed worker",expires=int(time.time())+90)
                        with self.assertRaisesRegex(Refused,"adjudication"):
                            broker.apply(duplicate,auth.sign(duplicate,key))
                        self.assertEqual(transport.call_count,4)
                        self.assertEqual(len(store.read()[1]["stages"][f"{issue}/plan"]),3)
                        if issue==2794:
                            from kit.runtime.alerts import queue_question
                            from kit.runtime.directions import record_direction, require_released
                            from kit.runtime.admission import LaunchHeld
                            case=dict(category="implementation",project="r",issue=11,action="parent-capacity",
                                      measurement="capacity",risk="high",criteria=["Preserve the parent."],
                                      options=["Make room","Split"],evidence=json.dumps(
                                          dict(placement=dict(parent=11,children=100,limit=100),iteration="MVP1")))
                            key=queue_question(cfg,store,1,case,dict(route="owner"))
                            hold=record_direction(cfg,store,dict(instruction="Hold Task 42's plan pending migration evidence.",
                                source="owner/split-fixture",scope=dict(issue=42,action="plan"),effect="hold-dispatch",supersedes=None))
                            current=dict(requirement=11,placementDecision=None,iteration="MVP1",
                                         tasks=[41,42],otherIteration=[],overLimit=False)
                            channel.close()
                            channel=DirectorChannel(cfg,store,broker,auth)
                            with patch("kit.runtime.config.project_binding",return_value=dict(slug="r")), \
                                    patch("kit.runtime.requirement_size.requirement_size",return_value=current) as measure:
                                for _ in range(2):
                                    self.assertEqual(invoke("resume")["brief"]["owner"],owner)
                                    saved=store.read()[1]
                                    self.assertEqual(saved["questions"][key]["state"],"superseded")
                                    self.assertEqual(len(saved["questions"]),1)
                                    self.assertEqual(len(saved["stages"][f"{issue}/plan"]),3)
                                    self.assertIn(operation,saved["tasks"][str(issue)]["reviewRulings"])
                                    with self.assertRaisesRegex(LaunchHeld,hold["id"]):
                                        require_released(saved,42,"plan")
                                measure.assert_called_once_with(dict(slug="r"),11,adding="new")
                            self.assertEqual(transport.call_count,4)
                finally:
                    channel.close()
