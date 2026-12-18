"""An offline Director trace from a capacity hold through one-use review recovery."""
from contextlib import ExitStack
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.authority import Authority
from kit.runtime.blockers import dependency_graph
from kit.runtime.broker import Broker
from kit.runtime.director_channel import DirectorChannel, mailbox, mount_mailbox
from kit.runtime.directions import record_direction
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.plans import save_plan
from kit.runtime.reviews import apply_review_ruling
from kit.runtime.task_recovery import assignment
from kit.runtime.workflow import begin_task
from recovery_fixture import recovery_sources
from test_director_split import director_command


class ScopedRecoveryTraceTests(unittest.TestCase):
    def test_cleared_director_finishes_scoped_correction_without_restarting_rejected_recovery(self):
        parent, prerequisite, independent = 81001, 81002, 81003
        slug, criterion = "fixture/trace", "Return the saved value."
        owner = dict(machine="fixture", terminal="t1")
        now = 1800000000
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            checkout = root/"work"
            subprocess.run(["git","init","-q",checkout],check=True)
            git = ["git","-C",str(checkout)]
            def commit_value(content):
                (checkout/"value.py").write_text(content)
                subprocess.run([*git,"add","value.py"],check=True)
                subprocess.run([*git,"-c","user.name=Fixture","-c","user.email=test@localhost",
                                "-c","commit.gpgsign=false","commit","-qm","fixture"],check=True)
                return subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
            def verify_head(_,action,value):
                head = subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
                self.assertEqual(value,head)
            remote, key, trust = root/"journal.git", root/"key", root/"signers"
            subprocess.run(["git","init","--bare","-q",remote], check=True)
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key], check=True)
            trust.write_text("process-owner,process-journal,process-scope,worker-* "+key.with_suffix(".pub").read_text())
            authority = Authority(trust)
            launch = "a"*64
            stages = ("plan","development","conformance")
            cfg = dict(project=slug,machine="fixture",worktree=tmp,witness=str(root/"head"),workerImage="fixture",
                       directorSigningKey=str(key),dispatchEnabled=True,automaticSources=True,
                       targets={stage:dict(role=stage) for stage in stages})
            store = SignedJournal(Journal(root/"first-cache",str(remote)),slug,authority,key)
            state = new_state(slug)
            state.update(epoch=1,owner=owner,directorLaunch=dict(owner,id=launch,state="launched"))
            for issue in (parent,prerequisite,independent):
                begin_task(state,issue,[criterion])
                state["tasks"][str(issue)].update(scope_evidence="fixture",historyBaseline={"remaining":dict.fromkeys(stages,5)})
            store.append(None,state)
            requests, terminals = [], {}
            occupied = {"t1","t2"}
            finding = dict(kind="criterion-gap",criterion=criterion,expected="The saved value.",observed="Missing value.")
            evidence = hashlib.sha256(json.dumps(finding,sort_keys=True).encode()).hexdigest()
            def deliver(action):
                requests.append((action["issue"],action["stage"]))
                terminal = "t"+str(2+len(requests))
                terminals[action["id"]] = terminal
                return terminal
            def channel_for(journal):
                broker = Broker(slug,journal,authority,{stage:deliver for stage in stages},clock=lambda:now,
                    machine="fixture",capacity=lambda:(2,occupied),archive_plan=partial(save_plan,root/"plans"),
                    verify_finding=lambda _,action,value:self.assertEqual(value,evidence),
                    load_finding=lambda _:finding,verify_head=verify_head)
                return DirectorChannel(cfg,journal,broker,authority,team_transport=lambda action:"t"+str(action["issue"]))
            channel = channel_for(store)
            stack.callback(channel.close)
            for name in ("hc","herdr-app"):
                tool = root/name
                tool.write_text('#!/bin/sh\n[ "$#" = 1 ] && [ "$1" = --skill ] || exit 64\necho "# Fixture capabilities"\n')
                tool.chmod(0o755)
            stack.enter_context(patch.dict(os.environ,PATH=str(root)+os.pathsep+os.environ["PATH"]))
            mount_mailbox(cfg,launch,["docker","run","fixture"])
            box = mailbox(cfg,launch)
            stack.enter_context(recovery_sources(slug,terminals.get))
            stack.enter_context(patch("kit.runtime.director_channel.find_director",return_value=owner["terminal"]))
            stack.enter_context(patch("kit.runtime.herdr.find_launch",side_effect=lambda receipt,*_:terminals.get(receipt)))
            stack.enter_context(patch("kit.runtime.director_channel.project_binding",return_value=dict(slug=slug,project={})))
            stack.enter_context(patch("kit.runtime.director_channel.time.time",return_value=now))
            def dependencies(binding,issue):
                peers = [dict(number=prerequisite,repository=slug,state="open",rule="same-parent-peer")] if issue==parent else []
                return dict(repository=slug,issue=issue,relationships=peers)
            stack.enter_context(patch("kit.runtime.blockers.dependency_graph",partial(dependency_graph,observe=dependencies)))
            def command(*args):
                return director_command(channel,box,*args)
            def event(issue,op,**fields):
                packet = dict(schema=1,project=slug,issue=issue,operation=op,epoch=1,expires=now+90,**fields)
                return channel.broker.apply(packet,authority.sign(packet,key))
            def submit(issue,step):
                previous = store.read()[1]["tasks"][str(issue)].get("candidatePlan")
                return event(issue,"submit-plan",previous=previous,
                    text=f"## Criterion 1\n{criterion}\n{step}\n## Scope\n- `value.py`\n")["plan"]
            def finish(action,outcome,**fields):
                issue,stage,receipt = action["issue"],action["stage"],action["id"]
                ack = event(issue,"ack",stage=stage,target=terminals[receipt],cause=receipt)
                self.assertEqual(ack["status"],"acknowledged")
                return event(issue,"settle",stage=stage,target=outcome,cause=receipt,**fields)
            def dispatch(issue):
                from kit.runtime.issue_team import member_request,team_status
                from kit.runtime.context import stop_guidance
                from kit.runtime.dispatch import acknowledge,Refused
                from uuid import uuid4
                tip,live=store.read()
                assigned=live.get("issueTeams",{}).get(str(issue))
                if not assigned:
                    assigned=command("dispatch",str(issue))["id"]
                    tip,live=store.read()
                    acknowledge(live,assigned,1,live["actions"][assigned]["terminal"])
                    store.append(tip,live)
                role=team_status(channel,live,issue)["role"]
                try:
                    return member_request(channel,box,live,live["actions"][assigned],dict(
                        operation="dispatch-role",nonce=str(uuid4()),issue=issue,role=role))
                except Refused as error:
                    stop=stop_guidance(live,issue)
                    if not stop:
                        raise
                    raise AssertionError(json.dumps(stop,separators=(",",":"))) from error
            graph = command("blockers",str(parent))
            self.assertEqual(graph["leaves"],[prerequisite])
            holds = {}
            for issue in (parent,prerequisite):
                holds[issue] = record_direction(cfg,store,dict(scope=dict(issue=issue,action="plan"),
                    instruction="Wait for the prerequisite fixture.",source="fixture/hold",effect="hold-dispatch",supersedes=None))
            plan = submit(independent,"Read the value and verify it with the fixture.")
            with self.assertRaisesRegex(AssertionError,"broker refused"):
                dispatch(independent)
            self.assertEqual(requests,[])
            occupied.remove("t2")
            review = dispatch(independent)
            self.assertEqual(review["status"],"launched")
            self.assertNotIn("acknowledgedAt",review)
            channel.close()
            store = SignedJournal(Journal(root/"fresh-cache",str(remote)),slug,authority,key)
            channel = channel_for(store)
            stack.callback(channel.close)
            command("resume")
            self.assertEqual(dispatch(independent)["id"],review["id"])
            self.assertEqual(requests,[(independent,"plan")])
            finish(review,"approved")
            initial = dispatch(independent)
            initial_head = commit_value("def read(saved):\n    return None\n")
            finish(initial,"approved",head=initial_head)
            finish(dispatch(independent),"revision-required",finding=evidence)
            correction = dispatch(independent)
            self.assertEqual((correction["stage"],correction["plan"]),("development",plan))
            self.assertEqual(requests.count((independent,"plan")),1)
            corrected_head = commit_value("def read(saved):\n    return saved\n")
            self.assertNotEqual(initial_head,corrected_head)
            finish(correction,"approved",head=corrected_head)

            # The saved prerequisite becomes eligible. Its rejected recovery returns to the Director.
            occupied.clear()  # External fixture work ends; the independent issue keeps its own slot.
            hold = holds[prerequisite]
            record_direction(cfg,store,dict(scope=hold["scope"],source="fixture/available",
                instruction="The fixture is available.",supersedes=hold["id"]))
            for version,step in enumerate(("Read the stored value.","Check the serialized value.","Check the restored value.")):
                candidate = submit(prerequisite,step)
                if version==2:
                    route = f"review/plan/{rejection['id']}/{candidate}"
                    apply_review_ruling(store,"fixture",1,dict(project=slug,issue=prerequisite,action=route),
                        dict(route="implement",choice="review-corrected-candidate",action=route,criterion=criterion))
                    # An owner's own permit carries no process mark, so its rejection is the Director's to scope.
                    tip,live = store.read()
                    live["tasks"][str(prerequisite)].pop("forwardPermit")
                    store.append(tip,live)
                rejection = finish(dispatch(prerequisite),"revision-required",finding=evidence)
            before = list(requests)
            for _ in range(2):
                command("resume")
                with self.assertRaisesRegex(AssertionError,'"next":"accept-review"') as refused:
                    dispatch(prerequisite)
                stop = json.loads(str(refused.exception))
                self.assertEqual((stop["issue"],stop["stage"],stop["next"]),
                                 (prerequisite,"adjudicate-review-scope","accept-review"))
            self.assertEqual(requests,before)
            self.assertEqual(requests.count((prerequisite,"plan")),3)
            self.assertFalse(any(issue==parent for issue,_ in requests))
            final = store.read()[1]
            for issue,expected in ((prerequisite,"accept-review"),(parent,"observe-owner-release")):
                row=assignment(final,str(issue),final["tasks"][str(issue)])
                self.assertEqual((row["owner"],row["next"]),("director",expected))
